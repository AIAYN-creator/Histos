"""A read-only copy of a vault that lives on another machine (cod-vault-sync, dec-http-worker section 1).

`.histos/remote.json`, written by the human in the copy, says where the real one is. There, every
command that writes refuses and shows the one to run over ssh. The check is in the vault lock, which
they all go through, so a new command can't forget it. The read-only ones write nothing at all.
"""
from __future__ import annotations

import json
import os
import shlex
from dataclasses import dataclass
from pathlib import Path

from .errors import HistosError

PATH = Path(".histos") / "remote.json"
NEED_TERMINAL = (("yolo", "start"), ("yolo", "resume"), ("done",), ("prices", "update"))

COMMAND: list[str] | None = None  # what was typed after `histos`; None in the desktop app


@dataclass(frozen=True)
class Remote:
    ssh: str
    path: str


class ReadOnlyCopy(HistosError):
    """This vault is a copy: it's changed on the machine it comes from."""


def is_mirror(vault_root: Path) -> bool:
    return (vault_root / PATH).exists()


def load(vault_root: Path) -> Remote | None:
    """None if the file can't be understood. It's a mirror all the same."""
    try:
        raw = json.loads((vault_root / PATH).read_text(encoding="utf-8"))
        ssh, path = raw["ssh"], raw["path"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    good = isinstance(ssh, str) and ssh and not ssh.startswith("-") and isinstance(path, str) and path
    return Remote(ssh, path) if good else None


def ssh_command(remote: Remote, command: list[str], windows: bool | None = None) -> str:
    """The line to paste in this machine's terminal: a POSIX shell or, on Windows, cmd."""
    windows = os.name == "nt" if windows is None else windows
    words = ["histos", *command]
    terminal = "-t " if any(tuple(command[:len(c)]) == c for c in NEED_TERMINAL) else ""
    if not windows:
        there = f"cd {shlex.quote(remote.path)} && {shlex.join(words)}"
        return f"ssh {terminal}{shlex.quote(remote.ssh)} {shlex.quote(there)}"
    there = f"cd {_no_double_quotes(remote.path)} && {' '.join(map(_no_double_quotes, words))}"
    return f'ssh {terminal}{remote.ssh} "{there}"'


def _no_double_quotes(word: str) -> str:
    """`shlex.quote` for a line inside cmd's double quotes, where another one would end it: the
    remote shell writes them itself."""
    if shlex.quote(word) == word:
        return word
    return "'" + word.replace("'", "'\\''").replace('"', "'$(printf '\\042')'") + "'"


def refuse_if_mirror(vault_root: Path) -> None:
    if not is_mirror(vault_root):
        return
    remote = load(vault_root)
    if remote is None:
        raise ReadOnlyCopy(f"this vault is a read-only copy, and {PATH.as_posix()} doesn't say where the real one is: "
                           'it needs {"ssh": "<host>", "path": "<folder>"}')
    where = ssh_command(remote, COMMAND) if COMMAND else f"{remote.ssh}:{remote.path}"
    raise ReadOnlyCopy(f"this vault is a read-only copy -- run it where the real one is:\n  {where}")
