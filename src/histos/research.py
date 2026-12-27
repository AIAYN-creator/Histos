"""What happens to a line of the plan when a result changes it: freeze, discard, reopen, promote.

An agent may freeze a line: it stops there, everything behind it goes on waiting and the rest of
the board carries on, so freezing is never a way round a check. Declaring a hypothesis dead,
taking up a line again and letting the plan rest on something that was only explored are the
human's. The commands ask for a real terminal, like `yolo start` (a barrier, not an OS guarantee).
"""
from __future__ import annotations

from pathlib import Path

from . import branches, canvas, events, frontmatter, operations, private, yolo
from .errors import HistosError
from .lock import locked

EXPLORATORY_KEY = "exploratory"
_FREEZABLE = (canvas.BACKLOG, canvas.BLOCKED)
_DISCARDABLE = (canvas.BACKLOG, canvas.BLOCKED, canvas.FROZEN, canvas.EXPLORED)


def _card(vault_root: Path, card_id: str) -> tuple[dict, dict]:
    data = operations._load_valid(vault_root)
    branches.recompute(vault_root, data)
    card = canvas.find_card(data, card_id)
    if card is None:
        raise HistosError(f"card '{card_id}' doesn't exist")
    return data, card


def _reason(text: str | None) -> str:
    text = (text or "").strip()
    if not text:
        raise HistosError("--reason can't be empty: it's what will be read later")
    return text


def settle(vault_root: Path, data: dict, card: dict, color: str, **meta_changes) -> None:
    """The card's new state, with whatever changes in its frontmatter (None takes a field away)."""
    path = canvas.card_file_path(vault_root, card)
    if path.exists():
        meta, body = frontmatter.read(path)
        for key, value in meta_changes.items():
            if value is None:
                meta.pop(key, None)
            else:
                meta[key] = value
        frontmatter.write(path, meta, body)
    card["color"] = color
    branches.recompute(vault_root, data)
    canvas.save(vault_root, data)


@locked("freeze", actor="agent")
def freeze(vault_root: Path, card_id: str, reason: str, identity: str | None = None, *, human: bool = False) -> None:
    reason = _reason(reason)
    session = yolo.active_session(vault_root)
    if session is not None and not human and session.role_of(identity) != "orchestrator":
        raise HistosError("in a yolo session only its orchestrator freezes a card: --as <its identity>")
    data, card = _card(vault_root, card_id)
    if private.is_private(vault_root, card_id) and not human:
        raise HistosError(f"'{card_id}' is private: only the human changes it")
    if card["color"] not in _FREEZABLE:
        raise HistosError(f"'{card_id}' is {operations.STATE_NAMES[card['color']]}: only Backlog and Blocked cards "
                          "can be frozen")
    settle(vault_root, data, card, canvas.FROZEN, status_note=f"frozen: {reason}")
    events.emit("frozen", card=card_id, reason=reason, **({"by": identity} if identity else {}))


@locked("discard")
def discard(vault_root: Path, card_id: str, reason: str) -> list[str]:
    """(Human) the line is dead. Returns the cards that aren't taken any more because of it."""
    reason = _reason(reason)
    data, card = _card(vault_root, card_id)
    if card["color"] not in _DISCARDABLE:
        what = {canvas.PENDING_REVIEW: "reject its proposal first", canvas.IN_PROGRESS: "let go of it first (unassign)",
                canvas.APPROVED: "it's already Approved"}.get(card["color"], "there's nothing to discard")
        raise HistosError(f"'{card_id}' is {operations.STATE_NAMES[card['color']]}: {what}")
    before = {c["id"] for c in canvas.cards(data) if c["color"] == canvas.BRANCH_NOT_TAKEN}
    settle(vault_root, data, card, canvas.DISCARDED, status_note=f"discarded: {reason}")
    events.emit("discarded", card=card_id, reason=reason)
    return [c["id"] for c in canvas.cards(data) if c["color"] == canvas.BRANCH_NOT_TAKEN and c["id"] not in before]


@locked("reopen")
def reopen(vault_root: Path, card_id: str, reason: str) -> str:
    """(Human) a frozen or discarded card goes back to the plan, and a measurement may be taken
    again: what the previous one gave stays written in the card and in the log. Returns its state."""
    from . import measure  # it builds on this module

    reason = _reason(reason)
    data, card = _card(vault_root, card_id)
    measured = measure.is_measure(vault_root, card)
    allowed = (canvas.FROZEN, canvas.DISCARDED) + ((canvas.APPROVED,) if measured else ())
    if card["color"] not in allowed:
        raise HistosError(f"'{card_id}' is {operations.STATE_NAMES[card['color']]}: only frozen and discarded cards, "
                          "and measurements already taken, can be reopened")
    before = operations.STATE_NAMES[card["color"]]
    settle(vault_root, data, card, canvas.BACKLOG, status_note=f"reopened: {reason}", worker=None,
           **({branches.OUTCOME_KEY: None, operations.APPROVED_BY_KEY: None} if measured else {}))
    events.emit("reopened", card=card_id, reason=reason, was=before)
    return operations.STATE_NAMES[card["color"]]


@locked("promote")
def promote(vault_root: Path, card_id: str) -> None:
    """(Human) the plan may rest on what this card explored. It's still not a measurement."""
    data, card = _card(vault_root, card_id)
    if card["color"] != canvas.EXPLORED:
        raise HistosError(f"'{card_id}' is {operations.STATE_NAMES[card['color']]}: only an Explored card is promoted")
    settle(vault_root, data, card, canvas.APPROVED, promoted=operations._now().date().isoformat())
    events.emit("promoted", card=card_id)
