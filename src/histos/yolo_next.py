"""The yolo state machine (dec-yolo-loop sections 0-3, dec-yolo-workers section 2).

`decide` is the only thing that chooses what happens next: build <card>, review <card>, measure
<card>, wait or stop <reason>. `histos yolo next --as ID` prints it (a session without --run); `yolo start --run`
walks it. Same state, same answer -- --run is just a loop over it.

`to_park` says which cards have to leave the session first: 3 attempts spent, 3 rejections by a
reviewer, or a proposal that got no valid review in 3 tries (it stays a proposal, for the human).
Both are counted from events.jsonl, so they hold in both modes. The proposal of a human_only card
leaves too, and so does a card where the plan branches: only the human decides on them. A
measurement is nobody's to build or review: Histos takes it (measure.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import canvas, contract, critical, events, frontmatter, gitops, human_only, measure, operations, private, yolo, yolo_budget, yolo_time
from .errors import HistosError
from .hostqueue import uses_repo

BUILD, REVIEW, MEASURE, WAIT, STOP = "build", "review", "measure", "wait", "stop"
MAX_REJECTIONS = 3


@dataclass(frozen=True)
class Action:
    kind: str
    card: str | None = None
    reason: str | None = None
    left: tuple = field(default=(), compare=False)  # when this turn stopped the session: left()

    def __str__(self) -> str:
        return " ".join(x for x in (self.kind, self.card or self.reason) if x)


def _ordered(vault_root: Path, data: dict) -> list[str]:
    """Critical path first, then canvas order."""
    path = critical.current_path(vault_root, data)
    first = list(path.cards) if path is not None else []
    rest = [c["id"] for c in canvas.cards(data) if c["id"] not in first]
    return first + rest


def rejections(log: list[dict], card_id: str, since: str) -> int:
    return sum(1 for e in log if e.get("card") == card_id and e.get("event") == "rejected"
               and events.at_or_after(e.get("ts"), since)
               and str((e.get("data") or {}).get("rejected_by", "")).startswith(operations.AGENT_PREFIX))


def to_park(vault_root: Path, state: dict, data: dict) -> list[tuple[str, str]]:
    log = events.read(vault_root)
    since = state["started_at"]
    parked = yolo.parked_ids(state)
    humans = human_only.patterns(vault_root, state)
    out = []
    for card_id in state.get("cards") or {}:
        card = canvas.find_card(data, card_id)
        if card is None or card_id in parked:
            continue
        if card["color"] == canvas.PENDING_REVIEW:
            if human_only.decides(data, card_id, humans):
                out.append((card_id, human_only.KEY))
                continue
            # No valid review in 3 tries (failed runs or invalid verdicts since the proposal): the
            # proposal waits for the human instead of being reviewed forever (pru-v400-clis-reales).
            if contract.attempts_used(log, card_id, role="reviewer", since=since) >= contract.MAX_ATTEMPTS:
                out.append((card_id, "review_attempts"))
            continue
        if card["color"] not in (canvas.BACKLOG, canvas.IN_PROGRESS):
            continue
        if contract.attempts_used(log, card_id, since=since) >= contract.MAX_ATTEMPTS:
            out.append((card_id, "attempts"))
        elif rejections(log, card_id, since) >= MAX_REJECTIONS:
            out.append((card_id, "rejections"))
    return out


def _worker_of(vault_root: Path, card: dict) -> str | None:
    path = canvas.card_file_path(vault_root, card)
    return frontmatter.read(path)[0].get(operations.WORKER_KEY) if path.exists() else None


def _taken_by(vault_root: Path, state: dict, data: dict) -> dict[str, str]:
    """Without --run: the cards under way that one of the session's own identities holds or
    proposed, even if the state doesn't list them -- a proposal left by a previous session, or by
    a version that didn't record them. With --run the state always lists them."""
    if state.get("run"):
        return {}
    makers = {i for role in ("builder", "orchestrator") for i in state["roles"].get(role, [])}
    taken = {}
    for card in canvas.cards(data):
        if card["color"] not in (canvas.IN_PROGRESS, canvas.PENDING_REVIEW):
            continue
        holder = _worker_of(vault_root, card)  # propose keeps the worker, so it covers both states
        if holder in makers:
            taken[card["id"]] = holder
    return taken


