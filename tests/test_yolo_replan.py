"""yolo start --allow-replan and yolo replan: the orchestrator adds cards that explore, and nothing else."""
import json

import pytest
from conftest import run

from histos import canvas, events, frontmatter, notify, operations, yolo
from histos.commands import research as research_cmd
from histos.commands import yolo as yolo_cmd
from test_yolo_commands import repo, start  # noqa: F401  (repo is a fixture)


@pytest.fixture
def vault(initialized_vault, monkeypatch):
    monkeypatch.setattr(yolo_cmd, "CONFIRM", lambda v: True)
    monkeypatch.setattr(research_cmd, "CONFIRM", lambda card, command: True)
    operations.add_config(initialized_vault)
    for c, *deps in (("dec-c",), ("cod-a", "dec-c")):
        extra = ["--depends-on", *deps, "--authorized"] if deps else []
        assert run(monkeypatch, initialized_vault, "add-card", c, "--title", c, *extra) == 0
    return initialized_vault


@pytest.fixture
def session(vault, monkeypatch, repo):  # noqa: F811
    assert start(monkeypatch, vault, repo, "--allow-replan", "3") == 0
    return vault


def new(monkeypatch, vault, card, *extra, who="o1", reason="the pilot says so"):
    return run(monkeypatch, vault, "yolo", "replan", card, "--as", who, "--reason", reason, "--title", card,
               "--done-when", "It holds", *extra)


def color(vault, card):
    return canvas.find_card(canvas.load(vault), card)["color"]


def made(vault):
    return yolo.load(vault).state["replan"]["changes"]


def close(monkeypatch, vault, card, tmp_path):
    draft = tmp_path / f"{card}-draft.md"
    draft.write_text(f"# {card}\n\nWhat I found.\n", encoding="utf-8")
    assert run(monkeypatch, vault, "assign", card, "--worker", "b1") == 0
    assert run(monkeypatch, vault, "propose", card, "--file", str(draft)) == 0
    assert run(monkeypatch, vault, "yolo", "review", card, "--reviewer", "r1", "--approve") == 0


def test_refused_without_the_flag(vault, monkeypatch, repo, capsys):  # noqa: F811
    assert new(monkeypatch, vault, "cod-n") == 1  # no session at all
    start(monkeypatch, vault, repo)
    capsys.readouterr()
    assert new(monkeypatch, vault, "cod-n") == 1
    assert "--allow-replan" in capsys.readouterr().err and canvas.find_card(canvas.load(vault), "cod-n") is None


def test_not_with_run_nor_with_no_cards(vault, monkeypatch, repo, capsys):  # noqa: F811
    assert run(monkeypatch, vault, "yolo", "start", "--repo", str(repo), "--budget-tokens", "10", "--run",
               "--allow-replan") == 1
    assert "without --run" in capsys.readouterr().err
    assert start(monkeypatch, vault, repo, "--allow-replan", "0") == 1
    assert yolo.load(vault) is None


def test_the_default_limit(vault, monkeypatch, repo):  # noqa: F811
    start(monkeypatch, vault, repo, "--allow-replan")
    assert yolo.load(vault).state["replan"] == {"max": 20, "changes": []}


@pytest.mark.parametrize("who", ["b1", "r1", "nobody"])
def test_only_the_orchestrator(session, monkeypatch, who):
    assert new(monkeypatch, session, "dec-n", who=who) == 1 and made(session) == []


def test_not_in_a_stopped_session_nor_without_a_reason(session, monkeypatch):
    assert new(monkeypatch, session, "dec-n", reason="  ") == 1
    run(monkeypatch, session, "yolo", "stop")
    assert new(monkeypatch, session, "dec-n") == 1


def test_it_can_only_add(session, monkeypatch):
    for gone in (["--retire"], ["--remove", "dec-c"]):
        with pytest.raises(SystemExit):
            new(monkeypatch, session, "cod-a", *gone)
    assert new(monkeypatch, session, "dec-c") == 1  # nor touch a card that's there


def test_new_card_needs_a_free_id_and_real_dependencies(session, monkeypatch):
    (session / "content" / "dec-old.md").write_text("# archived\n", encoding="utf-8")
    assert new(monkeypatch, session, "dec-old") == 1
    assert new(monkeypatch, session, "dec-n", "--depends-on", "nope") == 1
    assert new(monkeypatch, session, "dec-n", "--depends-on", "dec-n") == 1


