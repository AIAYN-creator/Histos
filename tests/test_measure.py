"""Measurements: Histos takes them once, and whatever comes out opens its branch."""
import json
import sys

import pytest
from conftest import run

from histos import canvas, events, frontmatter, history, lock, measure, yolo
from histos.commands import measure as measure_cmd
from histos.commands import research as research_cmd
from histos.commands import yolo as yolo_cmd
from test_yolo_commands import git, repo, start  # noqa: F401  (repo is a fixture)

# Each case is a file in answers/: what it prints. "crash" exits badly.
INSTRUMENT = """import sys, pathlib
said = pathlib.Path("answers", sys.argv[1]).read_text().strip()
pathlib.Path("runs.log").open("a").write(sys.argv[1] + "\\n")
print("measuring", sys.argv[1])
if said == "crash":
    sys.exit(3)
print(said)
"""


def answers(repo, **said):  # noqa: F811
    (repo / "answers").mkdir(exist_ok=True)
    for case, what in {"planted_yes": "yes", "planted_no": "no", **said}.items():
        (repo / "answers" / case).write_text(what, encoding="utf-8")
    (repo / "measure.py").write_text(INSTRUMENT, encoding="utf-8")
    (repo / ".gitignore").write_text("runs.log\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", "instrument")


def spec(**changes):
    base = {"question": "Is it bigger?", "command": [sys.executable, "measure.py", "{case}"],
            "known": [{"case": "planted_yes", "expect": "yes"}, {"case": "planted_no", "expect": "no"}],
            "real": "real", "timeout_sec": 60}
    return json.dumps({**base, **changes})


def runs(repo):  # noqa: F811
    path = repo / "runs.log"
    return path.read_text().split() if path.exists() else []


@pytest.fixture
def h(initialized_vault, monkeypatch, tmp_path):
    monkeypatch.setattr(yolo_cmd, "CONFIRM", lambda v: True)
    monkeypatch.setattr(measure_cmd, "CONFIRM", lambda card: True)
    monkeypatch.setattr(research_cmd, "CONFIRM", lambda card, command: True)

    def call(*argv):
        return run(monkeypatch, initialized_vault, *argv)
    for c in ("med-m", "dec-hyp"):
        call("add-card", c, "--title", c)
    for c, when in (("dec-yes", "yes"), ("dec-no", "no")):
        call("add-card", c, "--title", c, "--depends-on", "med-m", "--if", when, "--authorized")
    call.vault = initialized_vault
    call.file = tmp_path / "spec.yaml"

    def frozen(**changes):
        call.file.write_text(spec(**changes), encoding="utf-8")
        assert call("measure", "propose", "med-m", "--file", str(call.file)) == 0
        assert call("measure", "approve", "med-m") == 0
    call.frozen = frozen
    call.color = lambda card: canvas.find_card(canvas.load(initialized_vault), card)["color"]
    call.meta = lambda card: frontmatter.read(initialized_vault / "content" / f"{card}.md")[0]
    call.log = lambda name: [e for e in events.read(initialized_vault) if e["event"] == name]
    return call


@pytest.mark.parametrize("bad, why", [
    ({"known": [{"case": "a", "expect": "yes"}]}, "must answer no"),
    ({"known": [{"case": "a", "expect": "maybe"}]}, "'known'"),
    ({"known": [{"case": "real", "expect": "yes"}, {"case": "b", "expect": "no"}]}, "real case"),
    ({"command": ["python", "x.py"]}, "{case}"), ({"command": "python x.py {case}"}, "list"),
    ({"timeout_sec": 0}, "timeout_sec"), ({"extra": 1}, "unknown key"), ({"question": ""}, "question")])
def test_a_bad_specification_is_refused(bad, why):
    with pytest.raises(canvas.HistosError) as e:
        measure.parse(spec(**bad))
    assert why in str(e.value)


def test_a_bare_yes_in_yaml_is_understood():
    text = 'question: q\ncommand: [python, "{case}"]\nknown: [{case: a, expect: yes}, {case: b, expect: no}]\nreal: r\n'
    assert [k["expect"] for k in measure.parse(text)["known"]] == ["yes", "no"]


