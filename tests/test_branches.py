"""Arrows with a condition: which branch of the plan goes on, and what the other one becomes."""
import json

import pytest
from conftest import run

from histos import branches, canvas, frontmatter, metrics, operations, plans, validation

G, B, W, N = canvas.APPROVED, canvas.BLOCKED, canvas.BACKLOG, canvas.BRANCH_NOT_TAKEN


def board(edges, approved=(), **colors):
    ids = sorted({c for e in edges for c in e[:2]})
    nodes = [{"id": c, "type": "file", "x": 0, "y": 0, "width": 280, "height": 100, "file": f"content/{c}.md",
              "color": colors.get(c, G if c in approved else B)} for c in ids]
    data = {"nodes": nodes, "edges": []}
    for a, b, *label in edges:
        canvas.add_edge(data, a, b, *label)
    return data


def after(data, **answers):
    branches.derive(data, answers)
    assert validation.validate_all(data) == []
    return {c["id"]: c["color"] for c in canvas.cards(data)}


FORK = [("m", "a", "if yes"), ("m", "b", "if no"), ("a", "end"), ("b", "end")]


@pytest.mark.parametrize("answer, expected", [
    (None, {"a": B, "b": B, "end": B}), ("yes", {"a": W, "b": N, "end": B}),
    ("no", {"a": N, "b": W, "end": B}), ("inconclusive", {"a": N, "b": N, "end": N})])
def test_the_answer_chooses_the_branch(answer, expected):
    got = after(board(FORK, approved=["m"]), **({"m": answer} if answer else {}))
    assert {k: got[k] for k in expected} == expected


def test_where_two_branches_meet_the_one_not_taken_doesnt_block():
    assert after(board(FORK, approved=["m", "b"]), m="no")["end"] == W


def test_a_card_that_needed_the_other_branch_isnt_taken_either():
    # end needs what `a` makes; tool is approved, but it isn't an alternative to it.
    got = after(board([("m", "a", "if yes"), ("a", "end"), ("tool", "end")], approved=["m", "tool"]), m="no")
    assert got["end"] == N


def test_a_direct_arrow_is_the_other_side_too():
    edges = [("m", "a", "if yes"), ("a", "end"), ("m", "end", "if no")]
    assert after(board(edges, approved=["m"]), m="no")["end"] == W
    assert after(board(edges, approved=["m"]), m="yes")["end"] == B
    assert after(board(edges, approved=["m", "a"]), m="yes")["end"] == W


NESTED = [("m", "n", "if yes"), ("n", "a", "if yes"), ("n", "b", "if no"), ("m", "c", "if no"),
          ("a", "end"), ("b", "end"), ("c", "end")]


@pytest.mark.parametrize("answers, done", [({"m": "yes", "n": "no"}, ["m", "n", "b"]), ({"m": "no"}, ["m", "c"])])
def test_branches_inside_branches_meet_again(answers, done):
    assert after(board(NESTED, approved=done), **answers)["end"] == W


def test_several_answers_open_the_same_arrow():
    data = board([("m", "a", canvas.condition_label(["inconclusive", "no"]))], approved=["m"])
    assert data["edges"][0]["label"] == "if no or inconclusive"
    assert after(data, m="inconclusive")["a"] == W and after(data, m="yes")["a"] == N
    assert after(data, m="no")["a"] == W  # and back, if it's measured again


def test_a_discarded_card_answers_no():
    got = after(board([("h", "a"), ("h", "plan-b", "if no"), ("a", "z")], h=canvas.DISCARDED))
    assert got == {"h": canvas.DISCARDED, "a": N, "z": N, "plan-b": W}


def test_frozen_and_explored_hold_what_comes_after():
    assert after(board([("f", "a")], f=canvas.FROZEN))["a"] == B
    got = after(board([("e", "a"), ("e", "x", "explore")], e=canvas.EXPLORED))
    assert got["a"] == B and got["x"] == W


def test_other_labels_are_the_humans_and_change_nothing():
    for label in ("no", "if it rains", "if yes or maybe", "see notes"):
        assert after(board([("m", "a", label)], approved=["m"]))["a"] == W


def test_work_under_way_on_a_branch_not_taken_stops():
    assert after(board([("m", "a", "if yes")], approved=["m"], a=canvas.IN_PROGRESS), m="no")["a"] == N


def test_arrange_keeps_the_conditions_and_moves_the_cards():
    data = board([*FORK, ("m", "end"), ("p", "q"), ("q", "r"), ("p", "r")], approved=["m"])
    canvas.arrange(data, set_aside_done=True, prune_redundant=True)
    kept = {(e["fromNode"], e["toNode"]): e.get("label") for e in data["edges"]}
    assert kept[("m", "a")] == "if yes" and kept[("m", "b")] == "if no"
    assert ("m", "end") in kept       # through a branch: that longer path may not be taken
    assert ("p", "r") not in kept     # the usual redundant arrow still goes
    boxes = [(c["x"], c["y"], c["width"], c["height"]) for c in canvas.cards(data)]
    assert not any(x < X + W2 and X < x + w and y < Y + H and Y < y + h for i, (x, y, w, h) in enumerate(boxes)
                   for X, Y, W2, H in boxes[i + 1:])


