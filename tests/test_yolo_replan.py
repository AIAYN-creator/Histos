"""yolo start --allow-replan and yolo replan: the orchestrator changes the board, within limits."""
import json

import pytest
from conftest import run

from histos import canvas, events, frontmatter, metrics, notify, operations, yolo
from histos.commands import yolo as yolo_cmd
from test_yolo_commands import repo, start  # noqa: F401  (repo is a fixture)


@pytest.fixture
def vault(initialized_vault, monkeypatch):
    """hip-h (human_only) <- cod-a <- cod-b, and dec-c on its own."""
    monkeypatch.setattr(yolo_cmd, "CONFIRM", lambda v: True)
    operations.add_config(initialized_vault)
    config = initialized_vault / "histos.config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + '\nhuman_only: ["hip-*"]\n', encoding="utf-8")
    for c, *deps in (("hip-h",), ("cod-a", "hip-h"), ("cod-b", "cod-a"), ("dec-c",)):
        extra = ["--depends-on", *deps, "--authorized"] if deps else []
        assert run(monkeypatch, initialized_vault, "add-card", c, "--title", c, *extra) == 0
    return initialized_vault


@pytest.fixture
def session(vault, monkeypatch, repo):  # noqa: F811
    assert start(monkeypatch, vault, repo, "--allow-replan", "5") == 0
    return vault


def replan(monkeypatch, vault, card, *what, who="o1", reason="the pilot says so"):
    return run(monkeypatch, vault, "yolo", "replan", card, "--as", who, "--reason", reason, *what)


def new(monkeypatch, vault, card, *extra):
    return replan(monkeypatch, vault, card, "--new", "--title", card, "--done-when", "It holds", *extra)


def board(vault):
    data = canvas.load(vault)
    return ({c["id"]: c["color"] for c in canvas.cards(data)},
            {(e["fromNode"], e["toNode"]) for e in canvas.dependency_edges(data)})


def made(vault):
    return yolo.load(vault).state["replan"]["changes"]


def test_refused_without_the_flag(vault, monkeypatch, repo, capsys):  # noqa: F811
    assert new(monkeypatch, vault, "cod-n") == 1  # no session at all
    start(monkeypatch, vault, repo)
    before = board(vault)
    capsys.readouterr()
    assert new(monkeypatch, vault, "cod-n") == 1
    assert "--allow-replan" in capsys.readouterr().err and board(vault) == before


def test_not_with_run_nor_with_no_changes(vault, monkeypatch, repo, capsys):  # noqa: F811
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
    before = board(session)
    assert replan(monkeypatch, session, "dec-c", "--retire", who=who) == 1
    assert board(session) == before and made(session) == []


def test_not_in_a_stopped_session(session, monkeypatch):
    run(monkeypatch, session, "yolo", "stop")
    assert replan(monkeypatch, session, "dec-c", "--retire") == 1


def test_a_reason_is_needed(session, monkeypatch):
    assert replan(monkeypatch, session, "dec-c", "--retire", reason="  ") == 1


def test_new_card_enters_the_session(session, monkeypatch, capsys):
    assert new(monkeypatch, session, "dec-n", "--depends-on", "dec-c") == 0
    colors, edges = board(session)
    assert colors["dec-n"] == canvas.BLOCKED and ("dec-c", "dec-n") in edges
    assert replan(monkeypatch, session, "dec-n", "--remove", "dec-c") == 0
    assert replan(monkeypatch, session, "dec-c", "--retire") == 0
    capsys.readouterr()
    run(monkeypatch, session, "yolo", "next", "--as", "b1")
    assert capsys.readouterr().out.split()[0] == "build"
    assert [c["action"] for c in made(session)] == ["add", "unlink", "retire"]
    assert [e["data"]["action"] for e in events.read(session) if e["event"] == "yolo_replanned"] == ["add", "unlink", "retire"]


def test_new_card_needs_a_free_id_and_done_when(session, monkeypatch):
    assert replan(monkeypatch, session, "dec-n", "--new", "--title", "x") == 1
    assert new(monkeypatch, session, "dec-c") == 1
    assert new(monkeypatch, session, "dec-n", "--depends-on", "nope") == 1
    assert replan(monkeypatch, session, "dec-c", "--retire") == 0
    assert new(monkeypatch, session, "dec-c") == 1  # a retired card keeps its id, and its .md
    assert "# dec-c" in (session / "content" / "dec-c.md").read_text(encoding="utf-8")


def test_link_refuses_a_cycle_and_blocks(session, monkeypatch):
    assert replan(monkeypatch, session, "cod-a", "--depends-on", "cod-b") == 1
    assert replan(monkeypatch, session, "dec-c", "--depends-on", "cod-b") == 0
    assert board(session)[0]["dec-c"] == canvas.BLOCKED


def test_retired_cards_are_kept(session, monkeypatch):
    assert replan(monkeypatch, session, "cod-a", "--retire") == 1  # cod-b depends on it
    assert replan(monkeypatch, session, "cod-b", "--retire") == 0
    assert replan(monkeypatch, session, "cod-a", "--retire") == 0
    colors, edges = board(session)
    assert set(colors) == {"hip-h", "dec-c"} and edges == set()
    kept = json.loads((session / "retired.canvas").read_text(encoding="utf-8"))
    assert [n["id"] for n in kept["nodes"]] == ["cod-b", "cod-a"]
    meta, _ = frontmatter.read(session / "content" / "cod-a.md")
    assert "the pilot says so" in meta["status_note"]
    assert run(monkeypatch, session, "validate") == 0
    # A report with the archived cards doesn't count them as finished work.
    assert "cod-a" not in str(metrics.from_vault(session, include_archived=True))