@pytest.mark.parametrize("said, opens, closes", [("yes", "dec-yes", "dec-no"), ("no", "dec-no", "dec-yes")])
def test_either_answer_closes_the_card_and_opens_its_branch(h, repo, said, opens, closes):  # noqa: F811
    answers(repo, real=said)
    h.frozen()
    assert h("measure", "run", "med-m", "--repo", str(repo)) == 0
    assert h.color("med-m") == canvas.APPROVED and h.meta("med-m")["outcome"] == said
    assert h.meta("med-m")["approved_by"] == "histos"
    assert h.color(opens) == canvas.BACKLOG and h.color(closes) == canvas.BRANCH_NOT_TAKEN
    assert runs(repo) == ["planted_yes", "planted_no", "real"]
    text = (h.vault / "content" / "med-m.md").read_text(encoding="utf-8")
    assert f"**Result:** {said}" in text and git(repo, "rev-parse", "HEAD")[:12] in text
    assert "measuring real" in (h.vault / ".histos" / "measures" / "med-m-1.txt").read_text(encoding="utf-8")
    assert h("validate") == 0 and h("doctor") in (0, 1)
    assert history.vault_samples(h.vault) == []  # it's nobody's work: it feeds no estimate


def test_only_once_unless_the_human_reopens_it(h, repo):  # noqa: F811
    answers(repo, real="no")
    h.frozen()
    h("measure", "run", "med-m", "--repo", str(repo))
    assert h("measure", "run", "med-m", "--repo", str(repo)) == 1
    # Even if somebody puts the card back by hand
    data = canvas.load(h.vault)
    canvas.find_card(data, "med-m")["color"] = canvas.BACKLOG
    canvas.save(h.vault, data)
    assert h("measure", "run", "med-m", "--repo", str(repo)) == 1 and runs(repo).count("real") == 1
    data = canvas.load(h.vault)
    canvas.find_card(data, "med-m")["color"] = canvas.APPROVED
    canvas.save(h.vault, data)
    answers(repo, real="yes")
    assert h("reopen", "med-m", "--reason", "the units were wrong") == 0
    assert h.color("dec-no") == canvas.BLOCKED and "outcome" not in h.meta("med-m")
    assert h("measure", "run", "med-m", "--repo", str(repo)) == 0
    text = (h.vault / "content" / "med-m.md").read_text(encoding="utf-8")
    assert "## Measurement 1" in text and "## Measurement 2" in text and h.meta("med-m")["outcome"] == "yes"


def test_a_broken_instrument_never_reaches_the_real_case(h, repo, capsys):  # noqa: F811
    answers(repo, planted_no="yes", real="yes")
    h.frozen()
    assert h("measure", "check", "med-m", "--repo", str(repo)) == 1
    assert h("measure", "run", "med-m", "--repo", str(repo)) == 1
    assert "real" not in runs(repo) and h.color("med-m") == canvas.FROZEN
    assert "planted_no" in h.meta("med-m")["status_note"] and h.color("dec-yes") == canvas.BLOCKED
    assert h("validate") == 0


@pytest.mark.parametrize("said", ["crash", "it depends"])
def test_no_answer_freezes_it(h, repo, said):  # noqa: F811
    answers(repo, real=said)
    h.frozen()
    assert h("measure", "run", "med-m", "--repo", str(repo)) == 1
    assert h.color("med-m") == canvas.FROZEN and h.log("measure_finished")[0]["data"]["outcome"] is None


def test_check_runs_only_the_known_cases_and_is_counted(h, repo):  # noqa: F811
    answers(repo, real="yes")
    h.frozen()
    for _ in range(2):
        assert h("measure", "check", "med-m", "--repo", str(repo)) == 0
    assert "real" not in runs(repo) and len(h.log("measure_checked")) == 2
    assert h.color("med-m") == canvas.BACKLOG


def test_nothing_runs_without_the_humans_approval(h, repo, monkeypatch, capsys):  # noqa: F811
    answers(repo, real="yes")
    h.file.write_text(spec(), encoding="utf-8")
    h("measure", "propose", "med-m", "--file", str(h.file))
    assert h("measure", "run", "med-m", "--repo", str(repo)) == 1
    h("status")
    assert "Measurements waiting for you: med-m" in capsys.readouterr().out
    monkeypatch.undo()
    monkeypatch.chdir(h.vault)
    assert h("measure", "approve", "med-m") == 1  # it needs a terminal
    assert h.log("measure_approved") == [] and runs(repo) == []


def test_changing_it_after_the_approval_stops_it(h, repo, capsys):  # noqa: F811
    answers(repo, real="yes")
    h.frozen()
    path = h.vault / "content" / "med-m.md"
    meta, body = frontmatter.read(path)
    meta["measure"]["known"].append({"case": "easy", "expect": "yes"})
    frontmatter.write(path, meta, body)
    assert h("measure", "run", "med-m", "--repo", str(repo)) == 1
    assert "changed after you approved it" in capsys.readouterr().err
    h.frozen()
    assert h("link", "dec-hyp", "--depends-on", "med-m", "--if", "no", "--authorized") == 0
    assert h("measure", "run", "med-m", "--repo", str(repo)) == 1  # its branches count too
    assert runs(repo) == []


