"""Structured, non-printing core for the human-facing commands (init, status, diff, approve,
reject, arrange). Each function takes an explicit vault_root, returns a small dataclass on
success, and raises canvas.HistosError on failure -- no print(), no argparse, no Path.cwd().

This is what both the CLI (src/histos/cli.py, which wraps these in try/except and prints)
and the desktop app call, so there is exactly one implementation of what each action does.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path
from typing import Optional

from . import __version__, branches, canvas, config, estimates, events, frontmatter, history, mirror, pauses, tokens, undo, validation, yolo
from .fsutil import copy_file_atomic, write_text_atomic
from .lock import locked

STATE_NAMES = {
    canvas.BLOCKED: "Blocked",
    canvas.IN_PROGRESS: "In progress",
    canvas.PENDING_REVIEW: "Proposal pending review",
    canvas.APPROVED: "Approved",
    canvas.DEPENDENCY_CHANGE_REQUEST: "Dependency change request",
    canvas.BACKLOG: "Backlog",
    canvas.FROZEN: "Frozen",
    canvas.DISCARDED: "Discarded",
    canvas.BRANCH_NOT_TAKEN: "Branch not taken",
    canvas.EXPLORED: "Explored",
}

_STATUS_ORDER = [
    canvas.BACKLOG, canvas.BLOCKED, canvas.IN_PROGRESS,
    canvas.PENDING_REVIEW, canvas.DEPENDENCY_CHANGE_REQUEST, canvas.FROZEN, canvas.EXPLORED, canvas.APPROVED,
    canvas.BRANCH_NOT_TAKEN, canvas.DISCARDED,
]

PROPOSALS_DIR = "proposals"
APPROVED_DIR = "approved"
# Vaults created before this English rename have these on disk instead. Never created anew --
# only used to keep an existing vault working with the folder names it already has.
_LEGACY_PROPOSALS_DIR = "propuestas"
_LEGACY_APPROVED_DIR = "aprobados"
# Who works an In progress card ('parent', 'sub-cap3'...), set by `assign --worker`.
WORKER_KEY = "worker"
ASSIGNED_KEY = "assigned_to"  # "agent" or "human", set by `assign --by`
APPROVED_MODEL_KEY = "approved_model"
APPROVED_EXECUTOR_KEY = "approved_executor"
# Last evals run on a proposal for the card -- written by propose, see the frontmatter schema.
EVAL_RESULTS_KEY = "eval_results"
# Who decided on the card (v4.0 trust model): "human", or "agent:<reviewer>" in a yolo session.
# An approved card without the field was approved by a human (every card before v4.0).
APPROVED_BY_KEY = "approved_by"
APPROVED_BY_HUMAN = "human"
AGENT_PREFIX = "agent:"
# Who wrote the pending proposal (the card's worker at propose time), and their yolo role if any.
PROPOSED_BY_KEY = "proposed_by"
YOLO_ROLE_KEY = "yolo_role"
V3_CONFIG_TEMPLATE = "histos.config.yaml"
V3_EVALS_TEMPLATES = ["evals/basics.yaml", "evals/examples.yaml"]
# Only applies to the guide files (its evals' `only` names them), so unlike the two above it's
# added to an evals/ folder that already exists: it can't change how any card is checked.
GUIDE_EVALS_TEMPLATE = "evals/guides.yaml"
AGENT_TEMPLATES = ["AGENTS.md", "CLAUDE.md", ".claude/settings.json"]


def _existing_dirname(vault_root: Path, current: str, legacy: str) -> str:
    """A vault only has the legacy folder if it was created before the rename -- new vaults
    never do, so this always resolves to `current` for them. Keeps old vaults on their
    original folder instead of fragmenting into a second, differently-named one.
    """
    if (vault_root / legacy).is_dir() and not (vault_root / current).is_dir():
        return legacy
    return current


def _proposal_path(vault_root: Path, card_id: str) -> Path:
    dirname = _existing_dirname(vault_root, PROPOSALS_DIR, _LEGACY_PROPOSALS_DIR)
    return vault_root / dirname / f"{card_id}.md"


def _approved_path(vault_root: Path, card_id: str) -> Path:
    dirname = _existing_dirname(vault_root, APPROVED_DIR, _LEGACY_APPROVED_DIR)
    return vault_root / dirname / f"{card_id}.md"


def _load_valid(vault_root: Path) -> dict:
    data = canvas.load(vault_root)
    errors = validation.validate_all(data)
    if errors:
        raise canvas.HistosError(
            "the canvas is not valid -- fix it before continuing ('histos validate' for detail):\n"
            + "\n".join(f"  - {e}" for e in errors)
        )
    return data


def _install_agent_templates(vault_root: Path) -> list[str]:
    """Copies the bundled AGENTS.md/CLAUDE.md/.claude/settings.json into the vault, skipping
    any that already exist. Returns one warning string per file skipped this way -- the
    caller decides how to surface that (cmd_init prints it; a GUI could show a toast).
    """
    warnings = []
    for rel_path in AGENT_TEMPLATES:
        target = vault_root / rel_path
        if target.exists():
            warnings.append(
                f"{rel_path} already exists, leaving it alone -- copy the reference content by hand if you want it"
            )
            continue
        ref = resources.files("histos").joinpath("templates", *rel_path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(target, ref.read_text(encoding="utf-8"))
    return warnings


@dataclass
class InitResult:
    vault_root: Path
    template_warnings: list[str]


@locked("init")
def init_vault(vault_root: Path) -> InitResult:
    canvas_path = canvas.vault_canvas_path(vault_root)
    if canvas_path.exists():
        raise canvas.HistosError(f"{canvas_path} already exists")
    (vault_root / "content").mkdir(parents=True, exist_ok=True)
    (vault_root / PROPOSALS_DIR).mkdir(parents=True, exist_ok=True)
    (vault_root / APPROVED_DIR).mkdir(parents=True, exist_ok=True)
    canvas.save(vault_root, {"nodes": [canvas.build_legend_node()], "edges": []})
    warnings = _install_agent_templates(vault_root) + _install_v3_config(vault_root)
    events.emit("vault_created", version=__version__)
    return InitResult(vault_root=vault_root, template_warnings=warnings)


def _install_v3_config(vault_root: Path) -> list[str]:
    """histos.config.yaml and an evals/ folder, each only if it isn't there yet. The bundled
    evals go in only when there's no evals/ folder at all, so they never add active evals
    next to ones the human already wrote."""
    to_install = []
    warnings = []
    if (vault_root / V3_CONFIG_TEMPLATE).exists():
        warnings.append(f"{V3_CONFIG_TEMPLATE} already exists, leaving it alone")
    else:
        to_install.append(V3_CONFIG_TEMPLATE)
    if (vault_root / "evals").exists():
        warnings.append("evals/ already exists, leaving its files alone")
    else:
        to_install += V3_EVALS_TEMPLATES
    if not (vault_root / GUIDE_EVALS_TEMPLATE).exists():
        to_install.append(GUIDE_EVALS_TEMPLATE)
    for rel_path in to_install:
        ref = resources.files("histos").joinpath("templates", *rel_path.split("/"))
        target = vault_root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(target, ref.read_text(encoding="utf-8"))
    return warnings


@locked("init --add-config")
def add_config(vault_root: Path) -> list[str]:
    """Brings an existing vault to v3: adds histos.config.yaml and evals/ if missing, nothing else."""
    if not canvas.vault_canvas_path(vault_root).exists():
        raise canvas.HistosError(f"no {canvas.CANVAS_FILENAME} here -- use plain 'histos init' for a new vault")
    templates = [V3_CONFIG_TEMPLATE, *V3_EVALS_TEMPLATES, GUIDE_EVALS_TEMPLATE]
    missing = [t for t in templates if not (vault_root / t).exists()]
    warnings = _install_v3_config(vault_root)
    added = [t for t in missing if (vault_root / t).exists()]
    if added:
        events.emit("config_added", files=added)
    return warnings


DONE_WHEN_KEY = "done_when"


def create_card(vault_root: Path, data: dict, card_id: str, title: str, *, description: Optional[str] = None,
                depends_on: tuple[str, ...] | list[str] = (), done_when: Optional[str] = None,
                label: Optional[str] = None, labels: Optional[dict[str, str]] = None) -> dict:
    """Adds one card to `data` and writes its content/<id>.md -- without saving the canvas, so a
    caller can create several and save once. `label` goes on every one of its arrows,
    or `labels` says it for each dependency. The caller checks the id and that the
    dependencies exist; a cycle raises HistosError before any file is written."""
    width, height = canvas.estimate_card_size(description)
    node = canvas.add_card_node(data, card_id, canvas.BACKLOG, width=width, height=height)
    for dep in depends_on:
        canvas.add_edge(data, dep, card_id, (labels or {}).get(dep, label))

    cycle = canvas.detect_cycle(data)
    if cycle:
        raise canvas.HistosError(f"that dependency would form a cycle: {' -> '.join(cycle)}")

    md_path = canvas.card_file_path(vault_root, node)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    meta = dict(frontmatter.DEFAULT_META)
    body = f"# {title}\n\n"
    if description:
        meta["description"] = description
        body += f"{description}\n\n"
    if done_when:
        meta[DONE_WHEN_KEY] = done_when
        body += f"**Done when:** {done_when}\n\n"
    meta[frontmatter.CONTENT_HASH_KEY] = frontmatter.body_hash(body)
    frontmatter.write(md_path, meta, body)

    branches.recompute(vault_root, data)
    canvas.place_new_card(data, node)
    events.emit("card_created", card=card_id, title=title, depends_on=list(depends_on))
    return node


def remove_dependencies(vault_root: Path, data: dict, card_id: str, removed: list[str]) -> None:
    """Takes dependencies off a card, arrows and implied ones, and saves the board. Refuses, before
    writing anything, one the card doesn't have. The caller decides whether it may."""
    md_path = canvas.card_file_path(vault_root, canvas.find_card(data, card_id))
    meta, body = frontmatter.read(md_path)
    implied = list(meta.get(IMPLIED_DEPENDENCIES_KEY) or [])
    arrows = {e["fromNode"] for e in canvas.incoming_edges(data, card_id)}
    for dep in removed:
        if dep not in arrows and dep not in implied:
            raise canvas.HistosError(f"'{card_id}' doesn't depend on '{dep}'")
    data["edges"] = [e for e in data.get("edges", [])
                     if not (e["toNode"] == card_id and e["fromNode"] in removed)]
    if any(dep in implied for dep in removed):
        kept = [d for d in implied if d not in removed]
        if kept:
            meta[IMPLIED_DEPENDENCIES_KEY] = kept
        else:
            meta.pop(IMPLIED_DEPENDENCIES_KEY, None)
        frontmatter.write(md_path, meta, body)
    branches.recompute(vault_root, data)
    canvas.save(vault_root, data)
    events.emit("dependency_removed", card=card_id, depends_on=list(removed))


