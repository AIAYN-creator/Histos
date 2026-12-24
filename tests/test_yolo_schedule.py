"""`yolo start --at`: a session for later. Until then there is none."""
import subprocess
import sys
from datetime import timedelta

import pytest
from conftest import run
from test_yolo_commands import git, repo, start, vault  # noqa: F401 -- fixtures
from test_yolo_run import Fake, archived, colors, env  # noqa: F401 -- fixtures
from test_yolo_until import clock  # noqa: F401 -- fixture

from histos import canvas, config, lock, notify, pauses, yolo, yolo_schedule
from histos.commands import yolo as yolo_cmd


@pytest.fixture
def sleep(monkeypatch, clock):  # noqa: F811
    """Each wait moves the clock forward; `during` runs once, in the middle of it."""
    class Sleep:
        step = timedelta(minutes=10)
        during = None

        def __call__(self, seconds):
            clock.time += self.step
            if self.during:
                once, self.during = self.during, None
                once()
    s = Sleep()
    monkeypatch.setattr(yolo_schedule, "SLEEP", s)
    return s


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(notify, "_dispatch_os", lambda title, message: calls.append(message) or True)
    return calls


def output(monkeypatch, vault, capsys, *argv):  # noqa: F811
    capsys.readouterr()
    code = run(monkeypatch, vault, *argv)
    said = capsys.readouterr()
    return code, said.out, said.err


def test_nothing_exists_until_the_time_and_then_it_starts(vault, repo, monkeypatch, capsys, clock, sleep):  # noqa: F811
    seen = {}

    def meanwhile():
        seen["session"], seen["branch"] = yolo.load(vault), git(repo, "branch", "--show-current")
        seen["status"] = output(monkeypatch, vault, capsys, "yolo", "status")
        seen["review"] = output(monkeypatch, vault, capsys, "yolo", "review", "cod-a", "--reviewer", "r1", "--approve")
        seen["again"] = output(monkeypatch, vault, capsys, "yolo", "start", "--repo", str(repo), "--budget-tokens", "1",
                               "--orchestrator", "o", "--builder", "b", "--reviewer", "r")
        (repo / "new.txt").write_text("x", encoding="utf-8")
        git(repo, "add", "new.txt")
        git(repo, "commit", "-q", "-m", "meanwhile")
    sleep.during = meanwhile
    assert start(monkeypatch, vault, repo, "--at", clock.in_(hours=1)) == 0
    assert seen["session"] is None and seen["branch"] == "main"
    assert "scheduled for" in seen["status"][1]
    assert seen["review"][0] == 1 and "no yolo session" in seen["review"][2]
    assert seen["again"][0] == 1 and "already scheduled" in seen["again"][2]
    state = yolo.load(vault).state
    assert state["status"] == "running" and state["base_commit"] == git(repo, "rev-parse", "main")  # that moment's HEAD
    assert yolo_schedule.load(vault) is None


def test_with_run_it_goes_on_with_the_loop(env, monkeypatch, clock, sleep):  # noqa: F811
    vault, repo, usage = env  # noqa: F811
    monkeypatch.setattr("histos.execution.ADAPTERS", {"cli-headless": Fake(usage)})
    assert run(monkeypatch, vault, "yolo", "start", "--run", "--repo", str(repo), "--budget-tokens", "1000000",
               "--at", clock.in_(hours=1)) == 0
    assert set(colors(vault).values()) == {canvas.APPROVED} and archived(vault)["stop_reason"] == "backlog_empty"


def test_an_agent_cannot_schedule(vault, repo, monkeypatch, clock, sleep):  # noqa: F811
    monkeypatch.setattr(yolo_cmd, "CONFIRM", yolo_cmd._confirm)  # pytest's stdin isn't a terminal
    assert start(monkeypatch, vault, repo, "--at", clock.in_(hours=1)) == 1
    assert yolo_schedule.load(vault) is None and yolo.load(vault) is None


def test_until_counts_from_the_scheduled_start(vault, repo, monkeypatch, clock, sleep):  # noqa: F811
    begins = clock.time + timedelta(hours=2)
    until = (clock.time + timedelta(hours=1)).strftime("%H:%M")  # sooner than the start: it's tomorrow's
    start(monkeypatch, vault, repo, "--at", begins.strftime("%Y-%m-%d %H:%M"), "--until", until)
    from histos import events
    assert events.parse_ts(yolo.load(vault).state["until"]) > begins


@pytest.mark.parametrize("cancel", ["stop", "ctrl-c"])
def test_cancelling(vault, repo, monkeypatch, capsys, clock, sleep, cancel):  # noqa: F811
    def stop():
        if cancel == "ctrl-c":
            raise KeyboardInterrupt
        assert run(monkeypatch, vault, "yolo", "stop") == 0
    sleep.during = stop
    assert start(monkeypatch, vault, repo, "--at", clock.in_(hours=1)) == 1
    assert yolo.load(vault) is None and yolo_schedule.load(vault) is None
    assert git(repo, "branch", "--show-current") == "main"
    assert output(monkeypatch, vault, capsys, "yolo", "status")[1].startswith("no yolo session")


