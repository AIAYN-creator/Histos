"""`yolo start --until`: past that time no new card is handed out, and what's under way finishes."""
from datetime import datetime, timedelta, timezone

import pytest
from conftest import run
from test_human_only import next_action, propose
from test_yolo_commands import repo, start, vault  # noqa: F401 -- fixtures
from test_yolo_run import Fake, colors, env  # noqa: F401 -- fixtures

from histos import canvas, notify, yolo, yolo_budget, yolo_time
from histos.errors import HistosError
from histos.yolo_next import decide

TZ = timezone(timedelta(hours=1))


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=TZ)


@pytest.mark.parametrize("text, after, expected", [
    ("07:00", "2026-12-24 23:00", "2026-12-25 07:00"),
    ("07:00", "2026-12-24 06:00", "2026-12-24 07:00"),
    ("7:00", "2026-12-24 07:00", "2026-12-25 07:00"),                 # strictly after
    ("2026-12-26 01:30", "2026-12-24 06:00", "2026-12-26 01:30"),
])
def test_a_time_without_a_date_is_the_first_one_after(text, after, expected):
    assert yolo_time.parse(text, at(after), "--until", TZ) == at(expected)


def test_until_counts_from_the_start_of_the_session():
    """Typed at 06:00, `--at 23:30 --until 07:00` ends the next day, not an hour later."""
    begins = yolo_time.parse("23:30", at("2026-12-24 06:00"), "--at", TZ)
    assert yolo_time.parse("07:00", begins, "--until", TZ) == at("2026-12-25 07:00")


@pytest.mark.parametrize("text", ["25:00", "soon", "2026-12-26", "7", "2026-12-23 07:00"])
def test_refuses_what_it_cannot_read_and_the_past(text):
    with pytest.raises(HistosError, match="--until"):
        yolo_time.parse(text, at("2026-12-24 06:00"), "--until", TZ)


def test_the_wall_clock_wins_when_the_clocks_change():
    zone = pytest.importorskip("zoneinfo")
    try:
        madrid = zone.ZoneInfo("Europe/Madrid")
    except zone.ZoneInfoNotFoundError:
        pytest.skip("no time zone data here")
    found = yolo_time.parse("07:00", datetime(2027, 3, 27, 23, 0, tzinfo=madrid), "--until", madrid)
    assert (found.day, found.hour) == (28, 7)
    assert found.astimezone(timezone.utc).hour == 5  # already summer time


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        time = datetime.now().astimezone()

        def forward(self, **kw):
            self.time += timedelta(**kw)

        def in_(self, **kw):
            return (self.time + timedelta(**kw)).strftime("%Y-%m-%d %H:%M")
    c = Clock()
    monkeypatch.setattr(yolo_time, "now", lambda: c.time)
    return c


def test_without_run_what_is_under_way_finishes(vault, repo, monkeypatch, tmp_path, capsys, clock):  # noqa: F811
    assert start(monkeypatch, vault, repo, "--until", clock.in_(hours=2)) == 0
    assert "cards under way may run longer" in capsys.readouterr().out
    assert next_action(monkeypatch, vault, capsys, "b1").startswith("build ")
    propose(monkeypatch, vault, tmp_path, "cod-a")
    clock.forward(hours=3)
    run(monkeypatch, vault, "yolo", "status")
    assert "time limit reached" in capsys.readouterr().out
    assert next_action(monkeypatch, vault, capsys, "b2") == "wait"           # dec-b isn't handed out
    assert next_action(monkeypatch, vault, capsys, "r1") == "review cod-a"
    run(monkeypatch, vault, "yolo", "review", "cod-a", "--reviewer", "r1", "--reject", "--feedback", "a test")
    assert next_action(monkeypatch, vault, capsys, "r1") == "wait"           # it can't build: it waits
    assert next_action(monkeypatch, vault, capsys, "b1") == "build cod-a"    # the rejected card is fixed
    propose(monkeypatch, vault, tmp_path, "cod-a")
    run(monkeypatch, vault, "yolo", "review", "cod-a", "--reviewer", "r1", "--approve")

    sent = []
    monkeypatch.setattr(notify, "_dispatch_os", lambda title, message: sent.append(message) or True)
    assert next_action(monkeypatch, vault, capsys, "b1") == "stop deadline"
    assert yolo.load(vault).status == "stopped" and sent[0].startswith("Time limit reached.")
    run(monkeypatch, vault, "yolo", "status")
    assert "why it stopped: time limit reached" in capsys.readouterr().out


def test_resuming_after_the_limit_needs_a_decision(vault, repo, monkeypatch, capsys, clock):  # noqa: F811
    start(monkeypatch, vault, repo, "--until", clock.in_(hours=1))
    clock.forward(hours=2)
    assert next_action(monkeypatch, vault, capsys, "b1") == "stop deadline"
    assert run(monkeypatch, vault, "yolo", "resume") == 1
    assert "--no-until" in capsys.readouterr().err
    assert run(monkeypatch, vault, "yolo", "resume", "--until", clock.in_(hours=1)) == 0
    assert next_action(monkeypatch, vault, capsys, "b1").startswith("build ")
    clock.forward(hours=2)
    next_action(monkeypatch, vault, capsys, "b1")
    assert run(monkeypatch, vault, "yolo", "resume", "--no-until") == 0
    assert "until" not in yolo.load(vault).state
    assert next_action(monkeypatch, vault, capsys, "b1").startswith("build ")


def test_an_exhausted_budget_wins(vault, repo, monkeypatch, clock):  # noqa: F811
    start(monkeypatch, vault, repo, "--until", clock.in_(hours=1))
    clock.forward(hours=2)
    state = yolo.load(vault).state
    assert decide(vault, state, budget=yolo_budget.EXHAUSTED).reason == "budget"
    assert decide(vault, state).reason == "deadline"


def test_the_reserve_also_stops_without_run(vault, repo, monkeypatch):  # noqa: F811
    """It answered `wait` for ever: nothing under way, and no new cards to hand out."""
    start(monkeypatch, vault, repo)
    state = yolo.load(vault).state
    assert str(decide(vault, state, as_identity="b1", budget=yolo_budget.RESERVE)) == "stop budget"


def test_with_run_the_card_under_way_is_integrated(env, monkeypatch, clock):  # noqa: F811
    vault, repo, usage = env  # noqa: F811

    def late(cwd):
        clock.forward(hours=2)  # the limit passes while the first card is being built
    fake = Fake(usage, builds={"cod-a": late})
    run(monkeypatch, vault, "link", "cod-b", "--depends-on", "cod-a", "--authorized")
    run(monkeypatch, vault, "link", "dec-c", "--depends-on", "cod-a", "--authorized")
    monkeypatch.setattr("histos.execution.ADAPTERS", {"cli-headless": fake})
    assert run(monkeypatch, vault, "yolo", "start", "--run", "--repo", str(repo), "--budget-tokens", "1000000",
               "--until", clock.in_(hours=1)) == 0
    assert colors(vault) == {"cod-a": canvas.APPROVED, "cod-b": canvas.BACKLOG, "dec-c": canvas.BACKLOG}
    state = yolo.load(vault).state
    assert (state["status"], state["stop_reason"]) == ("stopped", "deadline") and state["cards"]["cod-a"]["commit"]
