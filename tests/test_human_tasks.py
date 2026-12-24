"""histos done: a task the human did themselves (cod-tareas-humanas)."""
import json
import sys

import pytest
from conftest import run
from test_unassign_unlink import approve, colors

from histos import canvas, critical, events, frontmatter, history, human_tasks, metrics, operations, tokens, undo
from histos.commands import tasks
from histos.errors import HistosError


@pytest.fixture
def vault(initialized_vault, monkeypatch):
    """A lab task, and a write-up that depends on it."""
    monkeypatch.setattr(tasks, "CONFIRM", lambda card_id: True)
    v = initialized_vault
    run(monkeypatch, v, "add-card", "lab-column", "--title", "Run the column", "--done-when", "Fractions weighed")
    run(monkeypatch, v, "add-card", "doc-yield", "--title", "Yield", "--depends-on", "lab-column", "--authorized")
    return v


def last(v, name):
    return next(e for e in reversed(events.read(v)) if e["event"] == name)


def test_a_lab_task_from_start_to_finish(vault, monkeypatch, capsys):
    v = vault
    assert colors(v)["doc-yield"] == canvas.BLOCKED
    run(monkeypatch, v, "assign", "lab-column", "--by", "human")
    capsys.readouterr()
    run(monkeypatch, v, "status")
    line = next(x for x in capsys.readouterr().out.splitlines() if "lab-column" in x)
    assert "human no data" in line and "unclassified" not in line and "agent" not in line

    assert run(monkeypatch, v, "done", "lab-column", "--note", "Fractions 12-18, 340 mg", "--hours", "2.5") == 0
    out = capsys.readouterr().out
    assert "Run the column" in out and "Fractions weighed" in out and "340 mg" in out and "2.5" in out
    assert colors(v) == {"lab-column": canvas.APPROVED, "doc-yield": canvas.BACKLOG}
    meta, body = frontmatter.read(v / "content" / "lab-column.md")
    assert meta["approved_by"] == "human" and meta["human_hours"] == 2.5
    assert "## Done (" in body and body.rstrip().endswith("340 mg")
    e = last(v, "done")
    assert e["actor"] == "human" and e["data"] == {"note": "Fractions 12-18, 340 mg", "hours": 2.5}
    assert not (v / "proposals" / "lab-column.md").exists()
    assert run(monkeypatch, v, "validate") == 0

    # the next task of the human's has that time to go by; the agents' estimates don't move
    run(monkeypatch, v, "add-card", "lab-tlc", "--title", "TLC")
    run(monkeypatch, v, "assign", "lab-tlc", "--by", "human")
    capsys.readouterr()
    run(monkeypatch, v, "status")
    assert "human ~2.5 h" in next(x for x in capsys.readouterr().out.splitlines() if "lab-tlc" in x)
    run(monkeypatch, v, "estimate", "--coverage")
    assert "Human tasks closed: 1 (median 2.50 h, from 1)" in capsys.readouterr().out
    assert history.samples() == []
    run(monkeypatch, v, "report")
    text = (v / "REPORT.md").read_text(encoding="utf-8")
    assert "### Human Tasks" in text and "| lab-column | " in text and "| 2.50 h |" in text


def test_without_hours_there_is_no_data(vault, monkeypatch, capsys):
    run(monkeypatch, vault, "assign", "lab-column", "--by", "human")
    assert run(monkeypatch, vault, "done", "lab-column") == 0
    meta, body = frontmatter.read(vault / "content" / "lab-column.md")
    assert "human_hours" not in meta and "## Done" not in body
    [task] = history.human_tasks(vault)
    assert task.hours is None and history.human_median() is None
    assert "no data" in capsys.readouterr().out


@pytest.mark.parametrize("hours", ["0", "-1", "nan", "inf"])
def test_impossible_hours(vault, monkeypatch, capsys, hours):
    run(monkeypatch, vault, "assign", "lab-column", "--by", "human")
    assert run(monkeypatch, vault, "done", "lab-column", f"--hours={hours}") == 1
    assert colors(vault)["lab-column"] == canvas.IN_PROGRESS


