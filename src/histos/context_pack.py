"""The prompt of a builder without tools (cod-context-pack, dec-http-worker section 5): it can't open
a file, so what it needs goes in here, up to its token limit.

The order is fixed, from what changes least to what changes most, so that the model's server can
reuse what it has already read: the rules and the vault's guides are the same all session long, the
card and its files the same between attempts, and what went wrong last time comes last.
"""
from __future__ import annotations

import fnmatch
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import canvas, context, contract, frontmatter, gitops, measure, operations, private
from .errors import HistosError
from .hostqueue import REPO_TYPES

DEFAULT_MAX_TOKENS = 8000  # not measured yet
CHARS_PER_TOKEN = 3        # code takes more tokens than prose: `classify` counts 4
ANSWER_SHARE = 4           # one part in this many is kept for the answer
MAX_FILE_BYTES = 200 * 1024
SECRET_FILES = (".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "*.kdbx", "id_rsa*", "id_ed25519*", "id_ecdsa*",
                ".netrc", ".npmrc", ".pypirc", "credentials*", "secrets*")

RULES = """You build one card of a project. Histos, the program that sends you this, uses your answer as it is.
- You have no tools: you can't open files or run anything. All you can use is written below.
- End your answer with a line that reads exactly `## Output`. After it, a short summary in markdown:
  what you did, why, and how it meets the card's "Done when". That is your proposal.
- If the card's name starts with {code_types}, you change files by writing blocks after the
  summary, one per change, exactly like this:

FILE: src/app.py
<<<<<<< SEARCH
the exact lines there now
=======
the new lines
>>>>>>> REPLACE

- SEARCH must be whole lines, copied exactly, that appear only once in the file. Leave it empty to
  create a new file. You can't delete or rename files.
- You may only change files matching: {writable}
- Any other card is only text: no blocks.
"""


class TooBig(HistosError):
    """Not even the card and the files it names fit."""


@dataclass
class Pack:
    text: str
    tokens: int
    files: list[str]                                        # whole, in the order they appear
    dropped: list[str] = field(default_factory=list)        # from its dependencies: they didn't fit


def tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def prefix(writable: list[str]) -> str:
    *most, last = [f"`{p}-`" for p in REPO_TYPES]
    return RULES.format(code_types=f"{', '.join(most)} or {last}", writable=", ".join(writable) or "none")


def build(vault_root: Path, repo: Path, card_id: str, writable: list[str], max_tokens: int | None = None) -> Pack:
    """The whole prompt. TooBig if it can't fit even without its dependencies' files."""
    data = canvas.load(vault_root)
    card = canvas.find_card(data, card_id)
    meta, body = context.read_card(vault_root, card)
    room = (max_tokens or DEFAULT_MAX_TOKENS) * (ANSWER_SHARE - 1) // ANSWER_SHARE

    tracked = _tracked(vault_root, repo)
    note = measure.instrument_note(vault_root, data, card_id)
    about = _card(card, meta, body) + (f"\n\n{note}" if note else "")
    cited, notes = _cited("\n".join([about, *map(str, meta.get("sources") or [])]), tracked, repo)
    contents: dict[str, str] = {}
    for path in cited:
        text, why_not = _read(repo, path)
        if text is None:
            notes.append(f"`{path}` isn't included: {why_not}.")
        else:
            contents[path] = text
    named = list(contents)
    related = []
    for path in _from_dependencies(vault_root, data, card, repo):
        if path in tracked and path not in cited and (text := _read(repo, path)[0]) is not None:
            contents[path] = text
            related.append(path)

    head = [prefix(writable), *_guides(vault_root), about]
    tail = _last_attempt(vault_root, card_id, meta)
    dropped: list[str] = []
    while True:
        files = named + related
        missing = [f"Left out because they don't fit: {', '.join(f'`{p}`' for p in dropped)}."] if dropped else []
        text = "\n\n".join([*head, *_files(files, contents, notes + missing), *tail]) + "\n"
        if tokens(text) <= room:
            return Pack(text, tokens(text), files, dropped)
        if not related:
            raise TooBig(f"'{card_id}' and the files it names take {tokens(text)} tokens, and there is room for {room}")
        biggest = max(related, key=lambda p: (len(contents[p]), p))
        related.remove(biggest)
        dropped.append(biggest)


# ---- the sections ----