def test_older_boards_get_the_new_blue(initialized_vault, monkeypatch):
    run(monkeypatch, initialized_vault, "add-card", "cod-a", "--title", "a")
    path = initialized_vault / canvas.CANVAS_FILENAME
    raw = json.loads(path.read_text(encoding="utf-8"))
    canvas.find_card(raw, "cod-a")["color"] = "2"
    path.write_text(json.dumps(raw), encoding="utf-8")
    log_before = (initialized_vault / ".histos" / "colors.json")
    log_before.write_text('{"cod-a": "2"}', encoding="utf-8")
    assert canvas.find_card(canvas.load(initialized_vault), "cod-a")["color"] == canvas.IN_PROGRESS
    assert run(monkeypatch, initialized_vault, "unassign", "cod-a", "--takeover") == 0
    log = (initialized_vault / ".histos" / "events.jsonl").read_text(encoding="utf-8")
    assert "seen_outside_histos" not in log  # a new shade isn't somebody moving the card


def test_from_the_commands(initialized_vault, monkeypatch, capsys, tmp_path):
    def h(*argv):
        return run(monkeypatch, initialized_vault, *argv)
    for c in ("dec-q", "dec-b"):
        h("add-card", c, "--title", c)
    assert h("add-card", "dec-a", "--title", "a", "--depends-on", "dec-q", "--if", "yes", "--authorized") == 0
    assert h("link", "dec-b", "--depends-on", "dec-q", "--if", "no", "inconclusive", "--authorized") == 0
    assert h("link", "dec-b", "--if", "no", "--authorized") == 1
    h("assign", "dec-q", "--worker", "parent")
    draft = tmp_path / "d.md"
    draft.write_text("# q\n\nIt does.\n", encoding="utf-8")
    assert h("propose", "dec-q", "--file", str(draft)) == 0
    capsys.readouterr()
    assert h("approve", "dec-q") == 1
    assert "--outcome" in capsys.readouterr().err
    assert h("approve", "dec-q", "--outcome", "no") == 0
    colors = {c["id"]: c["color"] for c in canvas.cards(canvas.load(initialized_vault))}
    assert colors["dec-a"] == N and colors["dec-b"] == W
    assert h("assign", "dec-a") == 1
    assert h("validate") == 0
    assert metrics.from_vault(initialized_vault).open_cards == 1
    capsys.readouterr()
    h("status")
    out = capsys.readouterr().out
    assert "Branch not taken (1)" in out and "= no" in out and "Frozen" not in out


PLAN = """
summary: Two ways.
cards:
  - {id: med-m, title: M, done_when: Histos has measured the real case}
  - {id: cod-a, title: A, done_when: The first way works with its tests, depends_on: [med-m], if: {med-m: yes}}
  - {id: cod-b, title: B, done_when: The second way works with its tests, depends_on: [med-m], if: {med-m: [no, inconclusive]}}
"""


def test_a_plan_brings_its_branches(initialized_vault):
    plans.propose(initialized_vault, PLAN)
    assert plans.pending(initialized_vault).cards[1].shown_dependencies() == ["med-m (if yes)"]
    plans.approve(initialized_vault)
    labels = {e["toNode"]: e["label"] for e in canvas.load(initialized_vault)["edges"]}
    assert labels == {"cod-a": "if yes", "cod-b": "if no or inconclusive"}


@pytest.mark.parametrize("bad", ["{med-x: yes}", "{med-m: maybe}", "[med-m]"])
def test_a_plan_with_a_bad_condition_is_refused(bad):
    with pytest.raises(canvas.HistosError, match="'if'"):
        plans.parse(PLAN.replace("{med-m: yes}", bad))


def test_the_outcome_is_only_read_from_the_card(initialized_vault, monkeypatch):
    run(monkeypatch, initialized_vault, "add-card", "dec-q", "--title", "q")
    run(monkeypatch, initialized_vault, "add-card", "dec-a", "--title", "a", "--depends-on", "dec-q", "--if", "yes", "--authorized")
    data = canvas.load(initialized_vault)
    path = initialized_vault / "content" / "dec-q.md"
    meta, body = frontmatter.read(path)
    frontmatter.write(path, {**meta, "outcome": "perhaps"}, body)
    assert branches.outcomes(initialized_vault, data) == {}
    assert operations.get_status(initialized_vault)
