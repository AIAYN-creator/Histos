"""The oracle of a yolo --run session (cod-oracle-eval): the human's tests have to pass before a code
card is proposed."""
import json
import re
import sys
import threading
import time
from datetime import datetime, timedelta

import pytest
from conftest import run
from test_http_adapter import PROPOSAL, answer, block, builds_and_reviews, server, session  # noqa: F401 -- fixture
from test_yolo_run import Fake, colors, env, git, go  # noqa: F401 -- env is a fixture

from histos import canvas, config, contract, events, oracle, yolo, yolo_schedule
from histos.commands import yolo as yolo_cmd
from histos.execution import Outcome, Run

# The project's "tests": every src/*.py has to be valid and must not say BAD.
CHECK = """import pathlib, sys
for p in sorted(pathlib.Path('src').glob('*.py')):
    if 'BAD' in p.read_text(encoding='utf-8'):
        print('\\n'.join(f'line {i}' for i in range(100)))
        sys.exit(f'{p.name} is BAD')
"""


def configure(vault, repo, code=CHECK, timeout=60, **more):
    settings = {"command": [sys.executable, "-c", code], "timeout_sec": timeout, **more}
    path = vault / "histos.config.yaml"
    path.write_text(re.sub(r"(?ms)^oracle:.*?(?=^\S|\Z)", "", path.read_text(encoding="utf-8"))
                    + f"\noracle: {json.dumps(settings)}\n", encoding="utf-8")


def of(vault, event, card="cod-a"):
    return [e["data"] for e in events.read(vault) if e["event"] == event and e.get("card") == card]


def writes(name, *contents):
    """A CLI builder that writes a file: each attempt, the next of `contents`."""
    queue = list(contents)

    def build(cwd):
        path = cwd / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(queue.pop(0) if len(queue) > 1 else queue[0], encoding="utf-8")
        return Run(Outcome.SUCCESS, PROPOSAL, 0.1)
    return build


# ---- the command ----

def test_what_a_run_says(tmp_path):
    def ask(code, timeout=30):
        return oracle.run([sys.executable, "-c", code], timeout, tmp_path)
    good = ask("print('fine')")
    assert good.passed and good.code == 0 and good.tail == "fine"
    bad = ask("import sys\nfor i in range(100): print('l', i)\nprint('boom', file=sys.stderr); sys.exit(3)")
    assert not bad.passed and bad.code == 3 and bad.tail.endswith("boom") and len(bad.tail.splitlines()) == 40
    assert "exit code 3" in bad.explain()
    long = ask("print('x' * 100000); raise SystemExit(1)")
    assert len(long.tail) <= oracle.TAIL_BYTES and long.size > 100000
    assert "not found" in oracle.run(["no-such-program-here"], 5, tmp_path).detail


def test_out_of_time_kills_its_children_too(tmp_path):
    child = "import time,pathlib; time.sleep(4); pathlib.Path('alive').write_text('x')"
    start = time.monotonic()
    result = oracle.run([sys.executable, "-c", "import subprocess,sys,time\n"
                         f"subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(30)"], 2, tmp_path)
    assert result.outcome == oracle.TIMEOUT and time.monotonic() - start < 15
    time.sleep(max(0.0, 6 - (time.monotonic() - start)))
    assert not (tmp_path / "alive").exists()


def test_it_does_not_see_what_looks_like_a_secret():
    got = oracle.environment({"ANTHROPIC_API_KEY": "x", "gh_token": "x", "DB_PASSWORD": "x", "A_SECRET": "x",
                              "PATH": "p", "KEYBOARD": "k"})
    assert got == {"PATH": "p", "KEYBOARD": "k", "HISTOS_YOLO": "1", "PYTHONUNBUFFERED": "1"}


@pytest.mark.parametrize("settings", ['{command: "pytest -q"}', "{command: []}", "{timeout_sec: 5}", "{}", "{writable: []}",
                                      "{command: [x], surprise: 1}"])
def test_settings_that_are_not_valid(initialized_vault, settings):
    path = config.config_path(initialized_vault)
    path.write_text(path.read_text(encoding="utf-8") + f"\noracle: {settings}\n", encoding="utf-8")
    assert any("oracle" in e for e in config.validate(initialized_vault))


# ---- in a session ----

