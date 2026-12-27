"""What the yolo commands and the --run loop share: one step of the state machine with its
side effects (parking, stopping, finishing), and calling the regular histos commands.

Everything here writes from the calling thread, which owns the working directory: the --run
loop does all its vault and git writes from its main thread, and worker threads only run
execute_card.
"""
from __future__ import annotations

import contextlib
import io
import os
import time
from dataclasses import dataclass, replace
from pathlib import Path

from . import branches, canvas, config, events, frontmatter, gitops, lock, notify, operations, workers, yolo, yolo_budget, yolo_summary
from .errors import HistosError
from .yolo_next import STOP, Action, decide, left, to_park


@dataclass(frozen=True)
class CliResult:
    code: int
    out: str
    err: str


def cli(vault_root: Path, *argv: str) -> CliResult:
    """Runs a histos command exactly as the CLI would, in the vault, capturing its output."""
    from .cli import build_parser  # cli imports the command modules, which import this one

    args = build_parser().parse_args(list(argv))
    out, err = io.StringIO(), io.StringIO()
    here = Path.cwd()
    os.chdir(vault_root)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = args.func(args)
    finally:
        os.chdir(here)
    return CliResult(code or 0, out.getvalue(), err.getvalue())


def budget_sources(vault_root: Path, state: dict) -> list:
    """What a session's budget is measured from: with --run, only where its workers ran; without
    it, the vault, the repository and whoever took part in the session."""
    repo = Path(state["repo"]) if state.get("repo") else None
    cfg = config.load(vault_root)
    if state.get("run") and repo is not None:
        return yolo_budget.sources_for(vault_root, cfg, worker_sources(state), run_repo=repo)
    return yolo_budget.sources_for(vault_root, cfg, worker_sources(state), repo=repo,
                                   sessions=state.get("claude_sessions") or ())


def worker_sources(state: dict) -> list[dict]:
    if not state.get("run"):
        return []
    registry = workers.load()
    return [w.token_source for w in registry.workers if w.metered] if registry else []


BUDGET_TTL = 30.0  # seconds: reading every transcript on every turn would be slow
_measured: dict[tuple, tuple[float, yolo_budget.Usage]] = {}


def budget_level(vault_root: Path, state: dict) -> str:
    if not state.get("budget"):
        return yolo_budget.OK
    key = (str(vault_root), state["session_id"])
    cached = _measured.get(key)
    if cached is None or time.monotonic() - cached[0] >= BUDGET_TTL:
        sources = budget_sources(vault_root, state)
        cached = (time.monotonic(), yolo_budget.measure(vault_root, state["started_at"], sources))
        _measured[key] = cached
    return yolo_budget.check(state["budget"], cached[1])


def _set_backlog(vault_root: Path, data: dict, card_id: str, note: str) -> None:
    card = canvas.find_card(data, card_id)
    md_path = canvas.card_file_path(vault_root, card)
    if md_path.exists():
        meta, body = frontmatter.read(md_path)
        meta.pop(operations.WORKER_KEY, None)
        meta.pop("assigned_to", None)
        meta["status_note"] = note
        frontmatter.write(md_path, meta, body)
    card["color"] = canvas.BACKLOG
    branches.recompute(vault_root, data)
    canvas.save(vault_root, data)


def park(vault_root: Path, state: dict, card_id: str, reason: str, data: dict | None = None) -> None:
    """The card leaves the session for the human: Backlog, no worker, a status_note. If it owned
    the working tree, the tree goes back to the session branch; its card branch stays."""
    data = data if data is not None else canvas.load(vault_root)
    if canvas.find_card(data, card_id)["color"] in (canvas.IN_PROGRESS, canvas.BACKLOG):
        _set_backlog(vault_root, data, card_id, f"{frontmatter.PARKED_NOTE} ({reason}) -- for the human")
    state.setdefault("parked", []).append({"card": card_id, "reason": reason, "at": yolo.now()})
    if state.get("repo_card") == card_id:
        state["repo_card"] = None
        if state.get("repo"):
            repo = Path(state["repo"])
            if state.get("run"):
                gitops.keep_unfinished(repo, state["branch"], card_id)
            gitops.return_to_session(repo, state["branch"])
    events.emit("yolo_parked", card=card_id, reason=reason)


