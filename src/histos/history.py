"""Closed cards and how long they took, read from the event log of every registered vault.

One `Sample` per approved card: the agent's working time and the time it waited for the human,
plus the traits estimates group by. Read only -- nothing here writes. The rules (decided in the
v3.2 vault, dec-tiempos):

- Agent time is time In progress being worked, over every round. **A worker does one thing at a
  time**: a batch assigned at once (AFK) isn't parallel work, so a round really starts at the
  later of its assignment and the same worker's last action on another card. Subagents are
  different workers, so their work does run in parallel. A takeover doesn't cut the clock.
- After the last allowed eval attempt fails, the card waits for the human's `retry`: that stretch
  is review time, not the agent's.
- Review time is every stretch in "Proposal pending review", measured twice: on the calendar
  (`review_hours`, nights included) and active (`review_active_hours`), leaving out the hours the
  human was away -- their `histos pause` until their next decision (pauses.py).
- Time in Backlog or Blocked counts for neither.
- A task the human closed with `done` is a `HumanTask`, never a Sample: how long people take says
  nothing about how long an agent does, and only the hours they gave count.
- A card already In progress or in review when the log starts gives no sample (its start is
  unknown); a card whose colors changed by hand during its life is `approximate`.
"""
from __future__ import annotations

import json
import re
import statistics
from bisect import bisect_right
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from . import events

MAX_ATTEMPTS = 3  # context.MAX_ATTEMPTS, kept here to avoid importing the command layer

_IN_PROGRESS = "In progress"
_REVIEW = "Proposal pending review"
_APPROVED = "Approved"
_WAITING = {None, "Backlog", "Blocked"}


@dataclass(frozen=True)
class Sample:
    vault: str
    card: str
    approved_at: datetime
    agent_hours: float
    review_hours: float          # calendar time waiting for the human
    review_active_hours: float   # the same, minus the human's pauses
    rounds: int
    rejections: int
    tier: str | None
    model: str | None
    dependencies: int
    worker_kind: str | None  # "parent", "sub" or None
    approximate: bool
    implementation_hours: float = 0.0  # included in agent_hours; after approval (code cards)
    executor: str | None = None
    estimated_hours: float | None = None  # the agent's, as its card had it when it was approved


@dataclass(frozen=True)
class HumanTask:
    vault: str
    card: str
    done_at: datetime
    hours: float | None  # what the human said it took; None if they didn't


@dataclass(frozen=True)
class Progress:
    """What an open card has accumulated so far -- for the critical path's "what's left"."""
    state: str | None
    agent_hours: float
    review_hours: float
    review_active_hours: float
    incomplete: bool = False  # it was already under way when the log starts: the figures are partial


@dataclass
class _Card:
    state: str | None = None
    incomplete: bool = False
    approximate: bool = False
    worker: str | None = None          # who works it now
    agent_open: datetime | None = None  # an open stretch of agent work
    wait_open: datetime | None = None   # waiting for the human's retry
    review_open: datetime | None = None
    agent_s: float = 0.0
    review_spans: list[tuple[datetime, datetime]] = field(default_factory=list)
    rounds: int = 0
    rejections: int = 0
    tier: str | None = None
    model: str | None = None
    model_after: str | None = None      # a model recorded after approval (late yes)
    executor: str | None = None
    executor_after: str | None = None   # an executor recorded after approval (late yes)
    deps: set[str] = field(default_factory=set)
    approved_at: datetime | None = None
    worker_kinds: set[str] = field(default_factory=set)
    implement_open: datetime | None = None  # an implementation under way (after approval)
    implement_s: float = 0.0
    by_human: bool = False              # assigned with --by human
    measured: bool = False              # Histos measured it: nobody's work
    done: bool = False                  # closed with `done`
    human_hours: float | None = None