@dataclass
class CardSummary:
    id: str
    file: str
    description: Optional[str]
    worker: Optional[str] = None
    tier: Optional[str] = None  # proposed_tier
    approved_model: Optional[str] = None
    proposed_model: Optional[str] = None
    approved_executor: Optional[str] = None
    proposed_executor: Optional[str] = None
    estimate: Optional[estimates.CardEstimate] = None  # None for an approved card
    eval_results: Optional[dict] = None
    content_tampered: bool = False
    token_usage: Optional[tokens.CardTokenUsage] = None
    outcome: Optional[str] = None  # what a measurement, or a card with branches, answered
    decides_branch: bool = False   # closing it takes an outcome
    approved_by: Optional[str] = None  # an approved card's: "human" or "agent:<reviewer>"


@dataclass
class StatusGroup:
    color: str  # raw canvas color code, e.g. canvas.BACKLOG
    label: str  # human-readable status name, e.g. "Backlog" -- STATE_NAMES[color]
    cards: list[CardSummary]


@dataclass
class StatusResult:
    groups: list[StatusGroup] = field(default_factory=list)  # in the fixed display order
    critical_path: Optional[object] = None  # critical.CriticalPath, or None when the vault has none
    paused: bool = False
    tokens: Optional[tokens.ProjectTokenSummary] = None


