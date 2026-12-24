"""The headless CLI adapter (cod-cli-adapter): runs `claude -p`, `gemini` and the like with the
human's own subscriptions, no paid API.

It plugs into execute_card as ADAPTERS["cli-headless"] through `register()`, which the yolo runner
calls; execution.py never imports this module. The command comes only from ~/.histos/workers.json.
It runs without a shell, as an argument list; the prompt goes in through stdin, never in the
arguments. On timeout the process and its children are killed (CLIs start node and friends).

Honest limit (dec-yolo-workers section 6): the worker runs as the human's OS user. Histos checks
git afterwards; it doesn't isolate the process.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

from . import execution
from .execution import Outcome, Run
from .workers import Worker

TYPE = "cli-headless"
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
DETAIL_CHARS = 300
CMD_METACHARACTERS = set('&|<>^%"\r\n')
_AFTER_KILL_SECONDS = 5

POPEN = subprocess.Popen  # tests swap it to check how processes are started
LIVE: set = set()  # processes running right now, so a second Ctrl+C can kill them all
_LIVE_LOCK = threading.Lock()


def resolve(command) -> tuple[list[str], str]:
    """(the argument list to start, "") or ([], why it can't be)."""
    argv = list(command)
    exe = shutil.which(argv[0])
    if exe is None:
        return [], f"executable not found: {argv[0]}"
    if os.name == "nt" and Path(exe).suffix.lower() in (".cmd", ".bat"):
        bad = sorted({c for a in argv[1:] for c in a if c in CMD_METACHARACTERS})
        if bad:
            return [], (f"{Path(exe).name} runs through cmd.exe, and its arguments carry {' '.join(map(repr, bad))}: "
                        "remove them from its command or point it at the real executable")
    return [exe, *argv[1:]], ""


def capture(argv: list[str], cwd: Path, env: dict, data: bytes, timeout: float, *,
            merge: bool = False) -> tuple[int | None, bytes, bytes]:
    """Runs it to the end: (exit code, stdout, stderr). Past `timeout` it's killed with its children
    and the code is None. `merge`: stderr goes into stdout. OSError if it can't start."""
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    proc = POPEN(argv, shell=False, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                 stderr=subprocess.STDOUT if merge else subprocess.PIPE, **kwargs)
    with _LIVE_LOCK:
        LIVE.add(proc)
    try:
        try:
            out, err = proc.communicate(input=data, timeout=timeout)
            return proc.returncode, out or b"", err or b""
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                out, err = proc.communicate(timeout=_AFTER_KILL_SECONDS)
            except (subprocess.TimeoutExpired, ValueError, OSError):
                out, err = b"", b""
            return None, out or b"", err or b""
        except KeyboardInterrupt:  # only when it runs in the main thread
            _kill_tree(proc)
            raise
    finally:
        _forget(proc)


class CliAdapter:
    def run(self, worker: Worker, prompt: str, cwd: Path) -> Run:
        start = time.monotonic()
        argv, problem = resolve(worker.command)
        if problem:
            return Run(Outcome.FAILED, detail=problem)
        try:
            code, out, err = capture(argv, cwd, dict(os.environ, HISTOS_YOLO="1"), prompt.encode("utf-8"),
                                     worker.timeout_sec)
        except OSError as e:
            return Run(Outcome.FAILED, detail=f"can't start {argv[0]}: {e}")
        seconds = round(time.monotonic() - start, 3)
        text, cut = _decode(out)
        if code is None:
            return Run(Outcome.TIMEOUT, text, seconds, f"ran past {worker.timeout_sec} s; killed with its children")
        note = f"output cut at {MAX_OUTPUT_BYTES // (1024 * 1024)} MB" if cut else ""
        if code == 0:
            return Run(Outcome.SUCCESS, text, seconds, note)
        detail = f"exit code {code}"
        last = _last_line(err)
        if last:
            detail += f": {last}"
        return Run(Outcome.FAILED, text, seconds, "; ".join(x for x in (detail, note) if x))


def _decode(raw: bytes | None) -> tuple[str, bool]:
    raw = raw or b""
    cut = len(raw) > MAX_OUTPUT_BYTES
    return raw[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace"), cut


def _last_line(err: bytes | None) -> str:
    lines = [ln.strip() for ln in (err or b"").decode("utf-8", errors="replace").splitlines() if ln.strip()]
    return lines[-1][:DETAIL_CHARS] if lines else ""


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
            subprocess.run([str(taskkill), "/F", "/T", "/PID", str(proc.pid)], shell=False,
                           capture_output=True, timeout=_AFTER_KILL_SECONDS)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _forget(proc) -> None:
    with _LIVE_LOCK:
        LIVE.discard(proc)


def kill_all() -> int:
    """Kills every worker process still running, with its children. Returns how many."""
    with _LIVE_LOCK:
        procs = list(LIVE)
    for proc in procs:
        _kill_tree(proc)
    return len(procs)


def register(adapters: dict | None = None) -> None:
    """Plugs the adapter into execute_card (the runner calls this once)."""
    (adapters if adapters is not None else execution.ADAPTERS)[TYPE] = CliAdapter()

