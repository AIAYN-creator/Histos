"""hostqueue (cod-host-queue): when a card may run. A fake adapter that waits on a threading.Event:
no processes, no real time."""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import run

from histos import events, execution, hostqueue
from histos.execution import Outcome, Run
from histos.hostqueue import Slots, pick, submit, uses_repo
from histos.workers import Worker


def worker(name, host, conc=1):
    return Worker(name=name, type="fake", command=("x",), models=("M",), max_concurrency=conc,
                  timeout_sec=60, host=host, token_source={"kind": "claude-code"})


class Gate:
    """An adapter that holds every run until released, and counts how many run at once."""

    def __init__(self, result=None, raises=None):
        self.go = threading.Event()
        self.lock = threading.Lock()
        self.now, self.peak, self.started = 0, 0, threading.Semaphore(0)
        self.result = result or Run(Outcome.SUCCESS, "ok", 1.0, stats={"tokens_per_sec": 42.0})
        self.raises = raises

    def run(self, w, prompt, cwd):
        with self.lock:
            self.now += 1
            self.peak = max(self.peak, self.now)
        self.started.release()
        self.go.wait(5)
        with self.lock:
            self.now -= 1
        if self.raises:
            raise self.raises
        return self.result


def test_card_types_and_roles_decide_the_repo_slot():
    assert uses_repo("cod-a") and uses_repo("pru-a") and uses_repo("rel-v1")
    assert not uses_repo("dec-a") and not uses_repo("doc-a")
    assert not uses_repo("cod-a", role="reviewer")


def test_two_workers_on_two_hosts_run_one_each_never_two_on_one():
    slots = Slots()
    a, b = worker("a", "laptop"), worker("b", "desktop")
    assert slots.try_acquire(a, False) and slots.try_acquire(b, False)
    assert slots.try_acquire(a, False) is None and slots.try_acquire(b, False) is None


def test_two_workers_on_the_same_host_run_side_by_side():
    slots = Slots()
    assert slots.try_acquire(worker("claude", "laptop"), False)
    assert slots.try_acquire(worker("gemini", "laptop"), False)


def test_max_concurrency_two_takes_two_then_waits():
    slots, w = Slots(), worker("big", "desktop", conc=2)
    first, second = slots.try_acquire(w, False), slots.try_acquire(w, False)
    assert first and second and slots.try_acquire(w, False) is None
    slots.release(first)
    assert slots.try_acquire(w, False)


def test_one_repo_card_at_a_time_but_decisions_and_reviews_go_through():
    slots = Slots()
    a, b = worker("a", "laptop"), worker("b", "laptop")
    choose = {"cod-x": a, "cod-y": b, "dec-z": b}.get
    first = pick(["cod-x"], choose, slots)
    assert first[0] == "cod-x" and first[2].slot == "repo"
    second = pick(["cod-y", "dec-z"], choose, slots)  # cod-y waits for the repo; dec-z doesn't
    assert second[0] == "dec-z" and second[2].slot == "free"
    slots.release(second[2])
    assert pick(["cod-y"], choose, slots, role="reviewer")[0] == "cod-y"  # a review only reads


def test_pick_skips_cards_without_worker_and_returns_none_when_full():
    slots, a = Slots(), worker("a", "laptop")
    assert pick(["cod-x", "dec-y"], {"dec-y": a}.get, slots)[0] == "dec-y"
    assert pick(["dec-w"], {"dec-w": a}.get, slots) is None


@pytest.fixture
def vault(initialized_vault, monkeypatch):
    for c in ("cod-a", "cod-b", "dec-c"):
        run(monkeypatch, initialized_vault, "add-card", c, "--title", c)
    return initialized_vault


def test_real_runs_respect_the_slots_and_record_host_slot_and_speed(vault):
    gate, slots = Gate(), Slots()
    laptop, desktop = worker("a", "laptop"), worker("b", "desktop")
    choose = {"cod-a": laptop, "cod-b": desktop, "dec-c": desktop}.get
    futures = []
    with ThreadPoolExecutor(4) as pool:
        pending = ["cod-a", "cod-b", "dec-c"]
        while (picked := pick(pending, choose, slots)) is not None:
            card, w, lease = picked
            pending.remove(card)
            futures.append(submit(pool, slots, lease, execution.execute_card, vault, card, "builder", w, "p",
                                  vault, identity="b1", adapters={"fake": gate}))
        assert pending == ["cod-b"]  # cod-b waits for the repo; dec-c went to the desktop
        for _ in futures:
            gate.started.acquire(timeout=5)
        gate.go.set()
        results = [f.result(timeout=5) for f in futures]
    assert all(r.outcome is Outcome.SUCCESS for r in results)
    assert slots.idle
    finished = {e["card"]: e["data"] for e in events.read(vault) if e["event"] == "worker_finished"}
    assert set(finished) == {"cod-a", "dec-c"}
    assert finished["cod-a"]["host"] == "laptop" and finished["cod-a"]["slot"] == "repo"
    assert finished["cod-a"]["tokens_per_sec"] == 42.0


def test_parallel_runs_on_two_hosts(vault):
    gate, slots = Gate(), Slots()
    laptop, desktop = worker("a", "laptop"), worker("b", "desktop")
    choose = {"cod-a": laptop, "dec-c": desktop}.get
    with ThreadPoolExecutor(4) as pool:
        futures = []
        for card in ("cod-a", "dec-c"):
            c, w, lease = pick([card], choose, slots)
            futures.append(submit(pool, slots, lease, execution.execute_card, vault, c, "builder", w, "p",
                                  vault, identity="b1", adapters={"fake": gate}))
        for _ in futures:
            assert gate.started.acquire(timeout=5)
        assert gate.peak == 2  # one on each host, at the same time
        gate.go.set()
        [f.result(timeout=5) for f in futures]
    assert slots.idle
    finished = {e["card"]: e["data"] for e in events.read(vault) if e["event"] == "worker_finished"}
    assert finished["cod-a"]["host"] == "laptop" and finished["dec-c"]["host"] == "desktop"
    assert finished["dec-c"]["slot"] == "free"


@pytest.mark.parametrize("gate", [Gate(Run(Outcome.TIMEOUT, "", 60.0, "ran past 60 s")),
                                  Gate(raises=RuntimeError("boom"))])
def test_slots_come_back_after_failures_and_timeouts(vault, gate):
    slots, w = Slots(), worker("a", "laptop")
    gate.go.set()
    with ThreadPoolExecutor(1) as pool:
        c, w, lease = pick(["cod-a"], {"cod-a": w}.get, slots)
        result = submit(pool, slots, lease, execution.execute_card, vault, c, "builder", w, "p", vault,
                        identity="b1", adapters={"fake": gate}).result(timeout=5)
    assert result.outcome in (Outcome.TIMEOUT, Outcome.FAILED)
    assert slots.idle


def test_the_slot_comes_back_even_if_the_call_itself_raises():
    slots, w = Slots(), worker("a", "laptop")
    lease = slots.try_acquire(w, True)

    def broken(**kw):
        raise ValueError("caller bug")

    with ThreadPoolExecutor(1) as pool:
        with pytest.raises(ValueError):
            submit(pool, slots, lease, broken).result(timeout=5)
    assert slots.idle and hostqueue.Slots().idle