ESTIMATE_KEY = "estimate"
ESTIMATED_KEY = "estimated_duration_hours"
ACTUAL_KEY = "actual_duration_hours"


def _now() -> datetime:
    return datetime.now(timezone.utc)


@history.snapshot()  # one read of the logs, for the agents' cards and the human's
def refresh_estimates(vault_root: Path, data: dict, *, aliases: dict[str, str] | None = None) -> dict[str, estimates.CardEstimate]:
    """Estimates every open card from the history of all the registered vaults (read once) and
    keeps each card's frontmatter up to date: `estimate` (the detail) and `estimated_duration_hours`
    (agent median + review median, null if either is missing). A file is only written when the
    rounded numbers changed. The caller holds the vault lock.

    The review half is built from the human's ACTIVE review hours (calendar time minus their
    `histos pause` periods), but it is named `review_hours` in the frontmatter, as dec-estimador says."""
    if aliases is None:
        try:
            cfg = config.load(vault_root)
            aliases = cfg.model_aliases if cfg else None
        except Exception:
            aliases = None
    try:
        found, card_ids = history.read_all()
    except (OSError, ValueError, KeyError):
        found, card_ids = [], {}  # no history is never an error: every card just has no data
    rows = estimates.typed(estimates.typical(found)[0], card_ids)

    result = {}
    for card, md_path, meta, body, card_estimate in estimate_open_cards(vault_root, data, rows, aliases=aliases):
        result[card["id"]] = card_estimate
        if md_path.exists():
            _store_estimate(md_path, meta, body, card_estimate)
    return result


def estimate_open_cards(vault_root: Path, data: dict, rows: list[estimates.Row], *, aliases: dict[str, str] | None = None,
                        home: Path | None = None) -> list[tuple]:
    """Read-only: for each open (not Approved) card, `(card, md_path, meta, body, estimate)` --
    the same figures `status` shows. Nothing is written; refresh_estimates stores them, and the
    coverage report only counts them."""
    if aliases is None:
        try:
            cfg = config.load(vault_root)
            aliases = cfg.model_aliases if cfg else None
        except Exception:
            aliases = None
    types = estimates.card_types([c["id"] for c in canvas.cards(data)])
    declared: dict[str, set[str]] = {}
    for edge in canvas.dependency_edges(data):
        declared.setdefault(edge["toNode"], set()).add(edge["fromNode"])

    result = []
    human = None  # worked out for the first card of the human's, if there is one
    for card in canvas.cards(data):
        if card["color"] in canvas.CLOSED:
            continue
        md_path = canvas.card_file_path(vault_root, card)
        meta, body = frontmatter.read(md_path) if md_path.exists() else ({}, "")
        if meta.get(ASSIGNED_KEY) == APPROVED_BY_HUMAN:
            human = human or estimates.Human(history.human_median(home))
            result.append((card, md_path, meta, body, estimates.CardEstimate(agent=human, review=human)))
            continue
        dependencies = declared.get(card["id"], set()) | set(meta.get(IMPLIED_DEPENDENCIES_KEY) or [])
        card_estimate = estimates.for_card(
            rows,
            meta.get("proposed_tier"),
            types.get(card["id"]),
            len(dependencies),
            model=meta.get(APPROVED_MODEL_KEY),
            executor=meta.get(APPROVED_EXECUTOR_KEY),
            aliases=aliases,
        )
        result.append((card, md_path, meta, body, card_estimate))
    return result


@dataclass
class Coverage:
    samples: list[history.Sample]
    skipped: list[str]
    vault_names: dict[str, str]          # vault id -> folder name, to show where a sample came from
    agent: list[tuple]                   # [(group, cards)] -- estimates.agent_coverage
    review: list[tuple]
    open_cards: int = 0
    open_with_agent: int = 0
    open_with_review: int = 0
    outliers: list[history.Sample] = field(default_factory=list)
    excluded: list[estimates.Excluded] = field(default_factory=list)  # in `samples`, but in no estimate
    models: list[tuple[str, int]] = field(default_factory=list)
    executors: list[tuple[str, int]] = field(default_factory=list)
    human: list[history.HumanTask] = field(default_factory=list)  # closed with `done`; no estimate uses them


