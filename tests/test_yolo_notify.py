"""One desktop notification when a yolo session stops, with why."""
import pytest
from conftest import run

from histos import canvas, lock, notify, yolo, yolo_budget, yolo_ops, yolo_run


@pytest.fixture
def vault(initialized_vault, monkeypatch):
    run(monkeypatch, initialized_vault, "add-card", "cod-a", "--title", "A")
    yolo.save(initialized_vault, {
        "version": 1, "session_id": "s1", "status": "running", "started_at": yolo.now(), "started_by": "human",
        "branch": "yolo", "repo": str(initialized_vault), "budget": {"tokens": 1000}, "parked": [],
        "roles": {"orchestrator": ["o1"], "builder": ["b1"], "reviewer": ["r1"]}})
    return initialized_vault


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(notify, "_dispatch_os", lambda title, message: calls.append((title, message)) or True)
    return calls


def approve_all(vault):
    data = canvas.load(vault)
    for c in canvas.cards(data):
        c["color"] = canvas.APPROVED
    canvas.save(vault, data)


def next_(monkeypatch, vault):
    assert run(monkeypatch, vault, "yolo", "next", "--as", "o1") == 0


def test_finished_and_only_once(vault, monkeypatch, sent):
    next_(monkeypatch, vault)
    assert sent == []  # still running
    approve_all(vault)
    next_(monkeypatch, vault)
    assert len(sent) == 1
    title, message = sent[0]
    assert vault.name in title and message.startswith("Finished: no card is left to work on.") and "0 parked" in message


def test_waiting_for_the_human(vault, monkeypatch, sent):
    s = yolo.load(vault).state
    s["parked"] = [{"card": "cod-a", "reason": "x"}]
    yolo.save(vault, s)
    next_(monkeypatch, vault)
    assert len(sent) == 1 and "waits for you" in sent[0][1] and "1 parked" in sent[0][1]


def test_budget(vault, monkeypatch, sent):
    monkeypatch.setattr(yolo_ops, "budget_level", lambda *a: yolo_budget.EXHAUSTED)
    next_(monkeypatch, vault)
    next_(monkeypatch, vault)  # already stopped: says so, doesn't notify again
    assert len(sent) == 1 and "budget ran out" in sent[0][1]


def test_by_hand_and_closing_it_later(vault, monkeypatch, sent):
    run(monkeypatch, vault, "yolo", "stop")
    run(monkeypatch, vault, "yolo", "stop")
    run(monkeypatch, vault, "yolo", "stop", "--finish")
    assert len(sent) == 1 and "Stopped by hand" in sent[0][1]


def test_the_run_loop_stopping_by_the_branch_guard(vault, sent):
    runner = object.__new__(yolo_run.Runner)
    runner.vault = vault
    runner._stop_session("branch_guard")
    runner._stop_session("branch_guard")
    assert len(sent) == 1 and "branch guard" in sent[0][1]


def test_muted(vault, monkeypatch, sent):
    notify.set_muted(True)
    run(monkeypatch, vault, "yolo", "stop")
    assert sent == [] and yolo.load(vault).status == "stopped"


def test_a_failing_notification_changes_nothing(vault, monkeypatch):
    def broken(*a, **k):
        assert lock.read_holder(vault) is None  # never while holding the vault
        raise RuntimeError("no desktop")
    monkeypatch.setattr(notify, "notify", broken)
    approve_all(vault)
    next_(monkeypatch, vault)
    assert yolo.load(vault) is None  # finished and archived all the same
