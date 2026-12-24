"""The yolo session state (.histos/yolo.json).

A yolo session is started only by the human (`histos yolo start`); while it runs, agent
reviewers may approve or reject cards, never the identity that built them. A state file that
exists but can't be read is an error, never "no session" -- a broken file must not silently look
like one. Only histos commands write it, always inside the vault lock (`save` assumes the caller
holds it). A stopped session keeps yolo.json so it can be resumed; a finished one is archived as
yolo-<session_id>.json and yolo.json goes away.

It imports nothing from operations.py, so operations.py can import it.
"""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime
from dataclasses import dataclass, field
from pathlib import Path

from jsonschema import Draft202012Validator

from . import events, validation
from .errors import HistosError
from .fsutil import write_text_atomic

STATE_FILENAME = "yolo.json"
FORMAT_VERSION = 1
ROLES = ("orchestrator", "builder", "reviewer")
STATUS_RUNNING = "running"
STATUS_STOPPED = "stopped"
STATUS_FINISHED = "finished"
SCHEMA_FILENAME = "histos-yolo.schema.json"
BACKLOG_EMPTY = "backlog_empty"            # every card is approved
WAITING_FOR_HUMAN = "waiting_for_human"    # cards are left, but only the human can unblock them
DEADLINE = "deadline"                      # past --until, and nothing under way
FINISHING = (BACKLOG_EMPTY, WAITING_FOR_HUMAN)  # the agents have nothing left to do: the session closes


@dataclass(frozen=True)
class YoloSession:
    session_id: str
    status: str
    roles: dict[str, tuple[str, ...]]
    cards: dict[str, dict] = field(default_factory=dict)
    state: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def running(self) -> bool:
        return self.status == STATUS_RUNNING

    def role_of(self, identity: str | None) -> str | None:
        if not identity:
            return None
        for role in ROLES:
            if identity in self.roles.get(role, ()):
                return role
        return None

    def builders_of(self, card_id: str) -> set[str]:
        entry = self.cards.get(card_id) or {}
        return set(entry.get("builders") or [])


def state_path(vault_root: Path) -> Path:
    return vault_root / events.LOG_DIR / STATE_FILENAME


def validate_state(state: object) -> list[str]:
    """Schema errors plus what the schema can't say: an identity holds a single role."""
    validator = Draft202012Validator(validation._load_named_schema(SCHEMA_FILENAME))
    errors = []
    for e in validator.iter_errors(state):
        where = "/".join(str(p) for p in e.path) or "(root)"
        errors.append(f"{where}: {e.message}")
    if errors or not isinstance(state, dict):
        return errors
    seen: dict[str, str] = {}
    for role in ROLES:
        for identity in state["roles"].get(role, []):
            if identity in seen:
                errors.append(f"roles: '{identity}' is both {seen[identity]} and {role} -- one identity, one role")
            else:
                seen[identity] = role
    return errors


def load(vault_root: Path) -> YoloSession | None:
    """The session on disk, running or not; None when there is no state file."""
    path = state_path(vault_root)
    if not path.exists():
        return None
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise HistosError(f"can't read the yolo state {path}: {e}") from e
    if isinstance(state, dict) and state.get("version") != FORMAT_VERSION:
        raise HistosError(
            f"the yolo state {path} has format version {state.get('version')!r}; "
            f"this histos reads version {FORMAT_VERSION}"
        )
    errors = validate_state(state)
    if not errors and not state.get("run"):
        for role in ("builder", "reviewer"):
            if not state["roles"].get(role):
                errors.append(f"roles/{role}: a session without --run needs at least one {role}")
    if errors:
        raise HistosError(f"the yolo state {path} is not valid:\n" + "\n".join(f"  - {e}" for e in errors))
    return YoloSession(
        session_id=state["session_id"],
        status=state["status"],
        roles={role: tuple(state["roles"].get(role, [])) for role in ROLES},
        cards=dict(state.get("cards") or {}),
        state=state,
    )


def active_session(vault_root: Path) -> YoloSession | None:
    """The running session, or None (no state file, or a stopped/finished one)."""
    session = load(vault_root)
    return session if session is not None and session.running else None


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_session_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)


def save(vault_root: Path, state: dict) -> None:
    """Validates and writes the state atomically. The caller holds the vault lock."""
    state["updated_at"] = now()
    errors = validate_state(state)
    if errors:
        raise HistosError("refusing to write an invalid yolo state:\n" + "\n".join(f"  - {e}" for e in errors))
    path = state_path(vault_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(state, indent=2, ensure_ascii=False) + "\n")


def archive(vault_root: Path, state: dict) -> Path:
    """A finished session: kept as yolo-<session_id>.json, and no session is active any more."""
    target = state_path(vault_root).with_name(f"yolo-{state['session_id']}.json")
    state["updated_at"] = now()
    write_text_atomic(target, json.dumps(state, indent=2, ensure_ascii=False) + "\n")
    state_path(vault_root).unlink(missing_ok=True)
    return target


def card_entry(state: dict, card_id: str) -> dict:
    """The session's record of a card, created on first touch."""
    return state.setdefault("cards", {}).setdefault(
        card_id, {"builders": [], "attempts": 0, "rejections": 0, "branch": None, "commit": None})


def record_builder(vault_root: Path, session: YoloSession | None, card_id: str, worker: str | None) -> None:
    """Called by assign (the caller holds the vault lock): a card taken by one of the session's
    builders, or by its orchestrator, is the session's from now on. Without --run nothing else
    says so: `yolo next` would take a card under way for none at all and end the session. With
    --run the loop has already recorded the identity, so there's nothing to do."""
    if session is None or session.role_of(worker) not in ("builder", "orchestrator"):
        return
    changed = note_claude_session(session.state, worker)
    builders = card_entry(session.state, card_id)["builders"]
    if worker not in builders:
        builders.append(worker)
        changed = True
    if changed:
        save(vault_root, session.state)


CLAUDE_SESSION_ENV = "CLAUDE_CODE_SESSION_ID"  # Claude Code sets it for the commands it runs


def note_claude_session(state: dict, identity: str | None) -> bool:
    """Without --run: remembers the Claude Code session one of the yolo identities is working from,
    so that the budget counts it even if it wasn't opened in the vault or the repository. True if
    the state changed (the caller saves it)."""
    sid = os.environ.get(CLAUDE_SESSION_ENV, "").strip()
    if state.get("run") or not sid or not any(identity in ids for ids in state["roles"].values()):
        return False
    known = state.setdefault("claude_sessions", [])
    if sid in known:
        return False
    known.append(sid)
    return True


def parked_ids(state: dict) -> set[str]:
    return {p["card"] for p in state.get("parked") or []}


def reviewer_model(state: dict, identity: str) -> dict:
    """For the approved/rejected event: the reviewer's model and how it's known, or nothing. It
    comes from the state, never from what the reviewer says."""
    known = (state.get("identity_models") or {}).get(identity)
    if known is None and not state.get("run") and state.get("reviewer_model"):
        known = {"model": state["reviewer_model"], "source": "declared"}
    return {"reviewer_model": known["model"], "reviewer_model_source": known["source"]} if known else {}


def next_identity(state: dict, worker: str, role: str) -> str:
    """<worker>:build:<n> or <worker>:review:<n>, added to the role: one identity per execution."""
    kind = {"builder": "build", "reviewer": "review"}[role]
    counters = state.setdefault("counters", {})
    key = f"{worker}:{kind}"
    counters[key] = counters.get(key, 0) + 1
    identity = f"{key}:{counters[key]}"
    state["roles"].setdefault(role, []).append(identity)
    return identity
