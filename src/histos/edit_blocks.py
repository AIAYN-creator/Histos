"""SEARCH/REPLACE blocks: how a model without tools changes files (cod-diff-apply, dec-http-worker).

    FILE: src/app.py
    <<<<<<< SEARCH
    the exact lines there now
    =======
    the new lines
    >>>>>>> REPLACE

`parse` reads them, `plan` checks every one without writing anything, `apply` writes and `restore`
undoes it. The text searched for is whole lines and must be there exactly once: Histos never
guesses. An empty SEARCH creates a file. It's all or none, power cuts included: the originals go to
a journal on disk before the first change. This module knows nothing about yolo or git.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .errors import HistosError
from .fsutil import write_bytes_atomic, write_text_atomic

FILE = "FILE:"
SEARCH, SEPARATOR, REPLACE = "<<<<<<< SEARCH", "=======", ">>>>>>> REPLACE"
JOURNAL = "journal.json"
SIMILAR_LINES = 5
MAX_FILE_BYTES = 2 * 1024 * 1024
_BOM = b"\xef\xbb\xbf"
_RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?", re.IGNORECASE)


class EditError(HistosError):
    """The blocks can't be applied. The message is written for the model that sent them."""


class ChangedSince(HistosError):
    """A file isn't as Histos left it: somebody else changed it, so nothing is restored."""


@dataclass(frozen=True)
class Block:
    path: str
    search: tuple[str, ...]
    replace: tuple[str, ...]


@dataclass(frozen=True)
class Change:
    path: str               # relative to the repository, with forward slashes
    before: bytes | None    # None: the file is new
    after: bytes


@dataclass(frozen=True)
class Plan:
    repo: Path
    changes: tuple[Change, ...]


# ---- reading the answer ----

def split_lines(text: str) -> list[str]:
    """Only real line breaks: str.splitlines also cuts at form feeds and the like, which are code."""
    return [line.removesuffix("\r") for line in text.split("\n")]


def parse(text: str) -> tuple[str, list[Block]]:
    """(the text around the blocks, the blocks). EditError if one is malformed."""
    prose: list[str] = []
    blocks: list[Block] = []
    lines = split_lines(text)
    path: str | None = None
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if line.startswith(FILE):
            if path is not None:
                raise EditError(f"block {len(blocks) + 1}: '{FILE} {path}' isn't followed by '{SEARCH}'")
            path = line[len(FILE):].strip().strip("`").strip()
        elif line == SEARCH:
            number = len(blocks) + 1
            if path is None:
                raise EditError(f"block {number}: there is no '{FILE} <path>' line before '{SEARCH}'")
            end = next((j for j in range(i + 1, len(lines)) if lines[j].rstrip() in (REPLACE, SEARCH)), None)
            if end is None or lines[end].rstrip() == SEARCH:
                raise EditError(f"block {number} ({path}): it isn't closed with '{REPLACE}'")
            body = lines[i + 1:end]
            middles = [j for j, text_line in enumerate(body) if text_line.rstrip() == SEPARATOR]
            if len(middles) != 1:
                raise EditError(f"block {number} ({path}): it needs exactly one '{SEPARATOR}' line and has "
                                f"{len(middles)}. If the file has that line itself, leave it out of the block")
            blocks.append(Block(path, tuple(body[:middles[0]]), tuple(body[middles[0] + 1:])))
            path, i = None, end
        elif line == REPLACE or (line == SEPARATOR and path is not None):
            raise EditError(f"block {len(blocks) + 1}: '{line}' without its '{SEARCH}'. If the file has that line "
                            "itself, leave it out of the block")
        elif path is None:
            prose.append(lines[i])
        elif line and not line.startswith("```"):  # between FILE and SEARCH only a fence may come
            raise EditError(f"block {len(blocks) + 1}: '{FILE} {path}' isn't followed by '{SEARCH}'")
        i += 1
    if path is not None:
        raise EditError(f"block {len(blocks) + 1}: '{FILE} {path}' isn't followed by '{SEARCH}'")
    return (_without_empty_fences(prose) if blocks else "\n".join(prose)), blocks


def _without_empty_fences(lines: list[str]) -> str:
    """Models wrap the blocks in ``` fences; with the blocks taken out, those are left empty."""
    kept: list[str] = []
    for line in lines:
        if line.strip() == "```" and (at := next((k for k in range(len(kept) - 1, -1, -1) if kept[k].strip()), None)) \
                is not None and kept[at].startswith("```") and not _open_before(kept[:at]):
            del kept[at:]
            continue
        kept.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def _open_before(lines: list[str]) -> bool:
    return sum(line.startswith("```") for line in lines) % 2 == 1


# ---- where it may write ----