def spent(vault_root: Path, state: dict) -> dict | None:
    """What a session that has stopped used, or None if it can't be measured."""
    if state.get("usage"):
        return state["usage"]
    until = state.get("ended_at") or state.get("updated_at")
    try:
        u = yolo_budget.measure(vault_root, state["started_at"], budget_sources(vault_root, state), until=until)
    except (HistosError, OSError, ValueError):
        return None  # a summary without tokens, never a session that can't stop
    return {"tokens": u.tokens, "usd": u.usd, "unpriced": u.unpriced}


def end(vault_root: Path, state: dict, reason: str, *, finish: bool = False) -> Path | None:
    """stop <reason>: with nothing left for the agents (backlog_empty, waiting_for_human) the
    session finishes and is archived; anything else stops it, keeping yolo.json for resume, unless
    the human closes it (`finish`). Returns the archived file. Closing a session that had already
    stopped keeps what was recorded when it did."""
    finished = finish or reason in yolo.FINISHING
    if state.get("status") == yolo.STATUS_RUNNING:
        state["ended_at"] = yolo.now()
        state["left"] = left(canvas.load(vault_root), state, vault_root)
        state["usage"] = spent(vault_root, state)
    else:
        reason = state.get("stop_reason") or reason
    state["status"] = yolo.STATUS_FINISHED if finished else yolo.STATUS_STOPPED
    state["stop_reason"] = reason
    events.emit("yolo_stopped", reason=reason, finished=finished)
    if finished:
        return yolo.archive(vault_root, state)
    yolo.save(vault_root, state)
    return None


def notify_stopped(vault_root: Path, state: dict) -> None:
    """One desktop notification per stop, with why. Called outside the vault lock: the system can
    take a few seconds. Whatever goes wrong here, the session has already stopped properly."""
    try:
        s = yolo_summary.build(vault_root, state)
        reason = s.reason[:1].upper() + s.reason[1:]
        notify.notify(f"Histos yolo: {vault_root.resolve().name}",
                      f"{reason}. {len(s.approved)} approved, {len(s.parked)} parked"
                      + (f", {len(s.measured)} measured" if s.measured else "")
                      + (f", {len(s.replanned)} explorations added" if s.replanned else "") + ".", vault_root=vault_root)
    except Exception:  # noqa: BLE001 -- best effort
        pass


def step(vault_root: Path, *, as_identity: str | None = None, busy: frozenset[str] = frozenset()) -> Action:
    """One turn of the machine under the vault lock: park what has to go, measure the budget,
    decide, and apply a stop. Returns the action (for --run, or to print for `yolo next`)."""
    stopped = None
    with lock.vault_lock(vault_root, "yolo next", actor="agent"):
        state = read_state(vault_root)
        if state.get("status") == yolo.STATUS_RUNNING:
            data = canvas.load(vault_root)
            yolo.note_claude_session(state, as_identity)
            for card_id, reason in to_park(vault_root, state, data):
                if card_id not in busy:
                    park(vault_root, state, card_id, reason, data)
            yolo.save(vault_root, state)
        level = budget_level(vault_root, state) if state.get("status") == yolo.STATUS_RUNNING else yolo_budget.OK
        action = decide(vault_root, state, as_identity=as_identity, busy=busy, budget=level)
        if action.kind == STOP and state.get("status") == yolo.STATUS_RUNNING and not busy:
            end(vault_root, state, action.reason)
            action = replace(action, left=tuple(state["left"]))
            stopped = state
    if stopped is not None:
        notify_stopped(vault_root, stopped)
    return action


def read_state(vault_root: Path) -> dict:
    session = yolo.load(vault_root)
    if session is None:
        raise HistosError("no yolo session -- the human starts one with 'histos yolo start'")
    return session.state
