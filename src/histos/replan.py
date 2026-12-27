"""`histos yolo replan`: the orchestrator adds cards halfway through a yolo session.

A result can ask for work nobody planned. With `yolo start --allow-replan [N]` the human lets the
session's orchestrator, and nobody else, add up to N cards, always with a reason. They explore:
their arrows say `explore`, once approved they end up Explored and not Approved, and nothing in
the plan rests on them until the human promotes them.

It can only add. Retiring a card or loosening a dependency would be a way round a check that
didn't pass; a line that makes no sense any more is frozen (research.py), and what the plan already
foresaw needs no replanning: arrows with a condition choose the branch (branches.py).
Everything here assumes the caller holds the vault lock.
"""
from __future__ import annotations

from pathlib import Path

from . import canvas, events, frontmatter, operations, private, research, yolo
from .errors import HistosError

KEY = "replan"
DEFAULT_MAX = 20


def allowance(limit: int | None) -> dict | None:
    """The session's `replan` entry for --allow-replan N, or None without the flag."""
    if limit is None:
        return None
    if limit < 1:
        raise HistosError("--allow-replan needs a number of cards of 1 or more")
    return {"max": limit, "changes": []}


def changes(state: dict) -> list[dict]:
    return list((state.get(KEY) or {}).get("changes") or [])


def describe(change: dict) -> str:
    cards = ", ".join(change.get("depends_on") or [])
    return f"added {change['card']}" + (f" (after {cards})" if cards else "") + f": {change['reason']}"


def _check_allowed(state: dict, identity: str, reason: str) -> None:
    if state.get("status") != yolo.STATUS_RUNNING:
        raise HistosError("the yolo session isn't running")
    entry = state.get(KEY)
    if not entry:
        raise HistosError("this session can't replan: the human didn't start it with --allow-replan")
    if identity not in state["roles"].get("orchestrator", []):
        raise HistosError(f"only the session's orchestrator replans, and '{identity}' isn't it")
    if not reason:
        raise HistosError("--reason can't be empty: it's what the human reads afterwards")
    if len(entry["changes"]) >= entry["max"]:
        raise HistosError(f"the session has added its {entry['max']} cards -- leave the rest for the human")


def add(vault_root: Path, state: dict, card_id: str, identity: str, reason: str, *, title: str, done_when: str,
        description: str | None = None, depends_on: list[str] | None = None) -> dict:
    _check_allowed(state, identity, reason)
    if not canvas.is_valid_card_id(card_id):
        raise HistosError(f"id '{card_id}' is not valid -- only letters, numbers, '_' and '-'")
    if not (title or "").strip() or not (done_when or "").strip():
        raise HistosError("a new card needs --title and --done-when")
    data = operations._load_valid(vault_root)
    # Its .md too: an archived card isn't on the board, but the id is taken.
    if canvas.find_card(data, card_id) is not None or (vault_root / "content" / f"{card_id}.md").exists():
        raise HistosError(f"the id '{card_id}' is already used, by a card on the board or by an archived one")
    deps = list(dict.fromkeys(depends_on or []))
    hidden = private.patterns(vault_root)
    for dep in deps:
        if dep == card_id:
            raise HistosError(f"'{card_id}' can't depend on itself")
        if canvas.find_card(data, dep) is None:
            raise HistosError(f"card '{dep}' doesn't exist")
        if private.matches(dep, hidden):
            raise HistosError(f"'{dep}' is private: only the human changes it")
    node = operations.create_card(vault_root, data, card_id, title, description=description, depends_on=deps,
                                  done_when=done_when, label=canvas.EXPLORE_LABEL)
    path = canvas.card_file_path(vault_root, node)
    meta, body = frontmatter.read(path)
    meta[research.EXPLORATORY_KEY] = True
    frontmatter.write(path, meta, body)
    canvas.save(vault_root, data)
    change = {"at": yolo.now(), "by": identity, "card": card_id, "reason": reason, **({"depends_on": deps} if deps else {})}
    state[KEY]["changes"].append(change)
    events.emit("yolo_replanned", card=card_id, **{k: v for k, v in change.items() if k not in ("at", "card")})
    return change
