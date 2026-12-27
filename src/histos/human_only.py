"""Cards only the human decides on: `human_only: ["dec-*"]` in histos.config.yaml.

Agents see and build them like any other; what no agent reviewer can do is approve or reject one.
`yolo start` copies the patterns into the session, and what counts is that copy plus whatever the
file says now: loosening it halfway through a session changes nothing until the next one.
"""
from __future__ import annotations

from pathlib import Path

from . import branches, private, yolo
from .errors import HistosError

KEY = "human_only"


def patterns(vault_root: Path, state: dict | None = None) -> tuple[str, ...]:
    """The session's copy (`state`) plus the file's. If the file can't be read, every card."""
    copied = (state or {}).get(KEY) or []
    return tuple(dict.fromkeys([*copied, *private.patterns(vault_root, KEY)]))


def current(vault_root: Path) -> tuple[str, ...]:
    """For what only shows the mark: a session that can't be read must not break `status`."""
    try:
        session = yolo.active_session(vault_root)
    except HistosError:
        session = None
    return patterns(vault_root, session.state if session else None)


def decides(data: dict, card_id: str, found: tuple[str, ...]) -> bool:
    """Whether only the human closes this card: it matches the patterns, or a branch of the plan
    hangs from what it answers. A measurement is never closed by a review, so it doesn't count."""
    return matches(card_id, found) or branches.decides_a_branch(data, card_id)


matches = private.matches
