"""`histos yolo replan`: the orchestrator changes the board halfway through a yolo session.

Research changes course: a result can make a card pointless or ask for new ones. With
`yolo start --allow-replan [N]` the human lets the session's orchestrator, and nobody else, add
cards, change dependencies and retire cards, N times at most and always with a reason. Nothing is
deleted: a retired card moves to retired.canvas and its .md stays in content/. Every change is
recorded, and `yolo status` and the closing notification show them.

What it can't do, so that replanning is never a way round a check that didn't pass: touch a card
that is under way, proposed or approved; retire one that is set aside for the human, that matches
`human_only` or that has a rejected or failed attempt (a copy of it would start counting from
zero); or take a card out from behind a `human_only` card the human hasn't
approved. Everything here assumes the caller holds the vault lock.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import archive, canvas, events, frontmatter, human_only, operations, private, yolo
from .errors import HistosError
from .fsutil import write_text_atomic

KEY = "replan"
DEFAULT_MAX = 20
ADD, LINK, UNLINK, RETIRE = "add", "link", "unlink", "retire"
_OPEN = (canvas.BACKLOG, canvas.BLOCKED)


def allowance(limit: int | None) -> dict | None:
    """The session's `replan` entry for --allow-replan N, or None without the flag."""
    if limit is None:
        return None
    if limit < 1:
        raise HistosError("--allow-replan needs a number of changes of 1 or more")
    return {"max": limit, "changes": []}


def changes(state: dict) -> list[dict]:
    return list((state.get(KEY) or {}).get("changes") or [])


def describe(change: dict) -> str:
    cards = ", ".join(change.get("depends_on") or [])
    what = {ADD: f"added {change['card']}" + (f" (depends on {cards})" if cards else ""),
            LINK: f"{change['card']} now depends on {cards}",
            UNLINK: f"{change['card']} no longer depends on {cards}",
            RETIRE: f"retired {change['card']}"}[change["action"]]
    return f"{what}: {change['reason']}"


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
        raise HistosError(f"the session has used its {entry['max']} board changes -- leave the rest for the human")


def _card(data: dict, card_id: str, hidden: tuple[str, ...]) -> dict:
    card = canvas.find_card(data, card_id)
    if card is None:
        raise HistosError(f"card '{card_id}' doesn't exist")
    if private.matches(card_id, hidden):
        raise HistosError(f"'{card_id}' is private: only the human changes it")
    return card


def _open_card(data: dict, card_id: str, hidden: tuple[str, ...]) -> dict:
    card = _card(data, card_id, hidden)
    if card["color"] not in _OPEN:
        raise HistosError(f"'{card_id}' is {operations.STATE_NAMES[card['color']]}: only Backlog and Blocked cards "
                          "can be replanned")
    return card


def _check_dependencies(data: dict, card_id: str, depends_on: list[str], hidden: tuple[str, ...]) -> None:
    for dep in depends_on:
        if dep == card_id:
            raise HistosError(f"'{card_id}' can't depend on itself")
        _card(data, dep, hidden)


def _gates(data: dict, card_id: str, humans: tuple[str, ...]) -> set[str]:
    """The human_only cards not approved yet that hold this one, however far up. Only arrows
    count: they are what keeps a card Blocked."""
    color = {c["id"]: c["color"] for c in canvas.cards(data)}
    seen: set[str] = set()
    todo = [card_id]
    while todo:
        for edge in canvas.incoming_edges(data, todo.pop()):
            if edge["fromNode"] not in seen:
                seen.add(edge["fromNode"])
                todo.append(edge["fromNode"])
    return {c for c in seen if human_only.matches(c, humans) and color.get(c) != canvas.APPROVED}


def _setbacks(vault_root: Path, card_id: str) -> int:
    return sum(1 for e in events.read(vault_root)
               if e.get("card") == card_id and e.get("event") in ("rejected", "proposal_refused", "output_rejected"))


def _record(state: dict, action: str, card_id: str, identity: str, reason: str, **extra) -> dict:
    change = {"at": yolo.now(), "by": identity, "action": action, "card": card_id, "reason": reason,
              **{k: v for k, v in extra.items() if v}}
    state[KEY]["changes"].append(change)
    events.emit("yolo_replanned", card=card_id, **{k: v for k, v in change.items() if k not in ("at", "card")})
    return change


