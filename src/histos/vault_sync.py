"""The vault's own git repository (cod-vault-sync): with `sync: {git: true}`, a `yolo start --run`
session commits and pushes the vault after each step.

It isn't the code's repository, and gitops.py, which never touches main, has nothing to do with it.
Here only status, add, commit and push are run, never with --force, and nothing is ever merged: if
the remote has commits this vault doesn't, somebody else wrote there, and the human has to look.

It also keeps `.histos/manifest.json`, the hash of every file, so that a copy of the vault can tell
whether somebody has changed it by hand.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import subprocess
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from . import config, events
from .errors import HistosError
from .fsutil import write_text_atomic

BRANCH = "main"
TIMEOUT = 60
ALLOWED = ("status", "add", "commit", "push")
SHARED = ("*.canvas", "PROJECT.md", "ARCHITECTURE.md", "AGENTS.md", "CLAUDE.md", config.CONFIG_FILENAME, ".gitignore", "content", "proposals", "propuestas", "approved",
          "aprobados", "evals", ".histos")
# Never uploaded nor compared: they only mean something on the machine that writes them.
IGNORED = (".histos.lock", ".histos/undo_last.json", ".histos/yolo/", ".histos/yolo-scheduled.lock",
           ".histos/remote.json", ".histos/sync.json", ".*.tmp")
MANIFEST = Path(events.LOG_DIR) / "manifest.json"
STATE = Path(events.LOG_DIR) / "sync.json"


class SyncError(HistosError):
    """git said no."""


def enabled(vault_root: Path) -> bool:
    cfg = config.load(vault_root)
    return bool(cfg and cfg.sync_git)


# ---- git ----

def _git(vault_root: Path, command: str, *args: str) -> subprocess.CompletedProcess:
    if command not in ALLOWED or any(a.startswith(("--force", "-f")) for a in args):
        raise HistosError(f"vault_sync: 'git {command}' isn't allowed")
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    try:
        return subprocess.run(["git", command, *args], cwd=vault_root, env=env, stdin=subprocess.DEVNULL, shell=False,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise SyncError(f"git {command} took over {TIMEOUT} s") from None
    except OSError as e:
        raise SyncError(f"can't run git: {e}") from None


def _checked(result: subprocess.CompletedProcess, what: str) -> str:
    if result.returncode != 0:
        raise SyncError(f"git {what}: {(result.stderr or result.stdout).strip()[:300]}")
    return result.stdout


def problem(vault_root: Path) -> str | None:
    """Why this vault can't be synchronised, or None."""
    if not (vault_root / ".git").exists():
        return ("sync.git needs the vault to be the root of its own git repository: inside another one, "
                "it could upload files that aren't the vault's")
    try:
        out = _checked(_git(vault_root, "status", "--porcelain=v2", "--branch", "--untracked-files=no"), "status")
    except SyncError as e:
        return str(e)
    branch = next((line.split(" ", 2)[2] for line in out.splitlines() if line.startswith("# branch.head ")), "")
    return None if branch == BRANCH else f"sync.git needs the vault's repository to be on '{BRANCH}', not '{branch}'"


def missing_ignores(vault_root: Path) -> list[str]:
    try:
        lines = {line.strip() for line in (vault_root / ".gitignore").read_text(encoding="utf-8").splitlines()}
    except FileNotFoundError:
        lines = set()
    return [line for line in IGNORED if line not in lines]


def add_ignores(vault_root: Path, lines: list[str]) -> None:
    path = vault_root / ".gitignore"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    write_text_atomic(path, text + "\n".join(lines) + "\n")


def commit(vault_root: Path, message: str) -> bool:
    """Commits what changed in the vault's own files. False if nothing did."""
    out = _checked(_git(vault_root, "status", "--porcelain", "-z", "--no-renames", "--",
                        *(f":(glob){p}" for p in SHARED)), "status")
    paths = sorted({entry[3:].split("/")[0] for entry in out.split("\0") if entry})
    if not paths:
        return False
    _checked(_git(vault_root, "add", "--all", "--", *paths), "add")
    _checked(_git(vault_root, "commit", "--quiet", "-m", message, "--only", "--", *paths), "commit")
    return True


def push(vault_root: Path) -> dict:
    """What happened, as `.histos/sync.json` keeps it. Never raises because of the remote."""
    try:
        result = _git(vault_root, "push", "--porcelain", "origin", f"{BRANCH}:{BRANCH}")
    except SyncError as e:
        state = {"pending": True, "behind": False, "detail": str(e)}
    else:
        rejected = any(line.startswith("!") and "[rejected]" in line for line in result.stdout.splitlines())
        ok = result.returncode == 0
        lines = [line for line in result.stderr.strip().splitlines() if line.strip()]
        state = {"pending": not ok, "behind": rejected, "detail": "" if ok else (lines[0][:300] if lines else "push failed")}
    state["at"] = events._now()
    (vault_root / STATE).parent.mkdir(exist_ok=True)
    write_text_atomic(vault_root / STATE, json.dumps(state, indent=2) + "\n")
    return state


