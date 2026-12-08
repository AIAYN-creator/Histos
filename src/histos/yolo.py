"""Reading the yolo session state (.histos/yolo.json).

A yolo session is started only by the human (`histos yolo start`); while it runs, agent
reviewers may approve or reject cards, never the identity that built them. This module only
reads the state: writing it is the yolo runner's job. A state file that exists but can't be
read is an error, never "no session" -- a broken file must not silently look like one.

It imports nothing from operations.py, so operations.py can import it.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from jsonschema import Draft202012Validator

from . import events, validation
from .errors import HistosError

STATE_FILENAME = "yolo.json"
FORMAT_VERSION = 1
ROLES = ("orchestrator", "builder", "reviewer")
STATUS_RUNNING = "running"
SCHEMA_FILENAME = "histos-yolo.schema.json"


@dataclass(frozen=True)
class YoloSession:
    session_id: str
    status: str
    roles: dict[str, tuple[str, ...]]
    cards: dict[str, dict] = field(default_factory=dict)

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
    if errors:
        raise HistosError(f"the yolo state {path} is not valid:\n" + "\n".join(f"  - {e}" for e in errors))
    return YoloSession(
        session_id=state["session_id"],
        status=state["status"],
        roles={role: tuple(state["roles"].get(role, [])) for role in ROLES},
        cards=dict(state.get("cards") or {}),
    )


def active_session(vault_root: Path) -> YoloSession | None:
    """The running session, or None (no state file, or a stopped/finished one)."""
    session = load(vault_root)
    return session if session is not None and session.running else None