# ---- only the human ----

def test_an_agent_cannot_close_a_card_by_assigning_it_to_the_human(vault, monkeypatch, capsys):
    monkeypatch.setattr(tasks, "CONFIRM", tasks._confirm)  # pytest's stdin isn't a terminal
    run(monkeypatch, vault, "assign", "lab-column", "--by", "human")
    assert run(monkeypatch, vault, "done", "lab-column") == 1
    assert "interactive terminal" in capsys.readouterr().err
    assert colors(vault)["lab-column"] == canvas.IN_PROGRESS


@pytest.mark.parametrize("typed, code", [("lab-colum", 1), ("", 1), ("lab-column", 0)])
def test_the_name_has_to_be_typed(vault, monkeypatch, typed, code):
    monkeypatch.setattr(tasks, "CONFIRM", tasks._confirm)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt: typed)
    run(monkeypatch, vault, "assign", "lab-column", "--by", "human")
    assert run(monkeypatch, vault, "done", "lab-column") == code


# ---- what it refuses ----

def refused(monkeypatch, v, capsys, card="lab-column"):
    before = colors(v)
    capsys.readouterr()
    assert run(monkeypatch, v, "done", card) == 1
    assert colors(v) == before
    return capsys.readouterr().err


def test_an_agents_card(vault, monkeypatch, capsys):
    assert "isn't assigned to you" in refused(monkeypatch, vault, capsys)  # Backlog
    run(monkeypatch, vault, "assign", "lab-column", "--worker", "parent")
    assert "--by human" in refused(monkeypatch, vault, capsys)


def test_a_blocked_approved_or_missing_card(vault, monkeypatch, capsys, tmp_path):
    assert "Blocked" in refused(monkeypatch, vault, capsys, "doc-yield")
    assert "doesn't exist" in refused(monkeypatch, vault, capsys, "nope")
    approve(monkeypatch, vault, "lab-column", tmp_path)
    assert "already Approved" in refused(monkeypatch, vault, capsys)


def test_a_card_an_agent_has_worked(vault, monkeypatch, capsys, tmp_path):
    draft = tmp_path.parent / f"{tmp_path.name}-draft.md"
    draft.write_text("TODO\n", encoding="utf-8")
    run(monkeypatch, vault, "assign", "lab-column", "--worker", "parent")
    run(monkeypatch, vault, "propose", "lab-column", "--file", str(draft))  # fails the evals
    run(monkeypatch, vault, "assign", "lab-column", "--by", "human", "--takeover")
    assert "an agent has worked" in refused(monkeypatch, vault, capsys)
    draft.write_text("# A\n\nA real draft with enough words.\n", encoding="utf-8")
    run(monkeypatch, vault, "propose", "lab-column", "--file", str(draft))
    assert "proposal waiting" in refused(monkeypatch, vault, capsys)
    run(monkeypatch, vault, "reject", "lab-column")  # a new cycle: that work is gone
    run(monkeypatch, vault, "assign", "lab-column", "--by", "human")
    assert run(monkeypatch, vault, "done", "lab-column") == 0


def test_content_edited_by_hand(vault, monkeypatch, capsys):
    run(monkeypatch, vault, "assign", "lab-column", "--by", "human")
    path = vault / "content" / "lab-column.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nsneaked in\n", encoding="utf-8")
    assert "accept-edit" in refused(monkeypatch, vault, capsys)
    run(monkeypatch, vault, "accept-edit", "lab-column")
    assert run(monkeypatch, vault, "done", "lab-column") == 0


def test_during_yolo(vault, monkeypatch, capsys):
    run(monkeypatch, vault, "assign", "lab-column", "--by", "human")
    monkeypatch.setattr(human_tasks.yolo, "active_session", lambda v: object())
    with pytest.raises(HistosError, match="yolo session is running"):
        human_tasks.done(vault, "lab-column")
    assert colors(vault)["lab-column"] == canvas.IN_PROGRESS