def _pattern(glob: str) -> re.Pattern:
    out = ""
    for part in re.findall(r"\*\*/|\*\*|\*|\?|[^*?]+", glob.replace("\\", "/")):
        out += {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}.get(part) or re.escape(part)
    return re.compile(out, re.IGNORECASE if os.name == "nt" else 0)


def is_writable(path: str, writable: Iterable[str]) -> bool:
    """`path` as it is in the repository. Never a conftest.py: pytest runs it without being asked."""
    if path.lower().rsplit("/", 1)[-1] == "conftest.py":
        return False
    return any(_pattern(glob).fullmatch(path) for glob in writable)


def _locate(repo: Path, raw: str, writable: Iterable[str]) -> str:
    """The path, relative to the repository and as it is on disk. EditError if it isn't allowed."""
    path = raw.replace("\\", "/")
    parts = path.split("/")
    if not path or path.startswith("/") or ":" in path or any(ord(c) < 32 for c in path) \
            or any(p in ("", ".", "..") or p != p.rstrip(". ") or _RESERVED.fullmatch(p) for p in parts):
        raise EditError(f"'{raw}' isn't a valid path: write it relative to the repository, like src/app.py")
    root = repo.resolve()
    lexical, real = root.joinpath(*parts), root.joinpath(*parts).resolve()
    if os.path.normcase(real) != os.path.normcase(lexical):  # a link, or another name for some other file
        raise EditError(f"'{raw}' goes through a link: that isn't allowed")
    path = real.relative_to(root).as_posix()
    if ".git" in path.lower().split("/") or not is_writable(path, writable):
        raise EditError(f"'{raw}' can't be changed here. What can: {', '.join(writable) or 'nothing'}")
    return path


# ---- checking ----

def plan(repo: Path, blocks: Iterable[Block], writable: Iterable[str]) -> Plan:
    """What the blocks do, without writing anything. EditError names every block that doesn't fit."""
    writable = tuple(writable)
    before: dict[str, bytes | None] = {}
    after: dict[str, str] = {}   # without its BOM
    errors: list[str] = []
    for number, block in enumerate(blocks, 1):
        try:
            path = _locate(repo, block.path, writable)
            if path not in before:
                before[path], text = _read(repo / path, block.path)
                if text is not None:
                    after[path] = text
            after[path] = _edited(after.get(path), block)
        except EditError as e:
            errors.append(f"block {number} ({block.path}): {e}")
    if errors:
        raise EditError("\n".join(errors))
    changes = []
    for path, text in after.items():
        old = before[path]
        new = (_BOM if (old or b"").startswith(_BOM) else b"") + text.encode("utf-8")
        if new != old:
            changes.append(Change(path, old, new))
    if not changes:
        raise EditError("the blocks change nothing: every file would stay as it is")
    return Plan(repo, tuple(changes))


def _read(path: Path, name: str) -> tuple[bytes | None, str | None]:
    if not path.exists():
        return None, None
    if not path.is_file():
        raise EditError("it isn't a file")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise EditError(f"the file is over {MAX_FILE_BYTES // 1024 // 1024} MB")
    raw = path.read_bytes()
    try:
        return raw, raw.removeprefix(_BOM).decode("utf-8")
    except UnicodeDecodeError:
        raise EditError("the file isn't UTF-8 text") from None


def _edited(text: str | None, block: Block) -> str:
    if not any(line.strip() for line in block.search):
        if text is not None:
            raise EditError("the file already exists, and an empty SEARCH creates a new one: "
                            "put in SEARCH the lines to change")
        return "\n".join(block.replace) + "\n"
    if text is None:
        raise EditError("the file doesn't exist. To create it, leave SEARCH empty")
    body = r"\r?\n".join(re.escape(line.rstrip("\r")) for line in block.search)
    found = [m.span(1) for m in re.finditer(rf"(?:(?<=\n)|\A)(?=({body})(?:\r?\n|\Z))", text)]
    if len(found) != 1:
        raise EditError(_not_once(len(found), text, block))
    start, end = found[0]
    newline = "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"
    if not block.replace:  # the lines go away, with their line break
        rest = text[end:]
        return text[:start] + rest[2 if rest.startswith("\r\n") else 1 if rest.startswith("\n") else 0:]
    return text[:start] + newline.join(line.rstrip("\r") for line in block.replace) + text[end:]


def _not_once(times: int, text: str, block: Block) -> str:
    if times:
        return f"the SEARCH text is there {times} times and must be there once: add lines around it"
    wanted = next(line for line in block.search if line.strip()).strip()
    lines = split_lines(text)
    matcher = difflib.SequenceMatcher(b=wanted, autojunk=False)
    scored = []
    for number, line in enumerate(lines, 1):
        matcher.set_seq1(line.strip())
        if line.strip() and matcher.real_quick_ratio() > 0.4 and matcher.quick_ratio() > 0.4:
            scored.append((-matcher.ratio(), number, line))
    closest = "".join(f"\n    line {number}: {line}" for _, number, line in sorted(scored)[:SIMILAR_LINES])
    return "the SEARCH text isn't there (0 times): copy the lines exactly, with their spaces" \
        + (f". The most similar lines:{closest}" if closest else "")


