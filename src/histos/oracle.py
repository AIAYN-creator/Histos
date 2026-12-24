"""The oracle of a yolo --run session (cod-oracle-eval, dec-http-worker section 4): a command of the
human's, normally the tests, that has to succeed before a code card is proposed.

It comes only from the vault's config, runs without a shell and never while holding the vault lock.
It runs code a model has just written, as the human's own user: Histos hides from it the variables
that look like secrets, and isolates nothing.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import time
from dataclasses import dataclass
from pathlib import Path

from . import cli_adapter, events, gitops, lock

DEFAULT_TIMEOUT_SEC = 900
TAIL_LINES, TAIL_BYTES = 40, 4096
SECRETS = ("*_KEY", "*_TOKEN", "*_SECRET", "*_PASSWORD")

SUCCESS, FAILED, TIMEOUT = "success", "failed", "timeout"


@dataclass(frozen=True)
class Result:
    outcome: str
    seconds: float
    code: int | None = None
    size: int = 0
    tail: str = ""
    detail: str = ""

    @property
    def passed(self) -> bool:
        return self.outcome == SUCCESS

    def explain(self) -> str:
        return f"the tests didn't pass ({self.detail}). Their last lines:\n\n{self.tail or '(no output)'}"


def environment(source=None) -> dict[str, str]:
    source = os.environ if source is None else source
    kept = {k: v for k, v in source.items() if not any(fnmatch.fnmatchcase(k.upper(), p) for p in SECRETS)}
    # Unbuffered: otherwise a Python program's errors come out before the lines they follow.
    return {**kept, "HISTOS_YOLO": "1", "PYTHONUNBUFFERED": "1"}


def run(command: list[str], timeout_sec: float, repo: Path) -> Result:
    start = time.monotonic()
    argv, problem = cli_adapter.resolve(command)
    if problem:
        return Result(FAILED, 0.0, detail=problem)
    try:
        code, out, _ = cli_adapter.capture(argv, repo, environment(), b"", timeout_sec, merge=True)
    except OSError as e:
        return Result(FAILED, 0.0, detail=f"can't start {argv[0]}: {e}")
    seconds = round(time.monotonic() - start, 3)
    if code is None:
        return Result(TIMEOUT, seconds, None, len(out), _tail(out), f"still running after {timeout_sec} s")
    return Result(SUCCESS if code == 0 else FAILED, seconds, code, len(out), _tail(out), f"exit code {code}")


def _tail(out: bytes) -> str:
    lines = out[-TAIL_BYTES:].decode("utf-8", errors="replace").splitlines()
    return "\n".join(lines[-TAIL_LINES:]).strip("\n")


def run_and_record(vault_root: Path, card_id: str, identity: str, command: list[str], timeout_sec: float,
                   repo: Path) -> Result:
    result = run(command, timeout_sec, repo)
    data = {"identity": identity, "outcome": result.outcome, "seconds": result.seconds, "output": result.size}
    if result.code is not None:
        data["code"] = result.code
    with lock.vault_lock(vault_root, "yolo oracle_finished", actor="agent"):
        events.emit("oracle_finished", card=card_id, **data)
    return result


def fingerprint(repo: Path) -> dict[str, str]:
    """What isn't committed yet, file by file: the oracle's result is only worth that content."""
    return {path: hashlib.sha256((repo / path).read_bytes()).hexdigest() if (repo / path).is_file() else ""
            for path in gitops.changed_paths(repo)}
