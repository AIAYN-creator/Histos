"""`human_only` in histos.config.yaml: agents build those cards, but only the human decides on them."""
import pytest
from conftest import run
from test_yolo_commands import repo, start, vault  # noqa: F401 -- fixtures
from test_yolo_run import Fake, archived, colors, env, git, go  # noqa: F401 -- fixtures

from histos import canvas, config, frontmatter, human_only, yolo
from histos.yolo_next import decide


def setting(vault, text):
    path = config.config_path(vault)
    path.write_text(path.read_text(encoding="utf-8") + "\n" + text + "\n", encoding="utf-8")


def unset(vault):
    path = config.config_path(vault)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(x for x in lines if not x.startswith("human_only")) + "\n", encoding="utf-8")


def propose(monkeypatch, vault, tmp_path, card, worker="b1"):
    draft = tmp_path / "draft.md"
    draft.write_text("# Draft\n\nA proposal with enough words here.\n", encoding="utf-8")
    assert run(monkeypatch, vault, "assign", card, "--worker", worker) == 0
    assert run(monkeypatch, vault, "propose", card, "--file", str(draft)) == 0


def next_action(monkeypatch, vault, capsys, who):
    capsys.readouterr()
    assert run(monkeypatch, vault, "yolo", "next", "--as", who) == 0
    return capsys.readouterr().out.strip()


@pytest.mark.parametrize("decision", [["--approve"], ["--reject", "--feedback", "no"]])
def test_no_agent_decides_on_it(vault, repo, monkeypatch, tmp_path, capsys, decision):  # noqa: F811
    setting(vault, 'human_only: ["dec-*"]')
    start(monkeypatch, vault, repo)
    propose(monkeypatch, vault, tmp_path, "dec-b")
    assert run(monkeypatch, vault, "yolo", "review", "dec-b", "--reviewer", "r1", *decision) == 1
    assert "human_only" in capsys.readouterr().err
    assert colors(vault)["dec-b"] == canvas.PENDING_REVIEW


def test_it_is_parked_as_a_proposal_and_the_rest_goes_on(vault, repo, monkeypatch, tmp_path, capsys):  # noqa: F811
    setting(vault, 'human_only: ["dec-*"]')
    start(monkeypatch, vault, repo)
    propose(monkeypatch, vault, tmp_path, "dec-b")
    assert next_action(monkeypatch, vault, capsys, "r1") == "wait"  # never offered for review
    assert next_action(monkeypatch, vault, capsys, "b1") == "build cod-a"
    assert [(p["card"], p["reason"]) for p in yolo.load(vault).state["parked"]] == [("dec-b", "human_only")]
    assert colors(vault)["dec-b"] == canvas.PENDING_REVIEW

    assert run(monkeypatch, vault, "approve", "dec-b") == 0  # the human's own approve is untouched
    assert colors(vault)["dec-b"] == canvas.APPROVED


def test_not_offered_when_a_previous_session_left_it(vault, repo, monkeypatch, tmp_path):  # noqa: F811
    setting(vault, 'human_only: ["dec-*"]')
    propose(monkeypatch, vault, tmp_path, "dec-b")
    start(monkeypatch, vault, repo)
    state = yolo.load(vault).state
    assert "dec-b" not in state["cards"]
    assert str(decide(vault, state, as_identity="o1")) == "build cod-a"


def test_loosening_it_mid_session_has_no_effect_and_tightening_does(vault, repo, monkeypatch, tmp_path, capsys):  # noqa: F811
    setting(vault, 'human_only: ["dec-*"]')
    start(monkeypatch, vault, repo)
    assert yolo.load(vault).state["human_only"] == ["dec-*"]
    unset(vault)
    propose(monkeypatch, vault, tmp_path, "dec-b")
    assert run(monkeypatch, vault, "yolo", "review", "dec-b", "--reviewer", "r1", "--approve") == 1
    setting(vault, 'human_only: ["cod-*"]')
    assert set(human_only.current(vault)) == {"dec-*", "cod-*"}
    run(monkeypatch, vault, "yolo", "stop", "--finish")
    assert human_only.current(vault) == ("cod-*",)


def test_an_unreadable_setting_covers_every_card(vault):  # noqa: F811
    setting(vault, "human_only: dec-*")  # not a list
    assert human_only.patterns(vault) == ("*",)
    assert config.validate(vault)


def test_status_and_diff_show_the_mark(vault, monkeypatch, tmp_path, capsys):  # noqa: F811
    setting(vault, 'human_only: ["dec-*"]')
    propose(monkeypatch, vault, tmp_path, "dec-b")
    capsys.readouterr()
    run(monkeypatch, vault, "status")
    marked = [line for line in capsys.readouterr().out.splitlines() if "(human only)" in line]
    assert len(marked) == 1 and "dec-b" in marked[0]
    run(monkeypatch, vault, "diff", "dec-b")
    assert "dec-b (human only)" in capsys.readouterr().out


def test_without_run_its_dependents_go_on_once_approved(vault, repo, monkeypatch, tmp_path, capsys):  # noqa: F811
    setting(vault, 'human_only: ["cod-*"]')
    run(monkeypatch, vault, "add-card", "dec-z", "--title", "z")  # keeps the session open meanwhile
    run(monkeypatch, vault, "link", "dec-b", "--depends-on", "cod-a", "--authorized")
    start(monkeypatch, vault, repo)
    propose(monkeypatch, vault, tmp_path, "cod-a")
    next_action(monkeypatch, vault, capsys, "r1")
    run(monkeypatch, vault, "approve", "cod-a")
    propose(monkeypatch, vault, tmp_path, "dec-z", worker="b2")
    assert next_action(monkeypatch, vault, capsys, "b1") == "build dec-b"


def test_with_run_a_dependent_waits_until_the_branch_is_merged(env, monkeypatch, capsys):  # noqa: F811
    vault, repo, usage = env  # noqa: F811
    setting(vault, 'human_only: ["cod-a"]')
    run(monkeypatch, vault, "link", "cod-b", "--depends-on", "cod-a", "--authorized")
    fake = Fake(usage)
    go(monkeypatch, vault, repo, fake)
    state = archived(vault)
    assert state["stop_reason"] == "waiting_for_human"
    assert [(p["card"], p["reason"]) for p in state["parked"]] == [("cod-a", "human_only")]
    assert ("review", "cod-a", "gemini") not in fake.calls
    assert colors(vault)["dec-c"] == canvas.APPROVED and git(repo, "branch", "--show-current") == "yolo"

    # Approved, not merged: a new session on the same branch doesn't build cod-b without its code.
    assert run(monkeypatch, vault, "approve", "cod-a") == 0
    fake.calls.clear()
    (vault / ".histos" / f"yolo-{state['session_id']}.json").unlink()
    go(monkeypatch, vault, repo, fake)
    assert fake.calls == []
    assert archived(vault)["left"] == [{"card": "cod-b", "why": "waits for you to merge yolo-cards/cod-a into yolo"}]
    for path in (vault / ".histos").glob("yolo-*.json"):
        path.unlink()

    git(repo, "merge", "-q", "--no-ff", "yolo-cards/cod-a", "-m", "merged by hand")
    go(monkeypatch, vault, repo, fake)
    assert set(colors(vault).values()) == {canvas.APPROVED}
    assert (repo / "cod-a.txt").exists() and (repo / "cod-b.txt").exists()
