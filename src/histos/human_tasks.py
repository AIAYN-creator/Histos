"""`histos done`: the human closes a task they did themselves, like running a column in the lab,
which leaves no document to propose and nothing for an eval to check (decision dec-tareas-humanas).

Only for a card assigned to the human that no agent has worked: an agent's work is reviewed with
approve. `check` says so before the human is asked to confirm, and `done` checks again inside the
lock. It can't be undone, like the rest of the human's decisions.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from . import branches, canvas, events, frontmatter, operations, yolo
from .errors import HistosError
from .lock import locked

HOURS_KEY = "human_hours"
_AGENT_WORK = ("proposed", "proposal_refused", "implementation_started", "implementation_done")


@dataclass(frozen=True)
class Task:
    """What the human is about to call done."""
    card_id: str
    title: str
    done_when: str | None


def check(vault_root: Path, card_id: str, hours: float | None = None) -> Task:
    """The task, if `done` can close it. Otherwise HistosError, with what to do instead."""
    return _checked(vault_root, card_id, hours)[0]


def _checked(vault_root: Path, card_id: str, hours: float | None) -> tuple[Task, dict, dict]:
    if hours is not None and not (math.isfinite(hours) and hours > 0):
        raise HistosError("--hours takes a number above 0 (leave it out if you don't know)")
    data = operations._load_valid(vault_root)
    branches.recompute(vault_root, data)
    card = canvas.find_card(data, card_id)
    if card is None:
        raise HistosError(f"card '{card_id}' doesn't exist")
    color = card["color"]
    if color == canvas.APPROVED:
        raise HistosError(f"'{card_id}' is already Approved")
    if color == canvas.BLOCKED:
        raise HistosError(f"'{card_id}' is Blocked: close what it depends on first")
    if color == canvas.PENDING_REVIEW:
        raise HistosError(f"'{card_id}' has a proposal waiting for you: histos approve {card_id}, or reject")
    if color not in (canvas.IN_PROGRESS, canvas.BACKLOG):
        raise HistosError(f"'{card_id}' can't be closed while it is '{operations.STATE_NAMES.get(color, color)}'")

    md_path = canvas.card_file_path(vault_root, card)
    if not md_path.exists():
        raise HistosError(f"can't find {card['file']}")
    meta, body = frontmatter.read(md_path)
    if branches.decides_a_branch(data, card_id):
        raise HistosError(f"the plan branches at '{card_id}', so it needs an outcome: propose what came out and "
                          "close it with approve --outcome")
    if meta.get(operations.ASSIGNED_KEY) != "human":
        raise HistosError(f"'{card_id}' isn't assigned to you: histos assign {card_id} --by human "
                          "(an agent's card is closed with propose and approve)")
    if _agent_worked(vault_root, card_id):
        raise HistosError(f"an agent has worked on '{card_id}': its work is closed with propose and approve")
    if yolo.active_session(vault_root) is not None:
        raise HistosError("a yolo session is running: wait for it to end, or stop it with histos yolo stop")
    if operations._is_content_tampered(vault_root, card_id, meta, body):
        raise HistosError(f"content/{card_id}.md was edited outside Histos: if that was you, "
                          f"histos accept-edit {card_id} first")
    heading = next((ln.lstrip("# ").strip() for ln in body.splitlines() if ln.startswith("# ")), "")
    return Task(card_id, heading or card_id, meta.get("done_when")), data, card


def _agent_worked(vault_root: Path, card_id: str) -> bool:
    """Whether an agent proposed, failed the evals or built it since it last entered the Backlog."""
    for record in reversed(events.read(vault_root)):
        if record.get("card") == card_id and record.get("event") in _AGENT_WORK:
            return True
        if any(t.get("card") == card_id and t.get("to") == operations.STATE_NAMES[canvas.BACKLOG]
               for t in record.get("transitions") or []):
            return False
    return False


@locked("done")
def done(vault_root: Path, card_id: str, note: str | None = None, hours: float | None = None) -> Task:
    task, data, card = _checked(vault_root, card_id, hours)
    md_path = canvas.card_file_path(vault_root, card)
    meta, body = frontmatter.read(md_path)
    note = (note or "").strip()
    if note:
        today = operations._now().astimezone().date().isoformat()
        body = f"{body.rstrip()}\n\n## Done ({today})\n\n{note}\n"
    meta[frontmatter.CONTENT_HASH_KEY] = frontmatter.body_hash(body)
    meta[operations.APPROVED_BY_KEY] = operations.APPROVED_BY_HUMAN
    if hours is not None:
        meta[HOURS_KEY] = hours
    frontmatter.clear_parked_note(meta)
    frontmatter.write(md_path, meta, body)

    card["color"] = canvas.APPROVED
    branches.recompute(vault_root, data)
    canvas.save(vault_root, data)
    events.emit("done", card=card_id, note=note or None, hours=hours)
    return task