def test_only_from_committed_code(h, repo, capsys):  # noqa: F811
    answers(repo, real="yes")
    h.frozen()
    (repo / "measure.py").write_text(INSTRUMENT + "#", encoding="utf-8")
    assert h("measure", "run", "med-m", "--repo", str(repo)) == 1
    assert "uncommitted" in capsys.readouterr().err
    assert h.color("med-m") == canvas.BACKLOG and h.log("measure_started") == []


def test_a_run_cut_short_is_spent(h, repo):  # noqa: F811
    answers(repo, real="yes")
    h.frozen()
    assert measure.begin(h.vault, "med-m", repo) is not None  # and the process dies here
    assert h("unassign", "med-m", "--takeover") == 1
    assert h("measure", "run", "med-m", "--repo", str(repo)) == 1
    assert h.color("med-m") == canvas.FROZEN and "cut short" in h.meta("med-m")["status_note"] and runs(repo) == []


def test_nobody_works_nor_repeats_a_measurement_by_other_ways(h, repo):  # noqa: F811
    answers(repo, real="yes")
    h.frozen()
    assert h("assign", "med-m", "--worker", "parent") == 1
    lock_file = measure.lock_path(h.vault)
    with lock.file_lock(lock_file, "test"):
        assert h("measure", "run", "med-m", "--repo", str(repo)) == 1


def next_(h, capsys, who="b1"):
    capsys.readouterr()
    h("yolo", "next", "--as", who)
    return capsys.readouterr().out.strip()


def test_yolo_measures_and_goes_on_without_waiting(h, repo, monkeypatch, capsys):  # noqa: F811
    answers(repo, real="no")
    h("discard", "dec-hyp", "--reason", "out of the way")
    h.frozen()
    assert start(monkeypatch, h.vault, repo) == 0
    assert next_(h, capsys, "r1") == "wait"         # a reviewer has nothing to do with it
    assert next_(h, capsys) == "measure med-m"
    assert h("measure", "run", "med-m") == 0        # the session knows the repository
    assert next_(h, capsys) == "build dec-no"
    h("yolo", "stop")
    capsys.readouterr()
    h("yolo", "status")
    assert "med-m: no" in capsys.readouterr().out


def test_yolo_says_before_starting_what_it_will_stop_at(h, repo, monkeypatch, capsys):  # noqa: F811
    h.file.write_text(spec(), encoding="utf-8")
    h("measure", "propose", "med-m", "--file", str(h.file))
    h("discard", "dec-hyp", "--reason", "x")
    capsys.readouterr()
    start(monkeypatch, h.vault, repo)
    assert "will stop at 'med-m'" in capsys.readouterr().out
    h("yolo", "next", "--as", "b1")
    got = capsys.readouterr()
    assert got.out.strip() == "stop waiting_for_human" and "measure approve med-m" in got.err


def test_a_measurement_waits_for_the_code_under_way(h, repo, monkeypatch, capsys):  # noqa: F811
    answers(repo, real="no")
    h("add-card", "cod-x", "--title", "x")
    start(monkeypatch, h.vault, repo)
    h("assign", "cod-x", "--worker", "b1")
    h.frozen()
    assert next_(h, capsys, "b2") == "build dec-hyp"
    h("assign", "dec-hyp", "--worker", "b2")
    assert next_(h, capsys, "o1") == "wait"
    assert yolo.active_session(h.vault) is not None


def test_no_agent_closes_a_card_where_the_plan_branches(h, repo, monkeypatch, capsys, tmp_path):  # noqa: F811
    h("add-card", "dec-after", "--title", "z", "--depends-on", "dec-hyp", "--if", "yes", "--authorized")
    start(monkeypatch, h.vault, repo)
    draft = tmp_path / "d.md"
    draft.write_text("# hyp\n\nYes.\n", encoding="utf-8")
    h("assign", "dec-hyp", "--worker", "b1")
    assert h("propose", "dec-hyp", "--file", str(draft)) == 0
    assert h("yolo", "review", "dec-hyp", "--reviewer", "r1", "--approve") == 1
    assert "decides a branch" in capsys.readouterr().err
    assert not next_(h, capsys, "r1").startswith("review")