@history.snapshot()  # one read of the logs, for the agents' cards and the human's
def coverage(home: Optional[Path] = None, *, aliases: dict[str, str] | None = None,
             include_outliers: bool = False) -> Coverage:
    """Read-only: how many closed cards each estimate group has, and how many open cards of ALL the
    registered vaults would get an estimate right now. Takes no lock and writes nothing. Vaults
    whose canvas can't be read are left out of the open-card count."""
    if aliases is None:
        try:
            cfg = config.load(Path.cwd())
            if cfg and cfg.model_aliases:
                aliases = cfg.model_aliases
        except Exception:
            aliases = None
    skipped: list[str] = []
    found, card_ids = history.read_all(home, skipped)
    kept, excluded = (found, []) if include_outliers else estimates.typical(found)
    rows = estimates.typed(kept, card_ids)
    report = Coverage(samples=found, skipped=skipped, vault_names=history.vault_names(home),
                      agent=estimates.agent_coverage(rows), review=estimates.review_coverage(rows),
                      outliers=estimates.outliers(found), excluded=excluded,
                      models=estimates.agent_model_coverage(rows, aliases=aliases),
                      executors=estimates.agent_executor_coverage(rows), human=history.read_human(home))
    seen: set[Path] = set()
    for vault_root in history.registered_vaults(home):
        if vault_root.resolve() in seen:
            continue
        seen.add(vault_root.resolve())
        try:
            data = canvas.load(vault_root)
            cards = estimate_open_cards(vault_root, data, rows, home=home)
        except (canvas.HistosError, OSError, ValueError, KeyError):
            continue
        for *_, card_estimate in cards:
            if isinstance(card_estimate.agent, estimates.Human):
                continue  # not an agent's to estimate
            report.open_cards += 1
            report.open_with_agent += isinstance(card_estimate.agent, estimates.Estimate)
            report.open_with_review += isinstance(card_estimate.review, estimates.Estimate)
    return report


def _estimate_part(e) -> Optional[dict]:
    if not isinstance(e, estimates.Estimate):
        return None
    return {"median": round(e.median, 2), "p80": round(e.p80, 2), "basis": e.basis}


def _numbers(part) -> tuple:
    if not isinstance(part, dict):
        return (None, None)
    return (part.get("median"), part.get("p80"))


def _store_estimate(md_path: Path, meta: dict, body: str, e: estimates.CardEstimate) -> None:
    agent, review = _estimate_part(e.agent), _estimate_part(e.review)
    total = round(e.agent.median + e.review.median, 2) if agent and review else None
    old = meta.get(ESTIMATE_KEY) if isinstance(meta.get(ESTIMATE_KEY), dict) else {}
    unchanged = (_numbers(old.get("agent_hours")) == _numbers(agent)
                 and _numbers(old.get("review_hours")) == _numbers(review)
                 and meta.get(ESTIMATED_KEY) == total)
    if unchanged:
        return
    meta[ESTIMATE_KEY] = {"agent_hours": agent, "review_hours": review, "at": _now().date().isoformat()}
    meta[ESTIMATED_KEY] = total
    frontmatter.write(md_path, meta, body)


def _json_safe(value):
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _is_content_tampered(vault_root: Path, card_id: str, meta: dict, body: str) -> bool:
    expected = meta.get(frontmatter.CONTENT_HASH_KEY)
    if expected is not None:
        return frontmatter.body_hash(body) != expected
    approved = _approved_path(vault_root, card_id)
    if approved.exists():
        return frontmatter.body_hash(body) != frontmatter.body_hash(approved.read_text(encoding="utf-8"))
    return False


def get_status(vault_root: Path) -> StatusResult:
    """Repaints the board and stores the new estimates -- unless it's a read-only copy, where it
    shows the ones the vault came with and touches nothing."""
    return _status(vault_root, copy=True) if mirror.is_mirror(vault_root) else _live_status(vault_root)


@locked("status")  # recomputing Blocked can save the canvas
def _live_status(vault_root: Path) -> StatusResult:
    return _status(vault_root, copy=False)


def _stored_estimates(vault_root: Path, data: dict) -> dict[str, estimates.CardEstimate]:
    def half(raw) -> estimates.Estimate | estimates.Missing:
        try:
            return estimates.Estimate(float(raw["median"]), float(raw["p80"]), 0, str(raw.get("basis") or ""))
        except (KeyError, TypeError, ValueError, AttributeError):
            return estimates.Missing(needed=estimates.MIN_SAMPLES)

    found = {}
    for card in canvas.cards(data):
        md_path = canvas.card_file_path(vault_root, card)
        stored = frontmatter.read(md_path)[0].get("estimate") if md_path.exists() else None
        if card["color"] not in canvas.CLOSED and isinstance(stored, dict):
            found[card["id"]] = estimates.CardEstimate(half(stored.get("agent_hours")), half(stored.get("review_hours")))
    return found