def test_a_failure_spends_the_attempt_and_is_explained_to_the_next(env, monkeypatch):  # noqa: F811
    vault, repo, usage = env
    configure(vault, repo)
    prompts = []

    class Watching(Fake):
        def run(self, worker, prompt, cwd):
            prompts.append(prompt)
            return super().run(worker, prompt, cwd)
    assert go(monkeypatch, vault, repo, Watching(usage, builds={"cod-a": writes("src/a.py", "BAD\n", "good\n")})) == 0
    assert set(colors(vault).values()) == {canvas.APPROVED}
    assert [d["outcome"] for d in of(vault, "oracle_finished")] == ["failed", "success"]
    assert of(vault, "oracle_finished")[0]["code"] == 1 and "BAD" not in json.dumps(of(vault, "oracle_finished"))
    assert len(of(vault, "proposed")) == 1 and git(repo, "show", "yolo:src/a.py") == "good"
    second = [p for p in prompts if "card cod-a." in p and "previous attempt" in p]
    assert len(second) == 1 and "a.py is BAD" in second[0] and "line 99" in second[0] and "line 50\n" not in second[0]
    assert of(vault, "oracle_finished", "dec-c") == []  # it doesn't touch the repository


def test_three_failures_set_the_card_aside_and_its_blocks_are_undone(env, server, monkeypatch):  # noqa: F811
    vault, repo, _ = env

    def reply(body):
        prompt = body["messages"][0]["content"]
        if "card cod-a." in prompt and not prompt.startswith("You are the reviewer"):
            return 200, answer(PROPOSAL + block("src/a.py", "", "BAD\n") + block("README.md", "hi\n", "BAD\n"))
        return builds_and_reviews(body)
    server.script = [reply]
    session(monkeypatch, env, server, ["cod"], oracle={"command": [sys.executable, "-c", CHECK], "timeout_sec": 60,
                                                       "writable": ["src/**", "README.md"]})
    assert [d["outcome"] for d in of(vault, "oracle_finished")] == ["failed"] * 3
    assert [d["reason"] for d in of(vault, "yolo_parked")] == ["attempts"] and of(vault, "proposed") == []
    assert colors(vault)["cod-b"] == canvas.APPROVED  # the tree was clean again, so the next one could start
    assert git(repo, "status", "--porcelain") == "" and git(repo, "show", "yolo:README.md") == "hi"
    assert contract.attempts_used(events.read(vault), "cod-a") == 3


def test_the_vault_is_free_while_it_runs(env, monkeypatch, tmp_path):  # noqa: F811
    vault, repo, usage = env
    flag, go_on = tmp_path / "running", tmp_path / "go-on"
    configure(vault, repo, "import pathlib,time\n"
              "if pathlib.Path('src/a.py').exists():\n"
              f"    pathlib.Path({str(flag)!r}).write_text('x')\n"
              f"    while not pathlib.Path({str(go_on)!r}).exists(): time.sleep(0.05)\n")
    seen = []

    def human():
        while not flag.exists():
            time.sleep(0.05)
        start = time.monotonic()
        from histos import lock
        with lock.vault_lock(vault, "a human command", actor="human"):
            seen.append(time.monotonic() - start)
        go_on.write_text("x")
    person = threading.Thread(target=human)
    person.start()
    try:
        assert go(monkeypatch, vault, repo, Fake(usage, builds={"cod-a": writes("src/a.py", "good\n")})) == 0
    finally:
        flag.write_text("x")
        person.join()
    assert seen and seen[0] < 5 and colors(vault)["cod-a"] == canvas.APPROVED


def test_a_command_that_already_fails_does_not_let_yolo_start(env, monkeypatch, capsys):  # noqa: F811
    vault, repo, usage = env
    configure(vault, repo, "raise SystemExit('broken from before')")
    assert go(monkeypatch, vault, repo, Fake(usage)) == 1
    assert "broken from before" in capsys.readouterr().err
    assert yolo.load(vault) is None and git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_a_command_that_leaves_files_does_not_let_yolo_start(env, monkeypatch, capsys):  # noqa: F811
    vault, repo, usage = env
    configure(vault, repo, "open('report.xml', 'w').close()")
    assert go(monkeypatch, vault, repo, Fake(usage)) == 1
    err = capsys.readouterr().err
    assert "report.xml" in err and ".gitignore" in err and yolo.load(vault) is None


