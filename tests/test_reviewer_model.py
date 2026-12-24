"""`yolo start --reviewer-model`: who reviews, and what's recorded about it."""
import json

import pytest
from conftest import run
from test_human_only import propose
from test_yolo_commands import repo, start, vault  # noqa: F401 -- fixtures
from test_yolo_run import Fake, archived, env, go  # noqa: F401 -- fixtures

from histos import events, workers, yolo


class Spy(Fake):
    """Also keeps the command each run got."""

    def run(self, worker, prompt, cwd):
        result = super().run(worker, prompt, cwd)
        with self.lock:
            self.calls[-1] += (worker.command,)
        return result


def rewrite(change):
    path = workers.path()
    raw = json.loads(path.read_text(encoding="utf-8"))
    for w in raw["workers"]:
        change(w)
    path.write_text(json.dumps(raw), encoding="utf-8")


def two_models(w):
    if w["name"] == "claude":
        w.update(command=["x", "{model}"], models=["Opus 5.5", "Sonnet 5.5"],
                 model_ids={"Opus 5.5": "opus-id", "Sonnet 5.5": "sonnet-id"})


def decisions(vault):  # noqa: F811
    return [e["data"] for e in events.read(vault) if e["event"] in ("approved", "rejected")]


def test_run_asks_for_the_model_and_records_it(env, monkeypatch, capsys):  # noqa: F811
    vault, repo, usage = env  # noqa: F811
    rewrite(two_models)
    fake = Spy(usage)
    monkeypatch.setattr("histos.execution.ADAPTERS", {"cli-headless": fake})
    assert run(monkeypatch, vault, "yolo", "start", "--run", "--repo", str(repo), "--budget-tokens", "1000000",
               "--reviewer-model", "Sonnet 5.5") == 0
    assert {(kind, command) for kind, _, _, command in fake.calls} == {
        ("build", ("x", "opus-id")), ("review", ("x", "sonnet-id"))}  # never gemini
    assert {(d["reviewer_model"], d["reviewer_model_source"]) for d in decisions(vault)} == {("Sonnet 5.5", "requested")}
    capsys.readouterr()
    run(monkeypatch, vault, "yolo", "status")
    assert "same model" not in capsys.readouterr().out  # one worker, two models

    assert run(monkeypatch, vault, "report", "--output", "REPORT.md") == 0
    assert "| Sonnet 5.5 | requested | 3 | 0 |" in (vault / "REPORT.md").read_text(encoding="utf-8")


def test_run_without_the_option_records_what_is_declared(env, monkeypatch):  # noqa: F811
    vault, repo, usage = env  # noqa: F811
    fake = Fake(usage)
    go(monkeypatch, vault, repo, fake)
    assert {w for kind, _, w in fake.calls if kind == "review"} == {"gemini"}  # another model, as before
    assert {(d["reviewer_model"], d["reviewer_model_source"]) for d in decisions(vault)} == {("Gemini 4", "declared")}


@pytest.mark.parametrize("model, change", [
    ("Haiku 5.5", lambda w: None),                                    # nobody serves it
    ("Sonnet 5.5", lambda w: w.update(models=["Opus 5.5", "Sonnet 5.5"])),  # served, but nobody knows which one works
])
def test_run_refuses_a_model_nobody_can_be_asked_for(env, monkeypatch, capsys, model, change):  # noqa: F811
    vault, repo, _ = env  # noqa: F811
    rewrite(change)
    assert run(monkeypatch, vault, "yolo", "start", "--run", "--repo", str(repo), "--budget-tokens", "1000",
               "--reviewer-model", model) == 1
    assert "--reviewer-model" in capsys.readouterr().err and yolo.load(vault) is None


def test_without_run_next_says_it_on_stderr(vault, repo, monkeypatch, tmp_path, capsys):  # noqa: F811
    start(monkeypatch, vault, repo, "--reviewer-model", "Opus 5.5")
    propose(monkeypatch, vault, tmp_path, "cod-a")
    capsys.readouterr()
    run(monkeypatch, vault, "yolo", "next", "--as", "r1")
    said = capsys.readouterr()
    assert said.out == "review cod-a\n" and "reviewer model: Opus 5.5" in said.err
    assert run(monkeypatch, vault, "yolo", "review", "cod-a", "--reviewer", "r1", "--reject", "--feedback", "no") == 0
    assert decisions(vault)[-1]["reviewer_model_source"] == "declared"
    assert run(monkeypatch, vault, "validate") == 0

    run(monkeypatch, vault, "yolo", "stop")
    assert run(monkeypatch, vault, "yolo", "resume", "--reviewer-model", "Sonnet 5.5") == 0
    assert yolo.load(vault).state["reviewer_model"] == "Sonnet 5.5"


def test_without_the_option_nothing_is_recorded_without_run(vault, repo, monkeypatch, tmp_path, capsys):  # noqa: F811
    start(monkeypatch, vault, repo)
    propose(monkeypatch, vault, tmp_path, "cod-a")
    capsys.readouterr()
    run(monkeypatch, vault, "yolo", "next", "--as", "r1")
    assert capsys.readouterr().err == ""
    run(monkeypatch, vault, "yolo", "review", "cod-a", "--reviewer", "r1", "--approve")
    assert "reviewer_model" not in decisions(vault)[-1]