def _status(vault_root: Path, *, copy: bool) -> StatusResult:
    data = _load_valid(vault_root)
    if branches.recompute(vault_root, data) and not copy:
        canvas.save(vault_root, data)
    with history.snapshot():  # the estimates and the critical path read the same history: once
        open_estimates = _stored_estimates(vault_root, data) if copy else refresh_estimates(vault_root, data)
        try:
            token_summary = tokens.summarize_vault(vault_root, card_ids=[c["id"] for c in canvas.cards(data)])
        except Exception:
            token_summary = None

        by_color: dict[str, list[dict]] = {c: [] for c in STATE_NAMES}
        for card in canvas.cards(data):
            by_color.setdefault(card["color"], []).append(card)

        groups = []
        for color in _STATUS_ORDER:
            summaries = []
            for card in by_color.get(color, []):
                meta = {}
                tampered = False
                md_path = canvas.card_file_path(vault_root, card)
                if md_path.exists():
                    meta, body = frontmatter.read(md_path)
                    tampered = _is_content_tampered(vault_root, card["id"], meta, body)
                worker = meta.get(WORKER_KEY) if color == canvas.IN_PROGRESS else None
                raw_evals = meta.get(EVAL_RESULTS_KEY)
                eval_results = _json_safe(raw_evals) if isinstance(raw_evals, dict) else None
                summaries.append(CardSummary(
                    id=card["id"], file=card["file"], description=meta.get("description"), worker=worker,
                    tier=meta.get("proposed_tier"), approved_model=meta.get("approved_model"),
                    proposed_model=meta.get("proposed_model"),
                    approved_executor=meta.get("approved_executor"),
                    proposed_executor=meta.get("proposed_executor"),
                    estimate=open_estimates.get(card["id"]),
                    eval_results=eval_results, content_tampered=tampered,
                    token_usage=token_summary.cards.get(card["id"]) if token_summary is not None else None,
                    outcome=meta.get(branches.OUTCOME_KEY) if meta.get(branches.OUTCOME_KEY) in canvas.OUTCOMES else None,
                    decides_branch=branches.decides_a_branch(data, card["id"]),
                    approved_by=approved_by_of(meta) if color == canvas.APPROVED else None,
                ))
            groups.append(StatusGroup(color=color, label=STATE_NAMES[color], cards=summaries))
        from . import critical  # critical reaches back into this module

        try:
            if copy:
                path = critical.current_path(vault_root, data)
            else:
                path = critical.refresh(vault_root)  # status repaints too, and shows the chain
                undo.refresh_canvas_digest(vault_root)
        except Exception:
            path = None  # the critical path never keeps the human from seeing the board
    return StatusResult(groups=groups, critical_path=path, paused=pauses.current() is not None, tokens=token_summary)


@dataclass
class DiffResult:
    card_id: str
    current_body: str
    proposed_body: str


def get_diff(vault_root: Path, card_id: str) -> DiffResult:
    data = _load_valid(vault_root)
    card = canvas.find_card(data, card_id)
    if card is None:
        raise canvas.HistosError(f"card '{card_id}' doesn't exist")

    proposal_path = _proposal_path(vault_root, card_id)
    if not proposal_path.exists():
        raise canvas.HistosError(f"no pending proposal for '{card_id}'")

    md_path = canvas.card_file_path(vault_root, card)
    _, current_body = frontmatter.read(md_path) if md_path.exists() else ({}, "")
    proposed_body = proposal_path.read_text(encoding="utf-8")
    return DiffResult(card_id=card_id, current_body=current_body, proposed_body=proposed_body)


def _actual_hours(vault_root: Path, card_id: str) -> Optional[float]:
    """What the card really took: its agent time + its ACTIVE review time (calendar minus the
    human's pauses). The `approved` event is only written to the log when the lock is released,
    so the card still shows as waiting for review there: that stretch is closed at this very
    moment, which is when the approval happens. None if the log can't tell the whole story."""
    try:
        progress = history.open_progress(vault_root, _now()).get(card_id)
    except (OSError, ValueError, KeyError):
        return None
    if progress is None or progress.incomplete or progress.state != STATE_NAMES[canvas.PENDING_REVIEW]:
        return None
    return round(progress.agent_hours + progress.review_active_hours, 2)


@dataclass
class ApproveResult:
    card_id: str
    explored: bool = False  # Explored, not Approved


def approved_by_of(meta: dict) -> str:
    """Who approved a card: its approved_by, or "human" for cards from before v4.0."""
    value = meta.get(APPROVED_BY_KEY)
    return value if isinstance(value, str) and value else APPROVED_BY_HUMAN


def record_proposer(vault_root: Path, card: dict) -> None:
    """Called by propose: the card's worker becomes its proposed_by, with its yolo role when a
    yolo session is running and the worker is one of its builders. A note saying yolo set the card
    aside goes: someone has worked it since."""
    md_path = canvas.card_file_path(vault_root, card)
    if not md_path.exists():
        return
    meta, body = frontmatter.read(md_path)
    cleared = frontmatter.clear_parked_note(meta)
    worker = meta.get(WORKER_KEY)
    if not worker:
        if cleared:
            frontmatter.write(md_path, meta, body)
        return
    meta[PROPOSED_BY_KEY] = worker
    session = yolo.active_session(vault_root)
    role = session.role_of(worker) if session is not None else None
    if role is not None:
        meta[YOLO_ROLE_KEY] = role
    else:
        meta.pop(YOLO_ROLE_KEY, None)
    frontmatter.write(md_path, meta, body)


@locked("approve")
def approve(vault_root: Path, card_id: str, outcome: Optional[str] = None) -> ApproveResult:
    return _approve_core(vault_root, card_id, APPROVED_BY_HUMAN, outcome)


def _was_added_by_yolo(vault_root: Path, card_id: str) -> bool:
    return any(e.get("event") == "yolo_replanned" and e.get("card") == card_id for e in events.read(vault_root))