def decide(vault_root: Path, state: dict, data: dict | None = None, *, as_identity: str | None = None,
           busy: frozenset[str] | set[str] = frozenset(), budget: str = yolo_budget.OK) -> Action:
    if state.get("status") != yolo.STATUS_RUNNING:
        return Action(STOP, reason=state.get("stop_reason") or "human")
    if budget == yolo_budget.EXHAUSTED:
        return Action(STOP, reason="budget")
    data = data if data is not None else canvas.load(vault_root)
    session = yolo.YoloSession(state["session_id"], state["status"],
                               {r: tuple(state["roles"].get(r, [])) for r in yolo.ROLES},
                               dict(state.get("cards") or {}), state)
    role = session.role_of(as_identity) if as_identity else None
    can_build = as_identity is None or role in ("builder", "orchestrator")
    can_review = as_identity is None or role in ("reviewer", "orchestrator")
    taken = _taken_by(vault_root, state, data)
    mine = set(state.get("cards") or {}) | set(taken)
    hidden = private.patterns(vault_root)
    # A private card is the human's: an agent can't read it, so it can't build or review it either.
    parked = yolo.parked_ids(state) | {c["id"] for c in canvas.cards(data) if private.matches(c["id"], hidden)}
    # A human_only card is built like any other, but its proposal is never handed out for review.
    humans = human_only.patterns(vault_root, state)
    parked |= {c["id"] for c in canvas.cards(data)
               if c["color"] == canvas.PENDING_REVIEW and human_only.decides(data, c["id"], humans)}
    pending_measures, measuring = _measurements(vault_root, data)
    parked |= {cid for cid, why in pending_measures.items() if why}  # they wait for the human
    order = _ordered(vault_root, data)
    color = {c["id"]: c["color"] for c in canvas.cards(data)}

    # The reserve and the time limit are one rule: no new cards, and what's under way finishes.
    closing = "budget" if budget == yolo_budget.RESERVE else yolo.DEADLINE if yolo_time.passed(state) else None

    if can_review:
        for card_id in order:
            if card_id in mine and card_id not in busy and card_id not in parked \
                    and color.get(card_id) == canvas.PENDING_REVIEW:
                if as_identity and (as_identity in session.builders_of(card_id) or as_identity == taken.get(card_id)):
                    continue
                return Action(REVIEW, card_id)

    # A measurement needs committed code, and the working tree has a single owner.
    code_under_way = any(uses_repo(c) and color.get(c) in (canvas.IN_PROGRESS, canvas.PENDING_REVIEW)
                         for c in mine if c not in parked)
    cut = [c for c in measuring if c not in busy and not measure.is_running(vault_root)]
    if can_build and cut:
        return Action(MEASURE, cut[0])  # its run was cut short: `begin` freezes it for the human

    if can_build:
        for card_id in order:  # under way: keep going (a failed attempt, a resumed session)
            if card_id in mine and card_id not in busy and card_id not in parked \
                    and color.get(card_id) == canvas.IN_PROGRESS:
                holder = _worker_of(vault_root, canvas.find_card(data, card_id))
                if as_identity is None or holder == as_identity:
                    return Action(BUILD, card_id)
        parked |= set(waiting_merge(data, state))
        owner = state.get("repo_card")
        for card_id in order:
            if color.get(card_id) != canvas.BACKLOG or card_id in busy or card_id in parked:
                continue
            if closing and card_id not in mine:
                continue  # only what's under way (e.g. a rejected card) goes on
            if card_id in pending_measures:
                if code_under_way or measuring:
                    continue
                return Action(MEASURE, card_id)
            if uses_repo(card_id) and measuring:
                continue
            if uses_repo(card_id) and owner and owner != card_id:
                continue  # one code card owns the working tree until it's integrated or parked
            return Action(BUILD, card_id)

    outstanding = busy or measuring or any(color.get(c) in (canvas.IN_PROGRESS, canvas.PENDING_REVIEW)
                              for c in mine if c not in parked)
    if outstanding:
        return Action(WAIT)
    if closing and _any_backlog(color, parked):
        # A card of the session back in Backlog (a rejection) still has to be built: whoever asks
        # and can't build it waits for the one who can.
        under_way = as_identity and any(color.get(c) == canvas.BACKLOG for c in mine if c not in parked)
        return Action(WAIT) if under_way else Action(STOP, reason=closing)
    if as_identity and _any_backlog(color, parked):
        return Action(WAIT)
    done = all(c in canvas.CLOSED for c in color.values())
    return Action(STOP, reason=yolo.BACKLOG_EMPTY if done else yolo.WAITING_FOR_HUMAN)