def pending_text(vault_root: Path) -> str | None:
    """What `status` and `doctor` say when the last push didn't get there."""
    try:
        state = json.loads((vault_root / STATE).read_text(encoding="utf-8"))
        if state["behind"]:
            return ("the vault's remote has commits that aren't here: somebody else wrote there. Histos doesn't merge "
                    "them -- look at them with git")
        return f"the vault's last push didn't get there ({state['detail']})" if state["pending"] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


class Syncer:
    """One session's commits, in order in the main thread, and its pushes in one of their own: a slow
    network never holds the session up."""

    def __init__(self, vault_root: Path) -> None:
        self.vault = vault_root
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="histos-sync")
        self.pushing: Future | None = None
        self.waiting = False  # there are commits no push has picked up
        self.said = ""

    def step(self, message: str) -> None:
        try:
            write_manifest(self.vault)
            self.waiting = commit(self.vault, message) or self.waiting
        except (HistosError, OSError) as e:
            self._say(f"warning: couldn't commit the vault ({e})")
        if self.pushing is not None and self.pushing.done():
            self._collect()
        if self.waiting and self.pushing is None:
            self.waiting = False
            self.pushing = self.pool.submit(push, self.vault)

    def close(self, message: str) -> None:
        self.step(message)
        self._collect()
        if self.waiting:
            self.waiting = False
            self.pushing = self.pool.submit(push, self.vault)
            self._collect()
        self.pool.shutdown()

    def _collect(self) -> None:
        """What the last push said. One that failed is tried again at the next step."""
        if self.pushing is None:
            return
        try:
            failed = self.pushing.result()["pending"]
        except (HistosError, OSError) as e:
            failed = True
            self._say(f"warning: couldn't push the vault ({e})")
        self.pushing = None
        if failed:
            self.waiting = True
            text = pending_text(self.vault)
            if text:
                self._say(f"warning: {text}")

    def _say(self, text: str) -> None:
        if text != self.said:  # not the same line at every step
            self.said = text
            print(text, flush=True)


# ---- the list of hashes ----

def _shared_files(vault_root: Path) -> dict[str, Path]:
    found = {}
    for pattern in SHARED:
        for top in vault_root.glob(pattern):
            for path in top.rglob("*") if top.is_dir() else (top,):
                name = path.relative_to(vault_root).as_posix()
                if path.is_file() and name != MANIFEST.as_posix() and not _ignored(name):
                    found[name] = path
    return found


def _hash(path: Path) -> str:
    """Whatever its line ends: git changes them when it copies a file to Windows."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _ignored(name: str) -> bool:
    last = name.rsplit("/", 1)[-1]
    return any(name.startswith(p) if p.endswith("/") else fnmatch.fnmatchcase(name if "/" in p else last, p) for p in IGNORED)


def write_manifest(vault_root: Path) -> None:
    """Only the files whose size or date changed are read again."""
    old = _read_manifest(vault_root) or {}
    new = {}
    for name, path in sorted(_shared_files(vault_root).items()):
        info = path.stat()
        seen = old.get(name)
        same = seen is not None and seen[1:] == [info.st_size, info.st_mtime_ns]
        new[name] = seen if same else [_hash(path), info.st_size, info.st_mtime_ns]
    if new != old:
        (vault_root / MANIFEST).parent.mkdir(exist_ok=True)
        write_text_atomic(vault_root / MANIFEST, json.dumps({"version": 1, "files": new}, indent=0, sort_keys=True) + "\n")


def _read_manifest(vault_root: Path) -> dict | None:
    try:
        files = json.loads((vault_root / MANIFEST).read_text(encoding="utf-8"))["files"]
        return files if isinstance(files, dict) and all(isinstance(v, list) and len(v) == 3 for v in files.values()) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def refresh_manifest(vault_root: Path) -> None:
    """After any command on a vault that has a list: a card approved between two sessions isn't a
    change made by hand. Never fails the command."""
    if (vault_root / MANIFEST).exists():
        try:
            write_manifest(vault_root)
        except OSError:
            pass


def changed_by_hand(vault_root: Path) -> list[str] | None:
    """In a copy: the files that aren't as the server left them. None without a list to compare with."""
    listed = _read_manifest(vault_root)
    if listed is None:
        return None
    here = _shared_files(vault_root)
    changed = [n for n, (sha, *_) in listed.items()
               if n not in here or _hash(here[n]) != sha]
    return sorted(changed + [n for n in here if n not in listed])