def _approve_core(vault_root: Path, card_id: str, approved_by: str, outcome: Optional[str] = None, **reviewer) -> ApproveResult:
    """approve's work, inside a lock its caller holds: the human's approve, or yolo_review. A card
    that some branch hangs from needs its outcome; one that was only exploring ends up Explored."""
    data = _load_valid(vault_root)
    card = canvas.find_card(data, card_id)
    if card is None:
        raise canvas.HistosError(f"card '{card_id}' doesn't exist")
    if card["color"] != canvas.PENDING_REVIEW:
        raise canvas.HistosError(
            f"'{card_id}' doesn't have a pending proposal (current state: {STATE_NAMES[card['color']]})"
        )

    proposal_path = _proposal_path(vault_root, card_id)
    if not proposal_path.exists():
        raise canvas.HistosError(f"can't find the proposal file for '{card_id}'")
    if outcome is not None and outcome not in canvas.OUTCOMES:
        raise canvas.HistosError(f"the outcome is one of {', '.join(canvas.OUTCOMES)}")
    if outcome is None and branches.decides_a_branch(data, card_id):
        opens = "; ".join(f"{o} opens {', '.join(ids)}" for o, ids in branches.branches_of(data, card_id).items() if ids)
        raise canvas.HistosError(f"the plan branches at '{card_id}' ({opens}): say what came out, --outcome "
                                 + "|".join(canvas.OUTCOMES))

    md_path = canvas.card_file_path(vault_root, card)
    if md_path.exists():
        meta, _ = frontmatter.read(md_path)
    else:
        meta = dict(frontmatter.DEFAULT_META)
    body = proposal_path.read_text(encoding="utf-8")
    meta[frontmatter.CONTENT_HASH_KEY] = frontmatter.body_hash(body)
    meta[APPROVED_BY_KEY] = approved_by
    if outcome:
        meta[branches.OUTCOME_KEY] = outcome
    exploring = bool(meta.get("exploratory")) or _was_added_by_yolo(vault_root, card_id)
    frontmatter.clear_parked_note(meta)
    actual = _actual_hours(vault_root, card_id)
    if actual is not None:
        meta[ACTUAL_KEY] = actual
    frontmatter.write(md_path, meta, body)

    approved_path = _approved_path(vault_root, card_id)
    approved_path.parent.mkdir(parents=True, exist_ok=True)
    proposal_path.replace(approved_path)

    card["color"] = canvas.EXPLORED if exploring else canvas.APPROVED
    branches.recompute(vault_root, data)
    canvas.save(vault_root, data)
    said = {**({"outcome": outcome} if outcome else {}), **({"explored": True} if exploring else {})}
    events.emit("approved", card=card_id, approved_by=approved_by, **said, **reviewer, **events.size_of(body))
    return ApproveResult(card_id=card_id, explored=exploring)


@locked("accept-edit")
def accept_edit(vault_root: Path, card_ids: list[str]) -> list[str]:
    """(Human) bless hand edits to content/<id>.md: the current body becomes the legitimate
    one, so the content_untouched eval stops flagging it."""
    data = _load_valid(vault_root)
    missing = [i for i in card_ids if canvas.find_card(data, i) is None]
    if missing:
        raise canvas.HistosError(f"card(s) not found: {', '.join(missing)}")
    undo.stage(vault_root, [canvas.card_file_path(vault_root, canvas.find_card(data, cid)) for cid in card_ids])
    for card_id in card_ids:
        md_path = canvas.card_file_path(vault_root, canvas.find_card(data, card_id))
        meta, body = frontmatter.read(md_path)
        meta[frontmatter.CONTENT_HASH_KEY] = frontmatter.body_hash(body)
        frontmatter.write(md_path, meta, body)
        events.emit("edit_accepted", card=card_id)
    return card_ids


@dataclass
class ModelApproveResult:
    card_id: str
    model: str


def _resolve_model_approval(vault_root: Path, data: dict, card_id: str,
                            model_name: Optional[str]) -> tuple[Path, dict, str, str]:
    card = canvas.find_card(data, card_id)
    if card is None:
        raise canvas.HistosError(f"card '{card_id}' doesn't exist")
    md_path = canvas.card_file_path(vault_root, card)
    meta, body = frontmatter.read(md_path)
    if card["color"] == canvas.APPROVED and meta.get("approved_model"):
        raise canvas.HistosError(f"'{card_id}' is already Approved -- its model stays as a record")
    chosen = model_name.strip() if isinstance(model_name, str) and model_name.strip() else meta.get("proposed_model")
    if not isinstance(chosen, str) or not chosen.strip():
        raise canvas.HistosError(f"'{card_id}' has no proposed model to approve -- specify a model name")
    return md_path, meta, body, chosen.strip()


@locked("model")
def approve_model(vault_root: Path, card_id: str, model_name: Optional[str] = None) -> ModelApproveResult:
    """(Human) records the approved_model for a card, defaulting to its proposed_model."""
    data = _load_valid(vault_root)
    md_path, meta, body, chosen = _resolve_model_approval(vault_root, data, card_id, model_name)
    undo.stage(vault_root, [md_path])
    meta["approved_model"] = chosen
    frontmatter.write(md_path, meta, body)
    events.emit("model_approved", card=card_id, model=chosen)
    return ModelApproveResult(card_id=card_id, model=chosen)


