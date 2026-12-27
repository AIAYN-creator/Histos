"""Which cards can start, and which branch of the plan was taken (docs/canvas-schema.md).

An arrow may carry a condition, `if yes`, `if no` or `if inconclusive`: it only opens with that
answer from the card it leaves. The answer is the `outcome` in that card's frontmatter; a discarded
card answers `no`. When an arrow can no longer open, the card behind it isn't Blocked, which would
be for ever, but Branch not taken.

Where two branches meet again, the one not taken doesn't hold the card up: a dead dependency is
let go if another one, still alive, comes from the other side of the same decision. If not, the
card needed something that will never exist, and it isn't taken either.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import canvas, frontmatter
from .errors import HistosError

OUTCOME_KEY = "outcome"
OUTCOMES = canvas.OUTCOMES

# Recomputed freely from the graph, in any direction.
_DERIVED = {canvas.BLOCKED, canvas.BACKLOG, canvas.BRANCH_NOT_TAKEN}


@dataclass
class _Standing:
    dead: bool = False
    ready: bool = True
    killers: set[str] = field(default_factory=set)     # the decisions that closed its way
    conditions: set[str] = field(default_factory=set)  # the decisions it hangs from, while alive


def decides_a_branch(data: dict, card_id: str) -> bool:
    """Whether arrows with a condition leave this card: closing it takes an outcome."""
    return any(e["fromNode"] == card_id and canvas.conditions(e) for e in canvas.dependency_edges(data))


def branches_of(data: dict, card_id: str) -> dict[str, list[str]]:
    """outcome -> the cards it opens."""
    opens: dict[str, list[str]] = {o: [] for o in OUTCOMES}
    for e in canvas.dependency_edges(data):
        if e["fromNode"] == card_id:
            for outcome in canvas.conditions(e):
                opens[outcome].append(e["toNode"])
    return {o: sorted(ids) for o, ids in opens.items()}


def outcomes(vault_root: Path, data: dict) -> dict[str, str]:
    """The recorded answer of the cards that arrows with a condition leave. Reads only those."""
    found = {}
    by_id = {c["id"]: c for c in canvas.cards(data)}
    for card_id in {e["fromNode"] for e in canvas.dependency_edges(data) if canvas.conditions(e)}:
        path = canvas.card_file_path(vault_root, by_id[card_id])
        try:
            answer = frontmatter.read(path)[0].get(OUTCOME_KEY) if path.exists() else None
        except HistosError:
            answer = None  # its file can't be read: the branch waits, `validate` says why
        if answer in OUTCOMES:
            found[card_id] = answer
    return found


def recompute(vault_root: Path, data: dict) -> bool:
    return derive(data, outcomes(vault_root, data))


def derive(data: dict, answers: dict[str, str] | None = None) -> bool:
    """Blocked, Backlog and Branch not taken come from the graph, whatever the card had before.
    In progress only drops out (e.g. `link` gave it a new dependency); it's never restored from
    here: a card that gets unblocked lands in Backlog and needs 'assign' again. The rest have a
    decision behind them and are left alone. True if anything changed."""
    answers = answers or {}
    by_id = {c["id"]: c for c in canvas.cards(data)}
    incoming: dict[str, list[dict]] = defaultdict(list)
    for e in data.get("edges", []):
        incoming[e["toNode"]].append(e)
    standing: dict[str, _Standing] = {}
    changed = False
    for card_id in _dependencies_first(by_id, incoming):
        card, here = by_id[card_id], _Standing()
        dead: list[set[str]] = []
        for e in incoming[card_id]:
            verdict, decisions = _through(e, by_id, standing, answers)
            if verdict == "dead":
                dead.append(decisions)
                continue
            here.conditions |= decisions
            here.ready = here.ready and verdict == "open"
        for killers in dead:
            if not killers & here.conditions:  # no other side of that decision reaches it
                here.dead = True
                here.killers |= killers
        standing[card_id] = here
        color = card.get("color")
        if here.dead:
            target = canvas.BRANCH_NOT_TAKEN
        elif not here.ready:
            target = canvas.BLOCKED
        else:
            target = canvas.BACKLOG if color in _DERIVED else color
        if color in _DERIVED | {canvas.IN_PROGRESS} and color != target:
            card["color"] = target
            changed = True
    return changed


def _through(edge: dict, by_id: dict, standing: dict[str, _Standing], answers: dict[str, str]) -> tuple[str, set[str]]:
    """What an arrow says about the card it reaches: open, waiting or dead, and the decisions
    behind that."""
    source = edge["fromNode"]
    if source not in by_id or source not in standing:
        return "waiting", set()  # not a card, or part of a cycle that `validate` reports
    color, behind = by_id[source].get("color"), standing[source]
    wanted = canvas.conditions(edge)
    if color == canvas.BRANCH_NOT_TAKEN:
        return "dead", behind.killers
    if color == canvas.DISCARDED:
        return ("open", behind.conditions | {source}) if "no" in wanted else ("dead", {source})
    decisions = behind.conditions | ({source} if wanted else set())
    if color == canvas.APPROVED:
        if not wanted:
            return "open", decisions
        answer = answers.get(source)
        if answer is None:
            return "waiting", decisions
        return ("open", decisions) if answer in wanted else ("dead", {source})
    if color == canvas.EXPLORED and canvas.is_exploring(edge):
        return "open", decisions
    return "waiting", decisions


def _dependencies_first(by_id: dict, incoming: dict[str, list[dict]]) -> list[str]:
    """Cards in a cycle are left out: the canvas isn't valid with one."""
    pending = {cid: {e["fromNode"] for e in incoming[cid] if e["fromNode"] in by_id} for cid in by_id}
    after: dict[str, list[str]] = defaultdict(list)
    for cid, needs in pending.items():
        for d in needs:
            after[d].append(cid)
    ready = [cid for cid, needs in pending.items() if not needs]
    for cid in ready:  # grows while it's walked
        for child in after[cid]:
            pending[child].discard(cid)
            if not pending[child]:
                ready.append(child)
    return ready
