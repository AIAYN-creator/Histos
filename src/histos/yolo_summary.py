"""What a yolo session did, for `yolo status` once it has stopped: why, how long, which cards were
approved or parked, how many rejections, and what it spent. Read from its state and events.jsonl,
so it also works for sessions that ended before this existed.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from . import events, operations, replan, yolo

REASONS = {
    yolo.BACKLOG_EMPTY: "finished: no card is left to work on",
    yolo.WAITING_FOR_HUMAN: "nothing left for the agents: the rest waits for you",
    "budget": "the budget ran out",
    yolo.DEADLINE: "time limit reached",
    "human": "stopped by hand",
    "branch_guard": "stopped by the branch guard: the repository wasn't on the yolo branch",
    "dirty_tree": "the repository has changes Histos didn't make: look at them, commit or stash, and resume",
    "worker_down": "a worker's server didn't answer: start it and run 'histos yolo resume'",
}


@dataclass(frozen=True)
class Summary:
    reason: str
    duration: timedelta
    approved: list[str]            # by the session's reviewers
    approved_by_human: list[str]   # by you, meanwhile
    parked: list[dict]
    rejections: int
    left: list[dict]
    usage: dict | None             # tokens, usd, unpriced
    replanned: tuple = ()          # cards added to explore, with --allow-replan
    measured: tuple = ()           # (card, what came out)


def reason_text(state: dict) -> str:
    if state.get("stop_reason") == yolo.BACKLOG_EMPTY and "left" not in state and state.get("parked"):
        return REASONS[yolo.WAITING_FOR_HUMAN]  # before 4.0.2 both ends were called backlog_empty
    return REASONS.get(state.get("stop_reason"), state.get("stop_reason") or "stopped")


def _end(state: dict) -> datetime | None:
    return events.parse_ts(state.get("ended_at") or state.get("updated_at"))


def build(vault_root: Path, state: dict) -> Summary:
    start, end = events.parse_ts(state["started_at"]), _end(state)
    log = [e for e in events.read(vault_root)
           if (ts := events.parse_ts(e.get("ts"))) and ts >= start and (end is None or ts <= end + timedelta(seconds=1))]
    agents: list[str] = []
    human: list[str] = []
    for e in log:
        if e.get("event") == "approved" and e.get("card"):
            by = str((e.get("data") or {}).get("approved_by") or "human")
            into = agents if by.startswith(operations.AGENT_PREFIX) else human
            if e["card"] not in into:
                into.append(e["card"])
    return Summary(
        reason=reason_text(state), duration=_duration(state, log, start, end), approved=agents,
        approved_by_human=human, parked=list(state.get("parked") or []),
        rejections=sum(1 for e in log if e.get("event") == "rejected"),
        left=list(state.get("left") or []), usage=state.get("usage"),
        replanned=tuple(replan.changes(state)),
        measured=tuple((e["card"], (e.get("data") or {}).get("outcome") or (e.get("data") or {}).get("problem") or "no answer")
                       for e in log if e.get("event") == "measure_finished"),
    )


def _duration(state: dict, log: list[dict], start: datetime, end: datetime | None) -> timedelta:
    """The time it was running: what passed between a stop and its resume doesn't count."""
    if end is None:
        return timedelta(0)
    total, since = timedelta(0), start
    marks = [(events.parse_ts(e["ts"]), e["event"]) for e in log if e.get("event") in ("yolo_stopped", "yolo_resumed")]
    for ts, what in sorted(marks):
        if what == "yolo_stopped" and since is not None:
            total, since = total + (min(ts, end) - since), None
        elif what == "yolo_resumed" and since is None:
            since = ts
    if since is not None and end > since:
        total += end - since
    return total


def last_finished(vault_root: Path) -> dict | None:
    """The state of the last session that was archived; one that can't be read is skipped."""
    for path in sorted((vault_root / events.LOG_DIR).glob("yolo-*.json"), reverse=True):  # named by date
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(state, dict) and events.parse_ts(state.get("started_at")):
            return state
    return None


def _time(delta: timedelta) -> str:
    minutes = round(delta.total_seconds() / 60)
    return f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"


def lines(s: Summary) -> list[str]:
    def cards(ids: list[str]) -> str:
        return f"{len(ids)}" + (f" ({', '.join(ids)})" if ids else "")

    out = [f"why it stopped: {s.reason}", f"time running: {_time(s.duration)}"]
    if s.usage:
        cost = "" if s.usage.get("unpriced") else f" · ${s.usage.get('usd', 0):.2f}"
        out.append(f"tokens: {s.usage['tokens']:,}{cost}")
    out.append(f"approved: {cards(s.approved)}")
    if s.approved_by_human:
        out.append(f"approved by you meanwhile: {cards(s.approved_by_human)}")
    out.append(f"rejections: {s.rejections}")
    out.append(f"parked: {len(s.parked)}")
    out += [f"  - {p['card']}: {p['reason']}" for p in s.parked]
    if s.measured:
        out.append(f"measured: {len(s.measured)}")
        out += [f"  - {card}: {what}" for card, what in s.measured]
    if s.replanned:
        out.append(f"explorations added: {len(s.replanned)} (they prove nothing until you promote them)")
        out += [f"  - {replan.describe(c)}" for c in s.replanned]
    parked = {p["card"] for p in s.parked}
    rest = [x for x in s.left if x["card"] not in parked]
    if rest:
        out.append(f"also left: {len(rest)}")
        out += [f"  - {x['card']}: {x['why']}" for x in rest]
    return out