@locked("model")
def approve_models_batch(vault_root: Path, items: list[dict | str]) -> list[ModelApproveResult]:
    """(Human) records approved_model for multiple cards atomically under one vault lock."""
    if not items:
        raise canvas.HistosError("no cards selected for model approval")
    data = _load_valid(vault_root)
    resolved: list[tuple[Path, dict, str, str, str]] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, str):
            card_id, model_name = item, None
        elif isinstance(item, dict):
            card_id = item.get("card_id") or item.get("id")
            model_name = item.get("model") if "model" in item else item.get("model_name")
        else:
            raise canvas.HistosError("each item must be a card id or {'card_id': ..., 'model': ...}")
        if not isinstance(card_id, str) or not card_id.strip():
            raise canvas.HistosError("each item must include a card_id")
        card_id = card_id.strip()
        if card_id in seen:
            raise canvas.HistosError(f"duplicate card '{card_id}' in batch")
        seen.add(card_id)
        md_path, meta, body, chosen = _resolve_model_approval(vault_root, data, card_id, model_name)
        resolved.append((md_path, meta, body, card_id, chosen))
    undo.stage(vault_root, [md_path for md_path, *_ in resolved])
    results: list[ModelApproveResult] = []
    for md_path, meta, body, card_id, chosen in resolved:
        meta["approved_model"] = chosen
        frontmatter.write(md_path, meta, body)
        events.emit("model_approved", card=card_id, model=chosen)
        results.append(ModelApproveResult(card_id=card_id, model=chosen))
    return results


@locked("retry")
def retry(vault_root: Path, card_id: str) -> None:
    """(Human) give a card whose proposals kept failing the evals a fresh set of attempts."""
    data = _load_valid(vault_root)
    card = canvas.find_card(data, card_id)
    if card is None:
        raise canvas.HistosError(f"card '{card_id}' doesn't exist")
    md_path = canvas.card_file_path(vault_root, card)
    meta, body = frontmatter.read(md_path)
    last = meta.get(EVAL_RESULTS_KEY) or {}
    if card["color"] != canvas.IN_PROGRESS or last.get("passed") is not False:
        raise canvas.HistosError(f"'{card_id}' has no failed evals to retry")
    del meta[EVAL_RESULTS_KEY]
    frontmatter.write(md_path, meta, body)
    events.emit("retry", card=card_id)


@dataclass
class RejectResult:
    card_id: str


@locked("reject")
def reject(vault_root: Path, card_id: str, feedback: Optional[str] = None) -> RejectResult:
    return _reject_core(vault_root, card_id, feedback, APPROVED_BY_HUMAN)


def _reject_core(vault_root: Path, card_id: str, feedback: Optional[str], rejected_by: str, **reviewer) -> RejectResult:
    """reject's work, inside a lock its caller holds: the human's reject, or yolo_review."""
    data = _load_valid(vault_root)
    card = canvas.find_card(data, card_id)
    if card is None:
        raise canvas.HistosError(f"card '{card_id}' doesn't exist")
    if card["color"] != canvas.PENDING_REVIEW:
        raise canvas.HistosError(
            f"'{card_id}' doesn't have a pending proposal (current state: {STATE_NAMES[card['color']]})"
        )

    proposal_path = _proposal_path(vault_root, card_id)
    if proposal_path.exists():
        proposal_path.unlink()

    events.emit("rejected", card=card_id, feedback=feedback, rejected_by=rejected_by, **reviewer)  # before the worker is cleared below
    card["color"] = canvas.BACKLOG
    md_path = canvas.card_file_path(vault_root, card)
    if md_path.exists():
        meta, body = frontmatter.read(md_path)
        if feedback or any(k in meta for k in (WORKER_KEY, PROPOSED_BY_KEY, YOLO_ROLE_KEY)):
            if feedback:
                meta["status_note"] = feedback
            meta.pop(WORKER_KEY, None)  # back in the backlog: anyone can take it next
            meta.pop(PROPOSED_BY_KEY, None)  # no pending proposal any more
            meta.pop(YOLO_ROLE_KEY, None)
            frontmatter.write(md_path, meta, body)

    branches.recompute(vault_root, data)
    canvas.save(vault_root, data)
    return RejectResult(card_id=card_id)


# Events in which an identity worked on a card: whoever appears in them can't review it.
_WORK_EVENTS = ("assigned", "implementation_started", "implementation_done", "proposed", "proposal_refused",
                "classified", "model_proposed", "model_approved", "described")


def hands_on(vault_root: Path, card_id: str, meta: dict, session: "yolo.YoloSession | None") -> set[str]:
    """Every identity that built or handled the card since it last entered the Backlog: its
    worker and proposed_by, the workers of its work events (and whoever a --takeover replaced),
    and the builders the yolo session recorded for it. None of them may review the card."""
    ids: set[str] = set()
    for key in (WORKER_KEY, PROPOSED_BY_KEY):
        if isinstance(meta.get(key), str) and meta[key]:
            ids.add(meta[key])
    for record in reversed(events.read(vault_root)):
        if record.get("card") == card_id and record.get("event") in _WORK_EVENTS:
            if record.get("worker"):
                ids.add(record["worker"])
            previous = (record.get("data") or {}).get("previous_worker")
            if previous:
                ids.add(previous)
        if any(t.get("card") == card_id and t.get("to") == STATE_NAMES[canvas.BACKLOG]
               for t in record.get("transitions") or []):
            break  # the cycle before this one was someone else's
    if session is not None:
        ids |= session.builders_of(card_id)
    return ids


YOLO_APPROVE = "approve"
YOLO_REJECT = "reject"