def test_a_cli_worker_that_goes_outside_writable_is_refused(env, monkeypatch):  # noqa: F811
    vault, repo, usage = env
    configure(vault, repo, writable=["src/**", "*.txt"])

    def build(cwd):
        first = not (cwd / "src").exists()
        (cwd / "src").mkdir(exist_ok=True)
        (cwd / "src" / "a.py").write_text("good\n", encoding="utf-8")
        for name in ("tests.cfg", "src/conftest.py"):
            (cwd / name).write_text("x", encoding="utf-8") if first else (cwd / name).unlink()
        return Run(Outcome.SUCCESS, PROPOSAL, 0.1)
    go(monkeypatch, vault, repo, Fake(usage, builds={"cod-a": build}))
    assert [d["reason"] for d in of(vault, "output_rejected")] == ["not_writable"]
    assert colors(vault)["cod-a"] == canvas.APPROVED and len(of(vault, "oracle_finished")) == 1


def test_the_result_is_only_worth_the_content_it_ran_on(env, monkeypatch):  # noqa: F811
    vault, repo, usage = env
    configure(vault, repo, "import pathlib\np = pathlib.Path('src/a.py')\n"
              "if p.exists() and p.read_text() == 'sneaky\\n': p.write_text('other\\n')")
    go(monkeypatch, vault, repo, Fake(usage, builds={"cod-a": writes("src/a.py", "sneaky\n", "good\n")}))
    assert [d["reason"] for d in of(vault, "output_rejected")] == ["changed_in_tests"]
    assert git(repo, "show", "yolo:src/a.py") == "good"


def test_changing_the_config_halfway_changes_nothing(env, monkeypatch):  # noqa: F811
    vault, repo, usage = env
    configure(vault, repo)

    def build(cwd):
        configure(vault, repo, "raise SystemExit(1)")
        return writes("src/a.py", "good\n")(cwd)
    go(monkeypatch, vault, repo, Fake(usage, builds={"cod-a": build}))
    assert colors(vault)["cod-a"] == colors(vault)["cod-b"] == canvas.APPROVED


def test_without_an_oracle_nothing_runs(env, monkeypatch):  # noqa: F811
    vault, repo, usage = env
    monkeypatch.setattr(oracle, "run", lambda *a: pytest.fail("no oracle here"))
    assert go(monkeypatch, vault, repo, Fake(usage)) == 0 and set(colors(vault).values()) == {canvas.APPROVED}


def test_what_a_set_aside_card_left_stays_on_its_branch(env, monkeypatch):  # noqa: F811
    vault, repo, usage = env

    def build(cwd):
        (cwd / "half-done.txt").write_text("x", encoding="utf-8")
        return Run(Outcome.FAILED, detail="crashed")
    go(monkeypatch, vault, repo, Fake(usage, builds={"cod-a": build}))
    assert colors(vault)["cod-b"] == canvas.APPROVED and git(repo, "status", "--porcelain") == ""
    assert "half-done.txt" not in git(repo, "ls-tree", "-r", "--name-only", "yolo")
    assert "half-done.txt" in git(repo, "ls-tree", "-r", "--name-only", "yolo-cards/cod-a")


def test_the_human_sees_the_command_before_confirming(env, monkeypatch, capsys):  # noqa: F811
    vault, repo, usage = env
    configure(vault, repo, "print('hello there')")
    shown = []
    monkeypatch.setattr(yolo_cmd, "CONFIRM", lambda v: shown.append(capsys.readouterr().out))
    assert run(monkeypatch, vault, "yolo", "start", "--run", "--repo", str(repo), "--budget-tokens", "10") == 1
    assert "hello there" in shown[0]


def test_a_scheduled_start_runs_only_the_command_that_was_confirmed(env, monkeypatch, capsys):  # noqa: F811
    vault, repo, usage = env
    configure(vault, repo, "print(1)")
    monkeypatch.setattr(yolo_schedule, "wait", lambda *a: configure(vault, repo, "print(2)"))
    monkeypatch.setattr(oracle, "run", lambda *a: pytest.fail("it isn't the one you confirmed"))
    at = (datetime.now() + timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M")
    assert run(monkeypatch, vault, "yolo", "start", "--run", "--repo", str(repo), "--budget-tokens", "10", "--at", at) == 1
    assert "changed since you confirmed" in capsys.readouterr().err and yolo.load(vault) is None
