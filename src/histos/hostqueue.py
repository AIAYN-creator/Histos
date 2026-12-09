"""When a card may run on a worker (cod-host-queue). execute_card says how; this says when.

Three rules:
1. Per worker: at most `max_concurrency` runs at a time. This is the real limit -- two workers on
   the same laptop (Claude and Gemini, say) may run side by side, each within its own.
2. Per host: no extra cap. `host` is recorded for telemetry and for 4.1; a machine that can only
   take one local model at a time says so with that worker's max_concurrency.
3. Per repository: one card *that changes the repo* at a time, because there's a single working
   tree (dec-yolo-loop section 4). Before it starts, nobody knows if a card will change the repo,
   so its type decides: cod-, pru- and rel- take the repo slot; dec-, doc- and reviews don't.

`try_acquire` never blocks: the loop is never stuck waiting on a slot, it picks something else or
waits for a run to finish. Named hostqueue, not queue, so it never shadows the stdlib module.
"""
from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Iterable

from .workers import Worker

REPO_TYPES = ("cod", "pru", "rel")


def uses_repo(card_id: str, role: str = "builder") -> bool:
    return role == "builder" and card_id.split("-", 1)[0] in REPO_TYPES


@dataclass(frozen=True)
class Lease:
    worker: str
    repo: bool

    @property
    def slot(self) -> str:
        return "repo" if self.repo else "free"


class Slots:
    """What's running, per worker and on the repo. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: dict[str, int] = {}
        self._repo_busy = False

    def try_acquire(self, worker: Worker, repo: bool) -> Lease | None:
        with self._lock:
            if self._running.get(worker.name, 0) >= worker.max_concurrency:
                return None
            if repo and self._repo_busy:
                return None
            self._running[worker.name] = self._running.get(worker.name, 0) + 1
            if repo:
                self._repo_busy = True
            return Lease(worker.name, repo)

    def release(self, lease: Lease) -> None:
        with self._lock:
            self._running[lease.worker] -= 1
            if self._running[lease.worker] <= 0:
                del self._running[lease.worker]
            if lease.repo:
                self._repo_busy = False

    def running(self, worker_name: str) -> int:
        with self._lock:
            return self._running.get(worker_name, 0)

    @property
    def idle(self) -> bool:
        with self._lock:
            return not self._running and not self._repo_busy


def pick(eligible: Iterable[str], choose_worker: Callable[[str], Worker | None], slots: Slots,
         role: str = "builder") -> tuple[str, Worker, Lease] | None:
    """The first eligible card (in `yolo next` order: critical path first) with room on its worker
    and, if it needs it, on the repo. None if nothing fits right now."""
    for card_id in eligible:
        worker = choose_worker(card_id)
        if worker is None:
            continue
        lease = slots.try_acquire(worker, uses_repo(card_id, role))
        if lease is not None:
            return card_id, worker, lease
    return None


def submit(pool: ThreadPoolExecutor, slots: Slots, lease: Lease, fn: Callable, *args, **kwargs) -> Future:
    """Runs fn (execute_card) in the pool with the lease's slot, and always gives the slot back --
    on success, failure, timeout or an exception."""
    def job():
        try:
            return fn(*args, slot=lease.slot, **kwargs)
        finally:
            slots.release(lease)
    return pool.submit(job)