@locked("yolo-review", actor="agent")
def yolo_review(vault_root: Path, card_id: str, reviewer_id: str, decision: str,
                feedback: Optional[str] = None) -> "ApproveResult | RejectResult":
    """(Agent, yolo only) a reviewer approves or rejects a card it didn't build. Every check
    runs before anything is written, and there is no way around them (dec-yolo-trust)."""
    session = yolo.active_session(vault_root)
    if session is None:
        raise canvas.HistosError(
            "no yolo session is running -- only the human starts one; outside yolo, approve and reject are the human's"
        )
    reviewer_id = (reviewer_id or "").strip()
    if not reviewer_id:
        raise canvas.HistosError("say who reviews: --reviewer <id>")
    role = session.role_of(reviewer_id)
    if role != "reviewer":
        what = f"is the session's {role}" if role else "isn't one of the session's identities"
        raise canvas.HistosError(f"'{reviewer_id}' {what} -- only a reviewer the human declared can decide")
    if decision not in (YOLO_APPROVE, YOLO_REJECT):
        raise canvas.HistosError(f"unknown decision {decision!r}: approve or reject")

    data = _load_valid(vault_root)
    card = canvas.find_card(data, card_id)
    if card is None:
        raise canvas.HistosError(f"card '{card_id}' doesn't exist")
    from . import human_only
    if human_only.decides(data, card_id, human_only.patterns(vault_root, session.state)):
        why = "is human_only" if human_only.matches(card_id, human_only.patterns(vault_root, session.state)) \
            else "decides a branch of the plan"
        raise canvas.HistosError(f"'{card_id}' {why}: no agent approves or rejects it -- it waits for the human")
    if card["color"] != canvas.PENDING_REVIEW:
        raise canvas.HistosError(
            f"'{card_id}' doesn't have a pending proposal (current state: {STATE_NAMES[card['color']]})"
        )
    md_path = canvas.card_file_path(vault_root, card)
    meta = frontmatter.read(md_path)[0] if md_path.exists() else {}
    builders = hands_on(vault_root, card_id, meta, session)
    if reviewer_id in builders:
        raise canvas.HistosError(
            f"'{reviewer_id}' worked on '{card_id}' (hands on it: {', '.join(sorted(builders))}) "
            "-- a reviewer never decides on a card it built"
        )
    last = meta.get(EVAL_RESULTS_KEY)
    if not isinstance(last, dict) or last.get("passed") is not True:
        raise canvas.HistosError(f"'{card_id}' has no passing evals on record -- an agent only decides on proposals that passed them")
    from . import checks  # checks reaches back into this module

    untouched = checks.content_untouched(checks.CheckInput("", {}, vault_root, data, {}))
    if not untouched.passed:
        raise canvas.HistosError(f"content/ was changed behind histos ({untouched.detail}) -- the human has to look first")
    if decision == YOLO_REJECT and not (feedback or "").strip():
        raise canvas.HistosError("a yolo rejection needs --feedback: the builder works from it")

    if yolo.note_claude_session(session.state, reviewer_id):
        yolo.save(vault_root, session.state)
    by = AGENT_PREFIX + reviewer_id
    model = yolo.reviewer_model(session.state, reviewer_id)
    if decision == YOLO_APPROVE:
        return _approve_core(vault_root, card_id, by, **model)
    return _reject_core(vault_root, card_id, feedback.strip(), by, **model)


IMPLIED_DEPENDENCIES_KEY = "implied_dependencies"


@dataclass
class ArrangeResult:
    cards: int
    columns: int
    unconnected: int
    set_aside_done: int
    pruned: int
    backup_path: Path


@locked("arrange")
def arrange(vault_root: Path, *, set_aside_done: bool, prune_redundant: bool) -> ArrangeResult:
    data = _load_valid(vault_root)
    canvas_path = canvas.vault_canvas_path(vault_root)
    backup_path = canvas_path.with_name(canvas_path.name + ".bak")
    undo.stage(vault_root, [canvas_path, backup_path])
    copy_file_atomic(canvas_path, backup_path)

    summary = canvas.arrange(data, set_aside_done=set_aside_done, prune_redundant=prune_redundant)
    _remember_pruned_dependencies(vault_root, data, summary.pruned)
    canvas.save(vault_root, data)
    events.emit("arranged", pruned=len(summary.pruned))
    return ArrangeResult(
        cards=len(canvas.cards(data)),
        columns=summary.columns,
        unconnected=summary.unconnected,
        set_aside_done=summary.set_aside_done,
        pruned=len(summary.pruned),
        backup_path=backup_path,
    )


def _remember_pruned_dependencies(vault_root: Path, data: dict, pruned: list[tuple[str, str]]) -> None:
    """A pruned arrow is still a dependency the card declared -- kept in its frontmatter for 'histos context'."""
    by_dependent: dict[str, list[str]] = {}
    for dependency, dependent in pruned:
        by_dependent.setdefault(dependent, []).append(dependency)
    for dependent, dependencies in by_dependent.items():
        md_path = canvas.card_file_path(vault_root, canvas.find_card(data, dependent))
        if not md_path.exists():
            continue
        undo.stage(vault_root, [md_path])
        meta, body = frontmatter.read(md_path)
        implied = list(meta.get(IMPLIED_DEPENDENCIES_KEY) or [])
        implied += [d for d in dependencies if d not in implied]
        meta[IMPLIED_DEPENDENCIES_KEY] = implied
        frontmatter.write(md_path, meta, body)
