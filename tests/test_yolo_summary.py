"""`yolo status` after the session: the summary of what it did."""
import json

import pytest
from conftest import run

from histos import canvas, events, yolo, yolo_summary

T0, T1 = "2026-12-24T01:00:00+01:00", "2026-12-24T03:05:00+01:00"


def ev(event, ts, card=None, **data):
    return {"event": event, "ts": ts, "card": card, "data": data}


LOG = [
    ev("approved", "2026-12-23T23:59:00.000Z", "cod-before", approved_by="agent:r1"),
    ev("rejected", "2026-12-24T00:10:00.000Z", "cod-a", rejected_by="agent:r1"),
    ev("approved", "2026-12-24T00:20:00.000Z", "cod-a", approved_by="agent:r1"),
    ev("approved", "2026-12-24T00:25:00.000Z", "dec-b", approved_by="agent:r1"),
    ev("yolo_stopped", "2026-12-24T00:30:00.000Z", reason="budget"),
    ev("approved", "2026-12-24T00:40:00.000Z", "cod-mine", approved_by="human"),
    ev("yolo_resumed", "2026-12-24T01:30:00.000Z"),
    ev("yolo_stopped", "2026-12-24T02:05:00.000Z", reason="waiting_for_human"),
    ev("approved", "2026-12-24T08:00:00.000Z", "pru-c", approved_by="human"),
]


def session(**kw):
    return {"version": 1, "session_id": "20261224-010000-abc", "status": "finished", "branch": "yolo",
            "stop_reason": "waiting_for_human", "started_at": T0, "ended_at": T1, "started_by": "human",
            "roles": {"orchestrator": ["o1"], "builder": ["b1"], "reviewer": ["r1"]},
            "parked": [{"card": "pru-c", "reason": "human freeze"}],
            "left": [{"card": "pru-c", "why": "parked: human freeze"}, {"card": "cod-d", "why": "blocked by pru-c"}],
            "usage": {"tokens": 1234567, "usd": 0.0, "unpriced": True}, **kw}


def keep(vault, state):
    (vault / ".histos" / f"yolo-{state['session_id']}.json").write_text(json.dumps(state), encoding="utf-8")


def test_the_summary_counts_only_the_session(initialized_vault, monkeypatch):
    monkeypatch.setattr(events, "read", lambda v: LOG)
    s = yolo_summary.build(initialized_vault, session())
    assert s.approved == ["cod-a", "dec-b"] and s.approved_by_human == ["cod-mine"] and s.rejections == 1
    assert s.duration.total_seconds() == (30 + 35) * 60  # not the hour it was stopped


def test_status_shows_the_last_finished_session(initialized_vault, monkeypatch, capsys):
    keep(initialized_vault, session(session_id="20261223-010000-old", stop_reason="budget"))
    keep(initialized_vault, session())
    (initialized_vault / ".histos" / "yolo-20261225-broken.json").write_text("{", encoding="utf-8")
    monkeypatch.setattr(events, "read", lambda v: LOG)
    assert run(monkeypatch, initialized_vault, "yolo", "status") == 0
    out = capsys.readouterr().out
    for text in ("no yolo session running", "20261224-010000-abc", "waits for you", "1 h 05 min", "1,234,567",
                 "approved: 2 (cod-a, dec-b)", "rejections: 1", "pru-c: human freeze", "cod-d: blocked by pru-c",
                 "read them before merging: dec-b"):
        assert text in out, text
    assert "$" not in out  # no price: no made-up cost


def test_a_session_from_before_the_two_reasons_is_told_right():
    old = session(stop_reason="backlog_empty")
    del old["left"]
    assert "waits for you" in yolo_summary.reason_text(old)
    assert "no card is left to work on" in yolo_summary.reason_text({**old, "parked": []})


def test_without_any_session_it_says_so(initialized_vault, monkeypatch, capsys):
    assert run(monkeypatch, initialized_vault, "yolo", "status") == 0
    assert capsys.readouterr().out.strip() == "no yolo session"


@pytest.fixture
def running(initialized_vault, monkeypatch):
    run(monkeypatch, initialized_vault, "add-card", "cod-a", "--title", "A")
    state = session(status="running", stop_reason=None, started_at=yolo.now(), parked=[], repo=str(initialized_vault),
                    budget={"tokens": 1000})
    for key in ("ended_at", "left", "usage"):
        del state[key]
    yolo.save(initialized_vault, state)
    return initialized_vault


def test_a_stop_records_what_the_summary_needs(running, monkeypatch, capsys):
    assert run(monkeypatch, running, "yolo", "stop") == 0
    s = yolo.load(running).state
    assert s["usage"]["tokens"] == 0 and s["left"] == [{"card": "cod-a", "why": "backlog"}] and s["ended_at"]
    capsys.readouterr()
    run(monkeypatch, running, "yolo", "status")
    assert "why it stopped: stopped by hand" in capsys.readouterr().out


def test_closing_a_stopped_session_keeps_why_it_stopped(running, monkeypatch):
    s = yolo.load(running).state
    s.update(status="stopped", stop_reason="budget", ended_at=T1, usage={"tokens": 5})
    yolo.save(running, s)
    assert run(monkeypatch, running, "yolo", "stop", "--finish") == 0
    last = yolo_summary.last_finished(running)
    assert (last["status"], last["stop_reason"], last["ended_at"], last["usage"]) == ("finished", "budget", T1, {"tokens": 5})


def test_a_session_that_cant_be_measured_still_stops(running, monkeypatch):
    def broken(*a, **k):
        raise OSError("no transcripts")
    monkeypatch.setattr("histos.yolo_budget.measure", broken)
    data = canvas.load(running)
    canvas.find_card(data, "cod-a")["color"] = canvas.APPROVED
    canvas.save(running, data)
    monkeypatch.setattr("histos.yolo_ops.budget_level", lambda *a: "ok")
    assert run(monkeypatch, running, "yolo", "next", "--as", "o1") == 0
    last = yolo_summary.last_finished(running)
    assert last["stop_reason"] == "backlog_empty" and last["usage"] is None
