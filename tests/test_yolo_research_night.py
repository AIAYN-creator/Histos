"""Whole nights of yolo --run with an experiment in the middle: the instrument is built, Histos
measures, and the plan goes on by whatever came out with nobody there."""
import json
import sys

import pytest
from conftest import run
from test_yolo_run import Fake, archived, colors, env, git, go  # noqa: F401  (env is a fixture)

from histos import canvas, events, frontmatter, measure
from histos.commands import measure as measure_cmd
from histos.commands import research as research_cmd
from histos.execution import Outcome, Run

GOOD = """import sys
size = {"planted-big": 9, "planted-small": 1, "molecule": %d}[sys.argv[1]]
print("size", size)
print("yes" if size > 5 else "no")
"""


@pytest.fixture
def night(env, monkeypatch, tmp_path):  # noqa: F811
    """cod-a builds the instrument, med-m measures, dec-c is the hypothesis' verdict; cod-yes and
    cod-no are what each answer opens, and they meet in doc-end."""
    vault, repo, usage = env
    monkeypatch.setattr(measure_cmd, "CONFIRM", lambda card: True)
    monkeypatch.setattr(research_cmd, "CONFIRM", lambda card, command: True)

    def h(*argv):
        assert run(monkeypatch, vault, *argv) == 0
    h("discard", "cod-b", "--reason", "not in this night")
    h("add-card", "med-m", "--title", "Is it big?", "--depends-on", "cod-a", "--authorized")
    for card, when in (("cod-yes", ["yes"]), ("cod-no", ["no", "inconclusive"])):
        h("add-card", card, "--title", card, "--depends-on", "med-m", "--if", *when, "--authorized")
    h("add-card", "doc-end", "--title", "What we learnt", "--depends-on", "cod-yes", "cod-no", "--authorized")
    h("link", "dec-c", "--depends-on", "med-m", "--authorized")
    for card in ("cod-yes", "cod-no", "doc-end"):
        path = vault / "content" / f"{card}.md"
        meta, body = frontmatter.read(path)
        frontmatter.write(path, {**meta, "approved_model": "Opus 5.5"}, body)
    spec = tmp_path / "spec.yaml"
    spec.write_text(json.dumps({"question": "Is the molecule big?", "command": [sys.executable, "size.py", "{case}"],
                                "known": [{"case": "planted-big", "expect": "yes"}, {"case": "planted-small", "expect": "no"}],
                                "real": "molecule"}), encoding="utf-8")
    h("measure", "propose", "med-m", "--file", str(spec))
    h("measure", "approve", "med-m")
    return vault, repo, usage


def instrument(text):
    return {"cod-a": lambda cwd: (cwd / "size.py").write_text(text, encoding="utf-8") and None}


@pytest.mark.parametrize("size, taken, left_out", [(8, "cod-yes", "cod-no"), (2, "cod-no", "cod-yes")])
def test_the_night_goes_on_whatever_comes_out(night, monkeypatch, capsys, size, taken, left_out):
    vault, repo, usage = night
    fake = Fake(usage, builds=instrument(GOOD % size))
    assert go(monkeypatch, vault, repo, fake) == 0
    found = colors(vault)
    assert found["med-m"] == found[taken] == found["doc-end"] == found["dec-c"] == canvas.APPROVED
    assert found[left_out] == canvas.BRANCH_NOT_TAKEN
    assert archived(vault)["stop_reason"] == "backlog_empty"
    assert "med-m" not in {card for _, card, _ in fake.calls}  # no agent built nor reviewed it
    capsys.readouterr()
    run(monkeypatch, vault, "yolo", "status")
    assert "measured: 1" in capsys.readouterr().out
    # It ran the committed instrument, on the session's branch
    commit = next(e for e in events.read(vault) if e["event"] == "measure_started")["data"]["commit"]
    assert git(repo, "show", f"{commit}:size.py") and git(repo, "merge-base", "--is-ancestor", commit, "yolo") == ""


def test_nobody_else_can_touch_a_measurement_under_way(night, monkeypatch):
    vault, repo, usage = night
    seen = []
    real = measure.execute

    def execute(shot):
        with pytest.raises(canvas.HistosError, match="another measurement"):
            measure.run(vault, "med-m", repo)
        seen.append(colors(vault)["med-m"])
        return real(shot)
    monkeypatch.setattr(measure, "execute", execute)
    go(monkeypatch, vault, repo, Fake(usage, builds=instrument(GOOD % 8)))
    assert seen == [canvas.IN_PROGRESS] and colors(vault)["med-m"] == canvas.APPROVED
    assert not measure.is_running(vault)


def test_whoever_builds_the_instrument_is_told_the_known_cases(night, monkeypatch, capsys):
    vault, _, _ = night
    capsys.readouterr()
    run(monkeypatch, vault, "context", "cod-a")
    out = capsys.readouterr().out
    assert "`planted-small` must answer no" in out and "Never run the real case" in out


def test_a_broken_instrument_freezes_the_line_and_the_rest_goes_on(night, monkeypatch, capsys):
    vault, repo, usage = night
    assert run(monkeypatch, vault, "add-card", "dec-other", "--title", "other") == 0
    path = vault / "content" / "dec-other.md"
    meta, body = frontmatter.read(path)
    frontmatter.write(path, {**meta, "approved_model": "Opus 5.5"}, body)
    go(monkeypatch, vault, repo, Fake(usage, builds=instrument("print('yes')\n")))
    found = colors(vault)
    assert found["med-m"] == canvas.FROZEN and found["dec-other"] == canvas.APPROVED
    assert found["cod-yes"] == found["cod-no"] == canvas.BLOCKED
    assert archived(vault)["stop_reason"] == "waiting_for_human"
    left = {c["card"]: c["why"] for c in archived(vault)["left"]}
    assert "planted-small" in left["med-m"]


def test_a_code_card_that_was_given_up_doesnt_stop_the_measurement(night, monkeypatch):
    vault, repo, usage = night
    assert run(monkeypatch, vault, "add-card", "cod-0", "--title", "gives up") == 0
    path = vault / "content" / "cod-0.md"
    meta, body = frontmatter.read(path)
    frontmatter.write(path, {**meta, "approved_model": "Opus 5.5"}, body)
    fake = Fake(usage, builds={**instrument(GOOD % 8), "cod-0": lambda cwd: Run(Outcome.FAILED, "", 0.1, "boom")})
    go(monkeypatch, vault, repo, fake)
    found = colors(vault)
    assert found["med-m"] == found["cod-yes"] == found["doc-end"] == canvas.APPROVED
    assert found["cod-0"] != canvas.APPROVED
