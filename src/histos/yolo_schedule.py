"""A yolo start for later: `histos yolo start --at 23:30`.

Until that time there is no session, no branch and nothing in yolo.json: only
.histos/yolo-scheduled.json and the process that waits, in the human's own terminal. So no reviewer
can approve anything before the time, and closing the terminal cancels it -- it never starts later
by surprise. That process holds an operating system lock while it waits: whether it's still there
is asked of the system, not guessed from a process number another program may have now.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from . import events, lock, yolo, yolo_time
from .errors import HistosError
from .fsutil import write_text_atomic

FILENAME = "yolo-scheduled.json"
LOCK_FILENAME = "yolo-scheduled.lock"
WAITING, FAILED = "waiting", "failed"
MAX_LATE = timedelta(minutes=30)  # the computer slept through the time: later than this, it's not what you asked for
POLL = 2.0
SLEEP = time.sleep  # tests swap it


class Cancelled(HistosError):
    """The human cancelled it while it waited."""


def _path(vault_root: Path) -> Path:
    return vault_root / events.LOG_DIR / FILENAME


def load(vault_root: Path) -> dict | None:
    try:
        found = json.loads(_path(vault_root).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise HistosError(f"can't read {_path(vault_root)}: {e} -- 'histos yolo stop' removes it") from e
    if not isinstance(found, dict) or events.parse_ts(found.get("at")) is None:
        raise HistosError(f"{_path(vault_root)} isn't valid -- 'histos yolo stop' removes it")
    return found


def _save(vault_root: Path, record: dict) -> None:
    _path(vault_root).parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(_path(vault_root), json.dumps(record, indent=2, ensure_ascii=False) + "\n")


def clear(vault_root: Path) -> bool:
    """Cancels it (the process that waits sees it's gone) or forgets a failed one."""
    for last in (False,) * 9 + (True,):
        try:
            _path(vault_root).unlink()
            return True
        except FileNotFoundError:
            return False
        except PermissionError:  # Windows: someone is reading it this very moment
            if last:
                raise
            time.sleep(0.05)
    return False


def alive(vault_root: Path) -> bool:
    """Is the process that waits still there?"""
    return lock.is_held(vault_root / events.LOG_DIR / LOCK_FILENAME)


def waiting(vault_root: Path) -> dict | None:
    """The start that will really happen, or None."""
    record = load(vault_root)
    return record if record and record.get("status") == WAITING and alive(vault_root) else None


def describe(vault_root: Path) -> str | None:
    """One line for `yolo status`."""
    record = load(vault_root)
    if record is None:
        return None
    at = yolo_time.show(events.parse_ts(record["at"]))
    if record.get("status") == FAILED:
        return f"the start scheduled for {at} didn't happen: {record.get('detail')}"
    if not alive(vault_root):
        return f"a start was scheduled for {at}, but the process that waited for it is gone: nothing will start"
    return f"scheduled for {at} (branch '{record.get('branch')}') -- 'histos yolo stop' cancels it"


@contextmanager
def held(vault_root: Path, at: datetime, branch: str):
    """The schedule on disk, for as long as this process is here."""
    folder = vault_root / events.LOG_DIR
    folder.mkdir(parents=True, exist_ok=True)
    with lock.file_lock(folder / LOCK_FILENAME, "yolo start --at"):
        record = {"id": secrets.token_hex(4), "status": WAITING, "at": at.isoformat(), "branch": branch,
                  "pid": os.getpid(), "scheduled_at": yolo.now()}
        _save(vault_root, record)
        try:
            yield record
        except (KeyboardInterrupt, Cancelled):
            if still_on(vault_root, record):
                clear(vault_root)
            raise


def still_on(vault_root: Path, record: dict) -> bool:
    found = load(vault_root)
    return found is not None and found.get("id") == record["id"]


def wait(vault_root: Path, record: dict) -> None:
    """Returns when it's time. By the wall clock, so a sleep in between doesn't delay it."""
    at = events.parse_ts(record["at"])
    while True:
        if not still_on(vault_root, record):
            raise Cancelled("the scheduled start was cancelled")
        left = (at - yolo_time.now()).total_seconds()
        if left <= 0:
            break
        SLEEP(min(POLL, left))
    late = yolo_time.now() - at
    if late > MAX_LATE:
        raise HistosError(f"it was {round(late.total_seconds() / 60)} minutes late (was the computer asleep?)")


def failed(vault_root: Path, record: dict, detail: str) -> None:
    if still_on(vault_root, record):
        _save(vault_root, {**record, "status": FAILED, "detail": detail})


def wait_for_session(vault_root: Path) -> str:
    """`yolo wait-start`, for an orchestrator without --run: blocks until the session begins."""
    while True:
        record = load(vault_root)  # read before the session: it's removed only once that one exists
        session = yolo.active_session(vault_root)
        if session is not None:
            return session.session_id
        if record is None:
            raise HistosError("no yolo start is scheduled (or it was cancelled)")
        if record.get("status") == FAILED or not alive(vault_root):
            raise HistosError(describe(vault_root) or "no yolo start is scheduled")
        SLEEP(POLL)


@contextmanager
def awake():
    """Windows: don't sleep for inactivity meanwhile. It doesn't stop a closed lid."""
    if sys.platform != "win32":
        yield
        return
    import ctypes
    continuous, system_required = 0x80000000, 0x00000001
    ctypes.windll.kernel32.SetThreadExecutionState(continuous | system_required)
    try:
        yield
    finally:
        ctypes.windll.kernel32.SetThreadExecutionState(continuous)