def test_it_cannot_be_undone(vault, monkeypatch, capsys):
    run(monkeypatch, vault, "assign", "lab-column", "--by", "human")
    assert undo.snapshot_path(vault).exists()
    run(monkeypatch, vault, "done", "lab-column")
    assert not undo.snapshot_path(vault).exists()
    assert run(monkeypatch, vault, "undo") == 1
    assert colors(vault)["lab-column"] == canvas.APPROVED


# ---- figures ----

def ev(ts, event, card, worker=None, transitions=(), **data):
    return {"v": 1, "ts": f"2026-12-01T{ts}:00.000Z", "event": event, "card": card, "actor": "agent", "worker": worker,
            "data": data, "transitions": [{"card": card, "from": a, "to": b} for a, b in transitions]}


HUMAN_LOG = [
    ev("08:00", "card_created", "lab", transitions=[(None, "Backlog")]),
    ev("08:00", "card_created", "cod", transitions=[(None, "Backlog")]),
    ev("09:00", "assigned", "cod", by="agent", transitions=[("Backlog", "In progress")]),
    ev("09:30", "assigned", "lab", by="human", transitions=[("Backlog", "In progress")]),
    ev("11:00", "done", "lab", hours=1.0, note=None, transitions=[("In progress", "Approved")]),
    ev("12:00", "proposed", "cod", transitions=[("In progress", "Proposal pending review")]),
    ev("12:30", "approved", "cod", transitions=[("Proposal pending review", "Approved")]),
]


def test_an_agents_session_at_the_same_time_charges_the_human_nothing():
    assert {w.card for w in tokens.extract_working_windows(HUMAN_LOG)} == {"cod"}
    taken = [ev("09:00", "assigned", "lab", worker="parent", by="agent", transitions=[("Backlog", "In progress")]),
             ev("10:00", "assigned", "lab", by="human", takeover=True)]
    [window] = tokens.extract_working_windows(taken)  # the agent's hour stays the agent's
    assert (window.end - window.start).total_seconds() == 3600


def test_a_human_task_does_not_cut_an_agents_time(initialized_vault):
    events.log_path(initialized_vault).write_text("".join(json.dumps(e) + "\n" for e in HUMAN_LOG), encoding="utf-8")
    [sample] = history.vault_samples(initialized_vault)
    assert sample.card == "cod" and sample.agent_hours == pytest.approx(3.0)
    assert [(t.card, t.hours) for t in history.human_tasks(initialized_vault)] == [("lab", 1.0)]


def test_report_figures_leave_human_tasks_out_of_the_agents_groups(vault, monkeypatch, tmp_path):
    run(monkeypatch, vault, "assign", "lab-column", "--by", "human")
    run(monkeypatch, vault, "done", "lab-column", "--hours", "2")
    m = metrics.from_vault(vault)
    assert m.approved_cards == 1 and m.by_tier == [] and m.accuracy.cards == []
    assert [t.card for t in m.human_tasks] == ["lab-column"]


def test_the_critical_path_uses_the_humans_usual_hours(vault, monkeypatch, tmp_path):
    approve(monkeypatch, vault, "lab-column", tmp_path)  # some agent history to weigh with
    for card, hours in (("lab-a", "2"), ("lab-b", "4")):
        run(monkeypatch, vault, "add-card", card, "--title", card)
        run(monkeypatch, vault, "assign", card, "--by", "human")
        run(monkeypatch, vault, "done", card, "--hours", hours)
    run(monkeypatch, vault, "add-card", "lab-c", "--title", "C")
    run(monkeypatch, vault, "assign", "lab-c", "--by", "human")
    weights, by_count = critical._weights(vault, canvas.load(vault), "active")
    assert weights["lab-c"] == 3.0 and by_count is False
    report = operations.coverage()
    assert report.open_cards == 1 and len(report.human) == 2  # doc-yield; lab-c isn't an agent's to estimate