def test_what_it_explores_proves_nothing_until_the_human_promotes_it(session, monkeypatch, tmp_path, capsys):
    close(monkeypatch, session, "dec-c", tmp_path)
    assert new(monkeypatch, session, "dec-n", "--depends-on", "dec-c") == 0
    assert color(session, "dec-n") == canvas.BACKLOG
    assert canvas.load(session)["edges"][-1]["label"] == "explore"
    # Not even without its mark in the frontmatter does it come out as part of the plan.
    path = session / "content" / "dec-n.md"
    meta, body = frontmatter.read(path)
    frontmatter.write(path, {k: v for k, v in meta.items() if k != "exploratory"}, body)
    assert new(monkeypatch, session, "dec-m", "--depends-on", "dec-n") == 0
    assert run(monkeypatch, session, "link", "cod-a", "--depends-on", "dec-n", "--authorized") == 0
    close(monkeypatch, session, "dec-n", tmp_path)
    assert color(session, "dec-n") == canvas.EXPLORED
    assert color(session, "cod-a") == canvas.BLOCKED   # the plan waits
    assert color(session, "dec-m") == canvas.BACKLOG   # another exploration goes on
    assert run(monkeypatch, session, "validate") == 0
    assert run(monkeypatch, session, "promote", "dec-n") == 0
    assert color(session, "dec-n") == canvas.APPROVED and color(session, "cod-a") == canvas.BACKLOG
    assert run(monkeypatch, session, "promote", "dec-n") == 1


def test_the_limit(session, monkeypatch, capsys):
    for n in range(3):
        assert new(monkeypatch, session, f"dec-{n}") == 0
    capsys.readouterr()
    assert new(monkeypatch, session, "dec-3") == 1
    assert "added its 3 cards" in capsys.readouterr().err
    run(monkeypatch, session, "yolo", "stop")
    assert run(monkeypatch, session, "yolo", "resume", "--allow-replan", "4") == 0
    assert new(monkeypatch, session, "dec-3") == 0 and len(made(session)) == 4


def test_the_human_sees_every_card(session, monkeypatch, capsys):
    new(monkeypatch, session, "dec-n", "--depends-on", "dec-c")
    assert yolo.validate_state(yolo.load(session).state) == []
    capsys.readouterr()
    run(monkeypatch, session, "yolo", "status")
    out = capsys.readouterr().out
    assert "explorations added: 1 of 3" in out and "the pilot says so" in out
    sent = []
    monkeypatch.setattr(notify, "notify", lambda title, message, **kw: sent.append(message))
    run(monkeypatch, session, "yolo", "stop", "--finish")
    assert "1 explorations added" in sent[0]
    capsys.readouterr()
    run(monkeypatch, session, "yolo", "status")
    assert "added dec-n (after dec-c)" in capsys.readouterr().out
    assert run(monkeypatch, session, "undo") == 1


def test_freezing_sets_a_line_aside_and_the_rest_goes_on(session, monkeypatch, capsys):
    assert run(monkeypatch, session, "freeze", "dec-c", "--reason", "no sense", "--as", "b1") == 1
    assert run(monkeypatch, session, "freeze", "dec-c", "--reason", " ", "--as", "o1") == 1
    new(monkeypatch, session, "dec-n")
    assert run(monkeypatch, session, "freeze", "dec-c", "--reason", "no sense", "--as", "o1") == 0
    assert color(session, "dec-c") == canvas.FROZEN and color(session, "cod-a") == canvas.BLOCKED
    capsys.readouterr()
    run(monkeypatch, session, "yolo", "next", "--as", "b1")
    assert capsys.readouterr().out.strip() == "build dec-n"
    run(monkeypatch, session, "freeze", "dec-n", "--reason", "neither", "--as", "o1")
    capsys.readouterr()
    run(monkeypatch, session, "yolo", "next", "--as", "b1")
    got = capsys.readouterr()
    assert got.out.strip() == "stop waiting_for_human" and "frozen: no sense" in got.err


def test_the_human_discards_and_reopens(vault, monkeypatch, capsys):
    assert run(monkeypatch, vault, "discard", "dec-c", "--reason", "refuted") == 0
    assert "cod-a" in capsys.readouterr().out
    assert color(vault, "dec-c") == canvas.DISCARDED and color(vault, "cod-a") == canvas.BRANCH_NOT_TAKEN
    assert run(monkeypatch, vault, "validate") == 0
    assert run(monkeypatch, vault, "undo") == 1
    assert run(monkeypatch, vault, "reopen", "dec-c", "--reason", "new data") == 0
    assert color(vault, "dec-c") == canvas.BACKLOG and color(vault, "cod-a") == canvas.BLOCKED
    assert [e["event"] for e in events.read(vault)][-2:] == ["discarded", "reopened"]
    json.dumps(events.read(vault))


@pytest.mark.parametrize("command", ["discard", "reopen", "promote"])
def test_what_only_the_human_does_needs_a_terminal(initialized_vault, monkeypatch, command, capsys):
    run(monkeypatch, initialized_vault, "add-card", "hip-h", "--title", "h")
    extra = [] if command == "promote" else ["--reason", "x"]
    assert run(monkeypatch, initialized_vault, command, "hip-h", *extra) == 1  # pytest's stdin isn't a TTY
    assert "terminal" in capsys.readouterr().err and color(initialized_vault, "hip-h") == canvas.BACKLOG