def _ts(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _kind(worker: str | None) -> str | None:
    if not worker:
        return None
    return "sub" if worker.startswith("sub-") else ("parent" if worker == "parent" else None)


class _Replay:
    """One pass over a vault's log, in order."""

    def __init__(self) -> None:
        self.cards: dict[str, _Card] = {}
        self.created: list[str] = []  # ids of the cards the log saw being created, in order
        self.last_done: dict[str | None, tuple[datetime, str]] = {}  # worker -> (when, which card)

    def card(self, card_id: str) -> _Card:
        return self.cards.setdefault(card_id, _Card())

    def _close_agent(self, card_id: str, c: _Card, now: datetime) -> None:
        if c.agent_open is None:
            return
        start = c.agent_open
        done = None if c.by_human else self.last_done.get(c.worker)
        if done and done[1] != card_id and done[0] > start:
            start = min(done[0], now)  # the worker was busy with another card until then
        c.agent_s += max(0.0, (now - start).total_seconds())
        c.agent_open = None
        if not c.by_human:  # a task of the human's keeps no agent busy
            self.last_done[c.worker] = (now, card_id)
        if c.worker:
            c.worker_kinds.add(_kind(c.worker) or "")

    def event(self, e: dict) -> None:
        now = _ts(e["ts"])
        name, card_id, data = e["event"], e.get("card"), e.get("data") or {}
        if card_id:
            c = self.card(card_id)
            if name == "card_created":
                self.created.append(card_id)
                c.deps |= set(data.get("depends_on") or [])
            elif name == "dependency_added":
                c.deps |= set(data.get("depends_on") or [])
            elif name == "classified":
                c.tier = data.get("tier") or c.tier
            elif name == "model_approved":
                if c.approved_at is None:
                    c.model = data.get("model") or c.model
                elif c.model_after is None:
                    c.model_after = data.get("model")
            elif name == "executor_approved":
                if c.approved_at is None:
                    c.executor = data.get("executor") or c.executor
                elif c.executor_after is None:
                    c.executor_after = data.get("executor")
            elif name == "executor_cleared":
                if c.approved_at is None:
                    c.executor = None
            elif name == "assigned":
                if data.get("takeover") and c.agent_open is not None:
                    self._close_agent(card_id, c, now)  # the old worker's share counts
                    c.agent_open = now
                c.worker = e.get("worker")
                c.by_human = data.get("by") == "human"
            elif name == "measure_started":
                c.measured = True
            elif name == "done":
                c.done, c.human_hours = True, data.get("hours")
            elif name == "proposal_refused":
                if c.agent_open is not None and data.get("attempt") == MAX_ATTEMPTS:
                    self._close_agent(card_id, c, now)
                    c.wait_open = now  # out of attempts: waiting for the human's retry
                else:
                    self.last_done[c.worker] = (now, card_id)
            elif name == "unassigned" and data.get("idle"):
                c.agent_open = None  # nothing was done: the stretch since the assignment doesn't count
            elif name == "implementation_started":
                c.implement_open = c.implement_open or now
            elif name == "implementation_done" and c.implement_open is not None:
                c.implement_s += max(0.0, (now - c.implement_open).total_seconds())
                c.implement_open = None
            elif name == "retry" and c.wait_open is not None:
                c.review_spans.append((c.wait_open, now))
                c.wait_open = None
                c.agent_open = now
        outside = name == "state_recomputed" and data.get("seen_outside_histos")
        for t in e.get("transitions") or []:
            self.transition(t["card"], t.get("from"), t.get("to"), now, outside)

    def transition(self, card_id: str, old: str | None, new: str | None, now: datetime, outside: bool) -> None:
        c = self.card(card_id)
        if c.state is None and old not in _WAITING:
            c.incomplete = True  # already under way when the log started
        if outside:
            c.approximate = True
        if new == _IN_PROGRESS and old != _IN_PROGRESS:
            c.agent_open = now
        if old == _IN_PROGRESS and new != _IN_PROGRESS:
            self._close_agent(card_id, c, now)
            if c.wait_open is not None:  # left In progress while waiting for a retry
                c.review_spans.append((c.wait_open, now))
                c.wait_open = None
        if new == _REVIEW and old != _REVIEW:
            c.review_open = now
            c.rounds += 1
        if old == _REVIEW and new != _REVIEW and c.review_open is not None:
            c.review_spans.append((c.review_open, now))
            c.review_open = None
            if new == "Backlog":
                c.rejections += 1
        if new == _APPROVED:
            c.approved_at = now
        c.state = new


def _replay(vault_root: Path) -> _Replay:
    replay = _Replay()
    for e in events.read(vault_root):
        replay.event(e)
    return replay


def _vault_id(vault_root: Path) -> str:
    try:
        info = json.loads((vault_root / events.LOG_DIR / events.VAULT_ID_FILENAME).read_text(encoding="utf-8"))
        return str(info["id"])
    except (OSError, ValueError, KeyError, TypeError):
        return str(vault_root.resolve())


def _pause_spans(home: Path | None, now: datetime) -> list[tuple[datetime, datetime]]:
    from . import pauses  # pauses -> events, like this module

    return [(p.start, p.end or now) for p in pauses.read(home)]


def _hours(spans: list[tuple[datetime, datetime]]) -> float:
    return sum(max(0.0, (end - start).total_seconds()) for start, end in spans) / 3600


class _Away:
    """The human's pauses, in order and never overlapping (one pause at a time), so the ones that
    touch a span are found by bisection instead of by walking all of them -- a long history has
    hundreds of nights and thousands of review spans."""

    def __init__(self, spans: list[tuple[datetime, datetime]]) -> None:
        self.spans = sorted(spans)
        self.ends = [end for _, end in self.spans]

    def overlap_seconds(self, start: datetime, end: datetime) -> float:
        total = 0.0
        for a_start, a_end in self.spans[bisect_right(self.ends, start):]:  # from the first one ending after `start`
            if a_start >= end:
                break
            total += (min(end, a_end) - max(start, a_start)).total_seconds()
        return total


def _active_hours(spans: list[tuple[datetime, datetime]], away: "_Away | list[tuple[datetime, datetime]]") -> float:
    """Hours of `spans` that fall outside every `away` span."""
    if not isinstance(away, _Away):
        away = _Away(away)
    total = 0.0
    for start, end in spans:
        seconds = max(0.0, (end - start).total_seconds())
        seconds -= away.overlap_seconds(start, end)
        total += max(0.0, seconds)
    return total / 3600


def vault_samples(vault_root: Path, home: Path | None = None) -> list[Sample]:
    """One sample per card approved in this vault whose whole life is in its log. The human's
    pauses come from `home` (default: HISTOS_HOME or ~/.histos)."""
    return _vault_history(vault_root, home)[0]


def human_tasks(vault_root: Path) -> list[HumanTask]:
    """The tasks the human closed with `done` in this vault, oldest first."""
    return _human_tasks(_replay(vault_root), _vault_id(vault_root))


def _human_tasks(replay: _Replay, vault: str) -> list[HumanTask]:
    return sorted((HumanTask(vault, card_id, c.approved_at, c.human_hours) for card_id, c in replay.cards.items()
                   if c.done and c.approved_at is not None), key=lambda t: t.done_at)


def _vault_history(vault_root: Path, home: Path | None, away: "_Away | None" = None) -> tuple[list[Sample], list[str], list[HumanTask]]:
    """(samples, ids of the cards created in this vault's log, the human's tasks), from a single read of the log.
    `away` is the human's pauses when the caller already has them (read_all reads them once)."""
    replay = _replay(vault_root)
    vault = _vault_id(vault_root)
    if away is None:
        away = _Away(_pause_spans(home, datetime.now(timezone.utc)))
    result = []
    for card_id, c in replay.cards.items():
        if c.approved_at is None or c.incomplete or c.rounds == 0 or c.done or c.measured:
            continue
        kinds = c.worker_kinds - {""}
        result.append(Sample(
            vault=vault, card=card_id, approved_at=c.approved_at,
            agent_hours=(c.agent_s + c.implement_s) / 3600, review_hours=_hours(c.review_spans),
            review_active_hours=_active_hours(c.review_spans, away),
            implementation_hours=c.implement_s / 3600,
            rounds=c.rounds, rejections=c.rejections, tier=c.tier,
            model=c.model or c.model_after, dependencies=len(c.deps),
            worker_kind="sub" if "sub" in kinds else ("parent" if "parent" in kinds else None),
            approximate=c.approximate,
            executor=c.executor or c.executor_after,
            estimated_hours=_estimated_hours(vault_root / "content" / f"{card_id}.md"),
        ))
    return sorted(result, key=lambda s: s.approved_at), replay.created, _human_tasks(replay, vault)


_ESTIMATED = re.compile(r"^estimate:\r?\n  agent_hours:\r?\n    median: *([0-9]+(?:\.[0-9]+)?) *$", re.MULTILINE)


def _estimated_hours(path: Path) -> float | None:
    """`estimate.agent_hours.median`, as frontmatter.write leaves it: parsing the YAML of every closed card would be slow."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    end = text.find("\n---", 3)
    found = _ESTIMATED.search(text, 0, end) if text.startswith("---") and end > 0 else None
    return float(found.group(1)) or None if found else None


def open_progress(vault_root: Path, now: datetime | None = None, home: Path | None = None) -> dict[str, Progress]:
    """For each card that isn't approved: its state and the agent/review time it has so far."""
    now = now or datetime.now(timezone.utc)
    replay = _replay(vault_root)
    away = _Away(_pause_spans(home, now))
    result = {}
    for card_id, c in replay.cards.items():
        if c.state in (None, _APPROVED):
            continue
        agent = c.agent_s
        if c.agent_open is not None:
            agent += max(0.0, (now - c.agent_open).total_seconds())
        spans = list(c.review_spans)
        spans += [(start, now) for start in (c.wait_open, c.review_open) if start is not None]
        result[card_id] = Progress(state=c.state, agent_hours=agent / 3600, review_hours=_hours(spans),
                                   review_active_hours=_active_hours(spans, away), incomplete=c.incomplete)
    return result


def registered_vaults(home: Path | None = None) -> list[Path]:
    path = (home or events.home()) / events.REGISTRY_FILENAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = data.get("vaults") if isinstance(data, dict) else None
    return [Path(v["path"]) for v in entries or [] if isinstance(v, dict) and isinstance(v.get("path"), str)]


def vault_names(home: Path | None = None) -> dict[str, str]:
    """Vault id -> the name of its folder, for showing a sample's origin (ids are UUIDs)."""
    return {_vault_id(p): p.resolve().name for p in registered_vaults(home) if events.log_path(p).exists()}


def samples(home: Path | None = None, skipped: list[str] | None = None) -> list[Sample]:
    """Samples from every registered vault, each vault once. Vaults that are gone or whose log
    can't be read are left out and named in `skipped` (when given) -- never an error."""
    return read_all(home, skipped)[0]


def read_all(home: Path | None = None, skipped: list[str] | None = None) -> tuple[list[Sample], dict[str, list[str]]]:
    """`samples()` plus, for each vault id, the ids of the cards its own log saw created -- what
    estimates.card_types needs to tell which prefixes a vault uses. One read of every log (inside
    `snapshot()`, one read for the whole block)."""
    found, ids, _ = _read_once(home, skipped)
    return list(found), {vault: list(cards) for vault, cards in ids.items()}


def read_human(home: Path | None = None) -> list[HumanTask]:
    """The human's tasks of every registered vault."""
    return list(_read_once(home, None)[2])


def _read_once(home: Path | None, skipped: list[str] | None) -> tuple[list[Sample], dict[str, list[str]], list[HumanTask]]:
    memo = _snapshot.get()
    if memo is None:
        return _read_all(home, skipped)
    key = str(home)
    if key not in memo:
        notes: list[str] = []
        memo[key] = (*_read_all(home, notes), notes)
    found, ids, human, notes = memo[key]
    if skipped is not None:
        skipped += notes
    return found, ids, human


def human_median(home: Path | None = None) -> float | None:
    """What a task of the human's usually takes, from the hours they gave. None without any."""
    hours = [t.hours for t in read_human(home) if t.hours is not None]
    return statistics.median(hours) if hours else None


_snapshot: ContextVar[dict | None] = ContextVar("histos_history_snapshot", default=None)


@contextmanager
def snapshot() -> Iterator[None]:
    """Inside the block `read_all` reads the logs once and repeats the answer. For one command that
    asks for the history several times (status: the estimates, then the critical path) with nothing
    writing a log in between. Never keep one open across a write to a log."""
    if _snapshot.get() is not None:
        yield
        return
    token = _snapshot.set({})
    try:
        yield
    finally:
        _snapshot.reset(token)


def _read_all(home: Path | None, skipped: list[str] | None) -> tuple[list[Sample], dict[str, list[str]], list[HumanTask]]:
    seen: set[str] = set()
    result: list[Sample] = []
    card_ids: dict[str, list[str]] = {}
    human: list[HumanTask] = []
    away = _Away(_pause_spans(home, datetime.now(timezone.utc)))  # one human: the pauses are read once
    for vault_root in registered_vaults(home):
        if not events.log_path(vault_root).exists():
            if skipped is not None:
                skipped.append(f"{vault_root}: no event log there")
            continue
        vault = _vault_id(vault_root)
        if vault in seen:
            continue
        seen.add(vault)
        try:
            found, created, tasks = _vault_history(vault_root, home, away)
            result += found
            human += tasks
            card_ids[vault] = created
        except (OSError, ValueError, KeyError) as e:
            if skipped is not None:
                skipped.append(f"{vault_root}: {e}")
    return sorted(result, key=lambda s: s.approved_at), card_ids, human