# ---- writing and undoing ----

def _sha(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def apply(planned: Plan, journal: Path, **about) -> None:
    """Writes the changes. `journal` is a folder of its own where the originals go first; `about` is
    kept with them for whoever restores."""
    if journal.exists():
        raise HistosError(f"{journal} is still there: restore it first")
    journal.mkdir(parents=True)
    root = planned.repo.resolve()
    entries, folders = [], []
    for i, change in enumerate(planned.changes):
        target = root / change.path
        entry = {"path": change.path, "before": _sha(change.before), "after": _sha(change.after)}
        if change.before is None:
            missing = [p for p in target.parents if p != root and root in p.parents and not p.exists()]
            folders += [p.relative_to(root).as_posix() for p in missing]
            write_bytes_atomic(journal / f"{i}.new", change.after)
            entry["created"] = f"{i}.new"
        else:
            write_bytes_atomic(journal / f"{i}.orig", change.before)
            entry.update(original=f"{i}.orig", mode=stat.S_IMODE(target.stat().st_mode))
        entries.append(entry)
    folders = sorted(set(folders), key=lambda p: -p.count("/"))  # the deepest first
    write_text_atomic(journal / JOURNAL, json.dumps({"repo": str(root), "files": entries, "folders": folders, **about}))
    for change, entry in zip(planned.changes, entries):
        target = root / change.path
        target.parent.mkdir(parents=True, exist_ok=True)
        if change.before is None:
            with open(target, "xb") as fh:  # x: never over a file that appeared meanwhile
                fh.write(change.after)
                fh.flush()
                os.fsync(fh.fileno())
        else:
            write_bytes_atomic(target, change.after)
            os.chmod(target, entry["mode"])


def read_journal(journal: Path) -> dict | None:
    """None if there is nothing to undo: no journal, or a cut before it was complete (and so before
    the first change)."""
    try:
        return json.loads((journal / JOURNAL).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise HistosError(f"can't read {journal / JOURNAL}: {e}") from None


def is_applied(journal: Path) -> bool:
    """Every file is as `apply` left it."""
    data = read_journal(journal)
    return data is not None and all(
        (target := Path(data["repo"]) / e["path"]).is_file() and _sha(target.read_bytes()) == e["after"]
        for e in data["files"])


def _cut_short(journal: Path, entry: dict, target: Path) -> bool:
    """A new file the power cut left half written."""
    return entry["before"] is None and target.is_file() \
        and (journal / entry["created"]).read_bytes().startswith(target.read_bytes())


def restore(journal: Path) -> list[str]:
    """Leaves every file as it was before `apply`, and forgets the journal. Returns their paths.
    ChangedSince, touching nothing, if a file is neither as it was nor as Histos left it."""
    data = read_journal(journal)
    if data is None:
        discard(journal)
        return []
    root = Path(data["repo"])
    pending = []
    for entry in data["files"]:
        target = root / entry["path"]
        now = _sha(target.read_bytes()) if target.is_file() else None
        if now not in (entry["before"], entry["after"]) and not _cut_short(journal, entry, target):
            raise ChangedSince(f"{entry['path']} was changed by someone else after Histos wrote it: nothing restored. "
                               f"The originals are in {journal}")
        if now != entry["before"]:
            pending.append((target, entry))
    for target, entry in pending:
        if entry["before"] is None:
            target.unlink()
        else:
            write_bytes_atomic(target, (journal / entry["original"]).read_bytes())
            os.chmod(target, entry["mode"])
    for entry in data["files"]:  # what a cut halfway through an atomic write leaves behind
        target = root / entry["path"]
        leftover = re.compile(re.escape(f".{target.name}.") + r"[a-z0-9_]{8}\.tmp")
        for tmp in list(target.parent.iterdir()) if target.parent.is_dir() else ():
            if leftover.fullmatch(tmp.name):
                tmp.unlink()
    for folder in data["folders"]:
        try:
            (root / folder).rmdir()
        except OSError:
            pass  # already gone, or somebody put something there
    discard(journal)
    return [entry["path"] for entry in data["files"]]


def discard(journal: Path) -> None:
    """The changes stay: forget how to undo them. The journal goes first, so a cut halfway never
    leaves one without its originals."""
    (journal / JOURNAL).unlink(missing_ok=True)
    shutil.rmtree(journal, ignore_errors=True)