def _measurements(vault_root: Path, data: dict) -> tuple[dict[str, str | None], list[str]]:
    """(the measurements in Backlog, each with why Histos can't take it yet or None; those under way)."""
    waiting, running, log = {}, [], None
    for card in canvas.cards(data):
        if card["color"] not in (canvas.BACKLOG, canvas.IN_PROGRESS) or not measure.is_measure(vault_root, card):
            continue
        if card["color"] == canvas.IN_PROGRESS:
            running.append(card["id"])
        else:
            log = events.read(vault_root) if log is None else log
            waiting[card["id"]] = measure.not_ready(vault_root, data, card, log)
    return waiting, running


def unapproved_measurements(vault_root: Path, data: dict) -> dict[str, str]:
    """Every open measurement the session would stop at, and why: said before it starts."""
    log = events.read(vault_root)
    return {c["id"]: why for c in canvas.cards(data)
            if c["color"] in (canvas.BACKLOG, canvas.BLOCKED) and measure.is_measure(vault_root, c)
            and (why := measure.not_ready(vault_root, data, c, log))}


def waiting_merge(data: dict, state: dict) -> dict[str, str]:
    """With --run: the Backlog cards that depend on a code card approved by the human, whose branch
    isn't in the yolo branch yet, and that branch. Built now, they would miss its code. It asks git,
    not the session's record, so it also holds for a branch a previous session left."""
    if not state.get("run") or not state.get("repo"):
        return {}
    color = {c["id"]: c["color"] for c in canvas.cards(data)}
    needs = {cid: [d for e in canvas.incoming_edges(data, cid)
                   if uses_repo(d := e["fromNode"]) and color.get(d) == canvas.APPROVED]
             for cid, c in color.items() if c == canvas.BACKLOG}
    if not any(needs.values()):
        return {}
    unmerged = gitops.unmerged_cards(Path(state["repo"]), state["branch"])
    return {cid: gitops.card_branch(state["branch"], missing[0])
            for cid, deps in needs.items() if (missing := [d for d in deps if d in unmerged])}


def left(data: dict, state: dict, vault_root: Path | None = None) -> list[dict]:
    """The cards not approved yet and what each one waits for, parked ones first: they're usually
    what holds the rest."""
    parked = {p["card"]: p["reason"] for p in state.get("parked") or []}
    by_id = {c["id"]: c for c in canvas.cards(data)}
    try:
        merges = waiting_merge(data, state)
    except (HistosError, OSError):
        merges = {}  # a session can always stop, even if its repository is gone
    measures = _measurements(vault_root, data)[0] if vault_root is not None else {}
    out = []
    for card_id, card in by_id.items():
        if card["color"] in canvas.CLOSED:
            continue
        if card_id in parked:
            why = f"parked: {parked[card_id]}"
        elif card["color"] == canvas.BLOCKED:
            needs = [e["fromNode"] for e in canvas.incoming_edges(data, card_id)
                     if by_id.get(e["fromNode"], card)["color"] != canvas.APPROVED]
            why = "blocked by " + ", ".join(needs)
        elif card["color"] == canvas.FROZEN:
            why = _note(vault_root, card) or "frozen"
        elif measures.get(card_id):
            why = measures[card_id]
        elif card_id in merges:
            why = f"waits for you to merge {merges[card_id]} into {state['branch']}"
        else:
            why = operations.STATE_NAMES[card["color"]].lower()
        out.append({"card": card_id, "why": why})
    return sorted(out, key=lambda x: x["card"] not in parked)


def _note(vault_root: Path | None, card: dict) -> str | None:
    path = canvas.card_file_path(vault_root, card) if vault_root is not None else None
    return frontmatter.read(path)[0].get("status_note") if path is not None and path.exists() else None


def _any_backlog(color: dict, parked: set[str]) -> bool:
    return any(c == canvas.BACKLOG and cid not in parked for cid, c in color.items())
