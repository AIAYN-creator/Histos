"""Reading and writing the cards' YAML frontmatter -- see docs/canvas-schema.md."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import yaml

from .errors import HistosError
from .fsutil import write_text_atomic

# The same safe loader, in C when PyYAML was built with libyaml: `status` reads every card's
# frontmatter, and the pure-Python parser was the biggest cost of a vault with hundreds of cards.
_BASE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_TIMESTAMP_TAG = "tag:yaml.org,2002:timestamp"


def _dates_as_text(base: type) -> type:
    """`base` reading `at: 2026-12-15` as the text in the file, not as a date. Histos always
    quotes its dates, but whatever else rewrites a card (an editor, a script) may not, and then the
    schema, which expects text, would refuse the card. Written back, the date is quoted again."""
    resolvers = {first: [(tag, regexp) for tag, regexp in found if tag != _TIMESTAMP_TAG]
                 for first, found in base.yaml_implicit_resolvers.items()}
    return type("FrontmatterLoader", (base,), {"yaml_implicit_resolvers": resolvers})


_LOADER = _dates_as_text(_BASE_LOADER)

_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)

DEFAULT_META = {
    "description": None,
    "sources": [],
    "estimated_duration_hours": None,
    "actual_duration_hours": None,
    "assigned_to": None,
    "status_note": None,
}


# Fingerprint of the body as Histos last wrote it legitimately (add-card, approve, accept-edit).
# The content_untouched eval compares against it to catch direct writes to content/.
CONTENT_HASH_KEY = "content_hash"


# How the status_note yolo leaves on a card it sets aside starts. Not a reviewer's feedback.
PARKED_NOTE = "yolo: parked"


def is_parked_note(meta: dict) -> bool:
    return str(meta.get("status_note") or "").startswith(PARKED_NOTE)


def clear_parked_note(meta: dict) -> bool:
    """Removes the note yolo left on a card it set aside, and no other. True if there was one."""
    if not is_parked_note(meta):
        return False
    meta["status_note"] = None
    return True


def body_hash(body: str) -> str:
    return hashlib.sha256(body.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def read(path: Path) -> tuple[dict, str]:
    """(frontmatter, body). Raises HistosError -- a clear message, never a traceback -- when the
    file is missing or its frontmatter isn't a YAML mapping."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise HistosError(f"can't find {path}") from None
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    try:
        meta = yaml.load(m.group(1), Loader=_LOADER) or {}
    except yaml.YAMLError as e:
        raise HistosError(f"{path.name}: its frontmatter can't be parsed as YAML: {e}") from None
    if not isinstance(meta, dict):
        raise HistosError(f"{path.name}: its frontmatter must be a set of 'key: value' fields")
    return meta, text[m.end():]


def write(path: Path, meta: dict, body: str) -> None:
    yaml_block = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True)
    write_text_atomic(path, f"---\n{yaml_block}---\n{body}")