def add(vault_root: Path, state: dict, card_id: str, identity: str, reason: str, *, title: str, done_when: str,
        description: str | None = None, depends_on: list[str] | None = None) -> dict:
    _check_allowed(state, identity, reason)
    if not canvas.is_valid_card_id(card_id):
        raise HistosError(f"id '{card_id}' is not valid -- only letters, numbers, '_' and '-'")
    if not (title or "").strip() or not (done_when or "").strip():
        raise HistosError("a new card needs --title and --done-when")
    data = operations._load_valid(vault_root)
    # Its .md too: a retired or archived card isn't on the board, but the id is taken.
    if canvas.find_card(data, card_id) is not None or (vault_root / "content" / f"{card_id}.md").exists():
        raise HistosError(f"the id '{card_id}' is already used, by a card on the board or by one retired or archived")
    deps = list(dict.fromkeys(depends_on or []))
    _check_dependencies(data, card_id, deps, private.patterns(vault_root))
    operations.create_card(vault_root, data, card_id, title, description=description, depends_on=deps,
                           done_when=done_when)
    canvas.save(vault_root, data)
    return _record(state, ADD, card_id, identity, reason, depends_on=deps)


def link(vault_root: Path, state: dict, card_id: str, identity: str, reason: str, depends_on: list[str]) -> dict:
    _check_allowed(state, identity, reason)
    data = operations._load_valid(vault_root)
    hidden = private.patterns(vault_root)
    _open_card(data, card_id, hidden)
    deps = list(dict.fromkeys(depends_on))
    _check_dependencies(data, card_id, deps, hidden)
    for dep in deps:
        canvas.add_edge(data, dep, card_id)
    cycle = canvas.detect_cycle(data)
    if cycle:
        raise HistosError(f"that dependency would form a cycle: {' -> '.join(cycle)}")
    canvas.recompute_blocked(data)
    canvas.save(vault_root, data)
    events.emit("dependency_added", card=card_id, depends_on=deps)
    return _record(state, LINK, card_id, identity, reason, depends_on=deps)


def unlink(vault_root: Path, state: dict, card_id: str, identity: str, reason: str, removed: list[str]) -> dict:
    _check_allowed(state, identity, reason)
    data = operations._load_valid(vault_root)
    _open_card(data, card_id, private.patterns(vault_root))
    deps = list(dict.fromkeys(removed))
    humans = human_only.patterns(vault_root, state)
    before = _gates(data, card_id, humans)
    left = {**data, "edges": [e for e in data.get("edges", [])
                              if not (e["toNode"] == card_id and e["fromNode"] in deps)]}
    lost = before - _gates(left, card_id, humans)
    if lost:
        raise HistosError(f"'{card_id}' would no longer wait for {', '.join(sorted(lost))}, which only the human "
                          "decides on")
    operations.remove_dependencies(vault_root, data, card_id, deps)
    return _record(state, UNLINK, card_id, identity, reason, depends_on=deps)


def retire(vault_root: Path, state: dict, card_id: str, identity: str, reason: str) -> dict:
    """Off the board, into retired.canvas. Its .md stays where it was, with the reason in its note."""
    _check_allowed(state, identity, reason)
    data = operations._load_valid(vault_root)
    card = _open_card(data, card_id, private.patterns(vault_root))
    if human_only.matches(card_id, human_only.patterns(vault_root, state)):
        raise HistosError(f"'{card_id}' is one of the cards only the human decides on")
    if card_id in yolo.parked_ids(state):
        raise HistosError(f"'{card_id}' is set aside for the human")
    spent = _setbacks(vault_root, card_id)
    if spent:
        raise HistosError(f"'{card_id}' has {spent} rejected or failed attempt(s): only the human retires it. Go on with "
                          "it, or let its builder set it aside with 'histos yolo park'")
    waiting = sorted(archive._open_dependents(vault_root, data).get(card_id) or ())
    if waiting:
        raise HistosError(f"{', '.join(waiting)} still depend(s) on '{card_id}': retire or relink them first")

    target = archive._resolve_target(vault_root, canvas.RETIRED_FILENAME)
    kept = archive._load_target_canvas(target)
    kept["nodes"] = [n for n in kept["nodes"] if n.get("id") != card_id] + [card]
    data["nodes"] = [n for n in data["nodes"] if n.get("id") != card_id]
    data["edges"] = [e for e in data.get("edges", []) if card_id not in (e["fromNode"], e["toNode"])]
    write_text_atomic(target, json.dumps(kept, indent=2, ensure_ascii=False) + "\n")
    md_path = canvas.card_file_path(vault_root, card)
    if md_path.exists():
        meta, body = frontmatter.read(md_path)
        meta["status_note"] = f"yolo: retired by {identity} -- {reason}"
        frontmatter.write(md_path, meta, body)
    canvas.save(vault_root, data)
    return _record(state, RETIRE, card_id, identity, reason)