def card_text(vault_root: Path, card_id: str) -> str:
    """The card on its own: what a reviewer without tools compares the work with."""
    card = canvas.find_card(canvas.load(vault_root), card_id)
    return _card(card, *context.read_card(vault_root, card))


def _guides(vault_root: Path) -> list[str]:
    return [f"# {label} ({name})\n\n{(vault_root / name).read_text(encoding='utf-8').strip()}"
            for name, label in context.GUIDANCE_FILES if (vault_root / name).exists()]


def _card(card: dict, meta: dict, body: str) -> str:
    title, _, rest = body.strip().partition("\n") if body.strip().startswith("# ") else ("", "", body)
    parts = [f"# The card: {card['id']}"]
    if title:
        parts.append(f"Title: {title[2:].strip()}")
    if meta.get("description"):
        parts.append(f"Description: {meta['description']}")
    if meta.get(operations.DONE_WHEN_KEY):
        parts.append(f"Done when: {meta[operations.DONE_WHEN_KEY]}")
    rest = rest.strip()
    if rest and " ".join(rest.split()) != " ".join(str(meta.get("description") or "").split()):
        parts.append(f"What was already agreed:\n\n{rest}")
    return "\n\n".join(parts)


def _files(paths: list[str], contents: dict[str, str], notes: list[str]) -> list[str]:
    if not paths and not notes:
        return []
    parts = ["# Files, as they are now"]
    for path in paths:
        text = contents[path]
        fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", text)), default=0))
        parts.append(f"FILE: {path}\n{fence}\n{text.rstrip(chr(10))}\n{fence}")
    return ["\n\n".join(parts + notes)]


def _last_attempt(vault_root: Path, card_id: str, meta: dict) -> list[str]:
    said = [] if frontmatter.is_parked_note(meta) or not meta.get("status_note") \
        else [f"The reviewer rejected it: {meta['status_note']}"]
    notice = contract.read_notice(vault_root, card_id)
    if notice:
        said.append(notice)
    return ["# Your previous attempt was refused\n\n" + "\n\n".join(said)] if said else []


# ---- which files ----

def _tracked(vault_root: Path, repo: Path) -> set[str]:
    """The files git follows, without the vault's own if it lives in the repository."""
    root, vault = repo.resolve(), vault_root.resolve()
    inside = vault.relative_to(root).as_posix() if vault != root and root in vault.parents else None
    return {p for p in gitops.tracked_files(repo) if inside is None or not p.startswith(inside + "/")}


def _cited(text: str, tracked: set[str], repo: Path) -> tuple[list[str], list[str]]:
    """(the files the text names, notes about names that could be several)."""
    root = repo.resolve().as_posix()
    text = text.replace("\\", "/").replace(root + "/", " ")
    found: dict[str, None] = {}
    notes: dict[str, None] = {}
    for word in re.findall(r"[\w./+-]+", text):
        name = word.removeprefix("./").rstrip(".-")
        if name in tracked:
            found[name] = None
        elif "." in name.strip("/."):
            same = sorted(p for p in tracked if p.endswith("/" + name))
            if len(same) == 1:
                found[same[0]] = None
            elif same:
                notes[f"`{name}` could be any of these, so none is included: "
                      f"{', '.join(f'`{p}`' for p in same[:5])}."] = None
    return list(found), list(notes)


def _from_dependencies(vault_root: Path, data: dict, card: dict, repo: Path) -> list[str]:
    hidden = private.patterns(vault_root)
    found: dict[str, None] = {}
    for dep, _ in context.dependencies(vault_root, data, card):
        if not private.matches(dep["id"], hidden):
            found.update(dict.fromkeys(gitops.files_of_card(repo, dep["id"])))
    return list(found)


def _read(repo: Path, path: str) -> tuple[str | None, str]:
    """(its text, "") or (None, why it can't go in a prompt)."""
    target = repo / path
    if any(fnmatch.fnmatchcase(target.name.lower(), p) for p in SECRET_FILES):
        return None, "it may hold secrets"
    if target.is_symlink() or not target.is_file():
        return None, "it isn't a plain file"
    if target.stat().st_size > MAX_FILE_BYTES:
        return None, f"it's over {MAX_FILE_BYTES // 1024} KB"
    raw = target.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, "it isn't text"
    return (None, "it isn't text") if "\0" in text else (text.replace("\r\n", "\n"), "")