def test_human_only_cards_cant_be_retired_nor_skipped(session, monkeypatch, capsys):
    before = board(session)
    assert replan(monkeypatch, session, "hip-h", "--retire") == 1
    assert replan(monkeypatch, session, "cod-a", "--remove", "hip-h") == 1
    assert replan(monkeypatch, session, "cod-b", "--remove", "cod-a") == 1  # hip-h holds it through cod-a
    assert "hip-h" in capsys.readouterr().err and board(session) == before
    assert replan(monkeypatch, session, "cod-b", "--depends-on", "hip-h") == 0
    assert replan(monkeypatch, session, "cod-b", "--remove", "cod-a") == 0  # still behind it


def test_loosening_human_only_halfway_changes_nothing(session, monkeypatch):
    config = session / "histos.config.yaml"
    config.write_text(config.read_text(encoding="utf-8").replace('human_only: ["hip-*"]', ""), encoding="utf-8")
    assert replan(monkeypatch, session, "cod-a", "--remove", "hip-h") == 1


def test_once_the_human_approved_the_gate_it_can_go(session, monkeypatch):
    data = canvas.load(session)
    canvas.find_card(data, "hip-h")["color"] = canvas.APPROVED
    canvas.save(session, data)
    assert replan(monkeypatch, session, "cod-a", "--remove", "hip-h") == 0


def test_work_under_way_isnt_touched(session, monkeypatch):
    run(monkeypatch, session, "assign", "dec-c", "--worker", "b1")
    for what in (["--retire"], ["--depends-on", "cod-a"]):
        assert replan(monkeypatch, session, "dec-c", *what) == 1
    run(monkeypatch, session, "yolo", "park", "dec-c", "--as", "b1", "--reason", "needs the human")
    assert replan(monkeypatch, session, "dec-c", "--retire") == 1  # set aside for the human


def test_a_rejected_card_cant_be_swapped_for_a_softer_copy(session, monkeypatch, tmp_path, capsys):
    draft = tmp_path / "draft.md"
    draft.write_text("# C\n\nA proposal with enough words to pass the evals of this vault.\n", encoding="utf-8")
    run(monkeypatch, session, "assign", "dec-c", "--worker", "b1")
    assert run(monkeypatch, session, "propose", "dec-c", "--file", str(draft)) == 0
    assert run(monkeypatch, session, "yolo", "review", "dec-c", "--reviewer", "r1", "--reject", "--feedback", "no") == 0
    run(monkeypatch, session, "unassign", "dec-c")
    assert board(session)[0]["dec-c"] == canvas.BACKLOG
    capsys.readouterr()
    assert replan(monkeypatch, session, "dec-c", "--retire") == 1
    assert "1 rejected or failed attempt(s)" in capsys.readouterr().err
    assert "dec-c" in board(session)[0] and made(session) == []


@pytest.mark.parametrize("event", ["rejected", "proposal_refused", "output_rejected"])
def test_every_kind_of_failed_attempt_counts(session, monkeypatch, event):
    monkeypatch.setattr(events, "read", lambda *a, **k: [{"event": event, "card": "dec-c", "ts": "2099-01-01T00:00:00Z"}])
    assert replan(monkeypatch, session, "dec-c", "--retire") == 1


def test_the_limit(session, monkeypatch, capsys):
    for n in range(5):
        assert new(monkeypatch, session, f"dec-{n}") == 0
    capsys.readouterr()
    assert new(monkeypatch, session, "dec-5") == 1
    assert "5 board changes" in capsys.readouterr().err
    run(monkeypatch, session, "yolo", "stop")
    assert run(monkeypatch, session, "yolo", "resume", "--allow-replan", "6") == 0
    assert new(monkeypatch, session, "dec-5") == 0 and len(made(session)) == 6
    assert new(monkeypatch, session, "dec-6") == 1


def test_one_change_at_a_time(session, monkeypatch):
    for what in ([], ["--retire", "--depends-on", "cod-a"], ["--retire", "--title", "x"]):
        assert replan(monkeypatch, session, "dec-c", *what) == 1
    assert made(session) == []


def test_the_human_sees_every_change(session, monkeypatch, capsys):
    monkeypatch.chdir(session)
    assert replan(monkeypatch, session, "dec-c", "--retire") == 0
    capsys.readouterr()
    run(monkeypatch, session, "yolo", "status")
    out = capsys.readouterr().out
    assert "board changes: 1 of 5" in out and "the pilot says so" in out
    sent = []
    monkeypatch.setattr(notify, "notify", lambda title, message, **kw: sent.append(message))
    run(monkeypatch, session, "yolo", "stop", "--finish")
    assert "1 board changes" in sent[0]
    capsys.readouterr()
    run(monkeypatch, session, "yolo", "status")
    assert "retired dec-c" in capsys.readouterr().out


def test_undo_leaves_it_alone(session, monkeypatch):
    replan(monkeypatch, session, "dec-c", "--retire")
    assert run(monkeypatch, session, "undo") == 1 and "dec-c" not in board(session)[0]


def test_the_state_stays_valid(session, monkeypatch):
    new(monkeypatch, session, "dec-n", "--depends-on", "dec-c")
    assert yolo.validate_state(yolo.load(session).state) == []
