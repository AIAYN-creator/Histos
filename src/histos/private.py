"""Private cards: `private: ["eva-*"]` in histos.config.yaml. What agents read (`status`,
`context` and a subagent's brief) shows only their id and state, and yolo never hands them out.

It keeps a summary out of an agent's way; it isn't a security barrier, since an agent can still
open the files. The human sees everything in Obsidian, the desktop app and `histos diff`.
"""
from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

from . import config

EVERYTHING = ("*",)


def patterns(vault_root: Path, key: str = "private") -> tuple[str, ...]:
    """Read on its own, not through config.load: a mistake elsewhere in the file must neither
    break `status` nor uncover the cards. If `private` itself can't be read, every card is private.
    `human_only` is read the same way (`key`)."""
    try:
        text = config.config_path(vault_root).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ()
    except (OSError, UnicodeDecodeError):
        return EVERYTHING
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError:
        return EVERYTHING if re.search(rf"^{key}\s*:", text, re.MULTILINE) else ()
    if not isinstance(raw, dict) or raw.get(key) is None:
        return ()
    found = raw[key]
    if not isinstance(found, list) or not all(isinstance(p, str) and p for p in found):
        return EVERYTHING
    return tuple(found)


def matches(card_id: str, found: tuple[str, ...]) -> bool:
    return any(fnmatchcase(card_id, p) for p in found)


def is_private(vault_root: Path, card_id: str) -> bool:
    return matches(card_id, patterns(vault_root))
