"""execute_card (cod-execute-card): the only door to a worker. A fake adapter in memory, no
processes; a temporary git repo for the git check."""
import ast
import subprocess
from pathlib import Path

import pytest
from conftest import run

from histos import events, execution, gitops
from histos.errors import HistosError
from histos.execution import Outcome, Run
from histos.workers import Worker

WORKER = Worker(name="fake", type="fake", command=("fake",), models=("Opus 5.5",), max_concurrency=1,
                timeout_sec=60, host="laptop", token_source={"kind": "claude-code"})


class Fake:
    def __init__(self, result=None, raises=None, action=None):
        self.result, self.raises, self.action, self.prompts = result, raises, action, []

    def run(self, worker, prompt, cwd):
        self.prompts.append(prompt)
        if self.action:
            self.action(cwd)
        if self.raises:
            raise self.raises
        return self.result


@pytest.fixture
def vault(initialized_vault, monkeypatch):
    run(monkeypatch, initialized_vault, "add-card", "cod-a", "--title", "A")
    return initialized_vault


def go(vault, adapter, role="builder", **kw):
    return execution.execute_card(vault, "cod-a", role, WORKER, "SECRET PROMPT TEXT", vault,
                                  identity="b1", adapters={"fake": adapter}, **kw)


def worker_events(vault):
    return [e for e in events.read(vault) if e["event"].startswith("worker_")]


@pytest.mark.parametrize("result", [
    Run(Outcome.SUCCESS, "## Output\nok", 1.5),
    Run(Outcome.FAILED, "", 0.2, "exit code 1"),
    Run(Outcome.TIMEOUT, "", 60.0, "ran past 60 s"),
])
def test_it_returns_each_outcome(vault, result):
    got = go(vault, Fake(result))
    assert got.outcome is result.outcome and got.output == result.output and got.detail == result.detail


def test_it_records_start_and_finish_without_the_prompt(vault):
    go(vault, Fake(Run(Outcome.SUCCESS, "out", 2.0)), role="reviewer")
    started, finished = worker_events(vault)
    assert started["event"] == "worker_started" and finished["event"] == "worker_finished"
    assert started["card"] == finished["card"] == "cod-a"
    assert started["data"]["worker"] == "fake" and started["data"]["role"] == "reviewer"
    assert started["data"]["identity"] == "b1" and started["data"]["host"] == "laptop"
    assert finished["data"]["outcome"] == "success" and finished["data"]["seconds"] == 2.0
    assert "SECRET" not in (Path(vault) / ".histos" / "events.jsonl").read_text(encoding="utf-8")
    assert started["data"]["prompt"]["words"] == 3


def test_a_type_without_adapter_fails_without_raising(vault):
    got = execution.execute_card(vault, "cod-a", "builder", WORKER, "p", vault, identity="b1", adapters={})
    assert got.outcome is Outcome.FAILED and "no adapter" in got.detail


def test_an_adapter_that_crashes_is_a_failed_run(vault):
    got = go(vault, Fake(raises=RuntimeError("boom")))
    assert got.outcome is Outcome.FAILED and "boom" in got.detail
    assert worker_events(vault)[-1]["data"]["outcome"] == "failed"


def test_an_adapter_that_returns_garbage_is_a_failed_run(vault):
    assert go(vault, Fake("not a run")).outcome is Outcome.FAILED


def test_caller_mistakes_raise(vault):
    with pytest.raises(HistosError, match="role"):
        go(vault, Fake(Run(Outcome.SUCCESS)), role="boss")
    with pytest.raises(HistosError, match="doesn't exist"):
        execution.execute_card(vault, "nope", "builder", WORKER, "p", vault, identity="b1",
                               adapters={"fake": Fake(Run(Outcome.SUCCESS))})


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout


def test_a_builder_that_commits_fails(vault, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "h@example.com")
    git(repo, "config", "user.name", "H")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "r").write_text("r", encoding="utf-8")
    git(repo, "add", "r")
    git(repo, "commit", "-q", "-m", "init")
    gitops.ensure_session_branch(repo, "yolo", "main")
    snap = gitops.start_card(repo, "yolo", "cod-a")

    def commit(cwd):
        (cwd / "x").write_text("x", encoding="utf-8")
        git(cwd, "add", "x")
        git(cwd, "commit", "-q", "-m", "worker")

    got = execution.execute_card(vault, "cod-a", "builder", WORKER, "p", repo, identity="b1",
                                 adapters={"fake": Fake(Run(Outcome.SUCCESS, "ok"), action=commit)}, snapshot=snap)
    assert got.outcome is Outcome.FAILED and "touched git" in got.detail

    snap = gitops.Snapshot(branch=gitops.current_branch(repo), head=gitops.head(repo))
    got = execution.execute_card(vault, "cod-a", "builder", WORKER, "p", repo, identity="b1",
                                 adapters={"fake": Fake(Run(Outcome.SUCCESS, "ok"),
                                                        action=lambda c: (c / "y").write_text("y"))}, snapshot=snap)
    assert got.outcome is Outcome.SUCCESS  # writing files is what a builder is for


def test_the_door_imports_no_concrete_adapter():
    tree = ast.parse(Path(execution.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {node.module or ""} | {a.name for a in node.names}
    assert not imported & {"subprocess", "urllib", "urllib.request", "http", "http.client", "cli_adapter",
                           "http_adapter", "adapters"}