def test_a_dirty_repository_at_the_time(vault, repo, monkeypatch, capsys, clock, sleep, sent):  # noqa: F811
    sleep.during = lambda: (repo / "dirty").write_text("x", encoding="utf-8")
    assert start(monkeypatch, vault, repo, "--at", clock.in_(hours=1)) == 1
    assert yolo.load(vault) is None and len(sent) == 1 and "uncommitted" in sent[0]
    assert "didn't happen" in output(monkeypatch, vault, capsys, "yolo", "status")[1]
    (repo / "dirty").unlink()
    assert start(monkeypatch, vault, repo) == 0  # a failed one doesn't get in the way
    assert yolo_schedule.load(vault) is None


@pytest.mark.parametrize("late, starts", [(10, True), (60, False)])
def test_waking_up_late(vault, repo, monkeypatch, clock, sleep, sent, late, starts):  # noqa: F811
    sleep.step = timedelta(minutes=5 + late)
    code = start(monkeypatch, vault, repo, "--at", clock.in_(minutes=5))
    assert (code == 0, yolo.load(vault) is not None, len(sent)) == (starts, starts, 0 if starts else 1)


def test_a_pause_does_not_stop_it_and_goes_on(vault, repo, monkeypatch, clock, sleep):  # noqa: F811
    run(monkeypatch, vault, "pause")
    assert start(monkeypatch, vault, repo) == 1  # a normal start does refuse
    assert start(monkeypatch, vault, repo, "--at", clock.in_(hours=1)) == 0
    assert pauses.current() is not None


def test_the_waiting_process_is_gone(vault, repo, monkeypatch, capsys, clock):  # noqa: F811
    yolo_schedule._save(vault, {"id": "x", "status": "waiting", "at": clock.time.isoformat(), "branch": "yolo"})
    assert "nothing will start" in output(monkeypatch, vault, capsys, "yolo", "status")[1]
    assert output(monkeypatch, vault, capsys, "yolo", "wait-start")[0] == 1
    assert start(monkeypatch, vault, repo) == 0


def test_closing_the_terminal_is_noticed(vault, clock):  # noqa: F811
    """A real process that waits, killed: the system releases its lock."""
    code = ("import sys, time; from pathlib import Path; from histos import yolo_schedule as y, yolo_time as t\n"
            "with y.held(Path(sys.argv[1]), t.now(), 'yolo'): print('held', flush=True); time.sleep(60)")
    proc = subprocess.Popen([sys.executable, "-c", code, str(vault)], stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "held"
        assert yolo_schedule.waiting(vault)["pid"] == proc.pid
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()
    assert yolo_schedule.waiting(vault) is None and "nothing will start" in yolo_schedule.describe(vault)


def test_wait_start(vault, repo, monkeypatch, capsys, clock, sleep):  # noqa: F811
    code, _, err = output(monkeypatch, vault, capsys, "yolo", "wait-start")
    assert code == 1 and "no yolo start is scheduled" in err

    yolo_schedule._save(vault, {"id": "x", "status": "waiting", "at": clock.time.isoformat(), "branch": "yolo"})
    held = vault / ".histos" / yolo_schedule.LOCK_FILENAME
    with lock.file_lock(held, "test"):  # someone waits
        def begins():
            state = yolo_cmd._open(vault, *plan)
            assert state["status"] == "running"
        from histos.cli import build_parser
        args = build_parser().parse_args(["yolo", "start", "--repo", str(repo), "--budget-tokens", "9",
                                          "--orchestrator", "o1", "--builder", "b1", "--reviewer", "r1"])
        plan = (args, yolo_cmd._prepare(vault, args, clock.time), ())
        sleep.during = begins
        code, out, _ = output(monkeypatch, vault, capsys, "yolo", "wait-start")
        assert code == 0 and yolo.load(vault).session_id in out
        run(monkeypatch, vault, "yolo", "stop", "--finish")
        sleep.during = lambda: yolo_schedule.clear(vault)
        assert output(monkeypatch, vault, capsys, "yolo", "wait-start")[0] == 1  # cancelled


def test_loosening_human_only_while_it_waits_has_no_effect(vault, repo, monkeypatch, clock, sleep):  # noqa: F811
    path = config.config_path(vault)
    before = path.read_text(encoding="utf-8")
    path.write_text(before + '\nhuman_only: ["dec-*"]\n', encoding="utf-8")
    sleep.during = lambda: path.write_text(before, encoding="utf-8")
    start(monkeypatch, vault, repo, "--at", clock.in_(hours=1))
    assert yolo.load(vault).state["human_only"] == ["dec-*"]


@pytest.mark.parametrize("when", ["2020-01-01 10:00", "tonight"])
def test_a_time_that_is_not_ahead(vault, repo, monkeypatch, capsys, when):  # noqa: F811
    assert start(monkeypatch, vault, repo, "--at", when) == 1
    assert "--at" in capsys.readouterr().err
