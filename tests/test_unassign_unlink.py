"""histos unassign and histos link --remove (cod-unassign-unlink)."""
import json

from conftest import run

from histos import canvas, events, frontmatter, history

DRAFT = "# A\n\nA real draft with enough words.\n"


def colors(vault):
    data = json.loads((vault / "project.canvas").read_text(encoding="utf-8"))
    return {n["id"]: n.get("color") for n in data["nodes"] if n.get("type") == "file"}


def deps(vault, card_id):
    data = json.loads((vault / "project.canvas").read_text(encoding="utf-8"))
    return {e["fromNode"] for e in data["edges"] if e["toNode"] == card_id}


def approve(monkeypatch, vault, card_id, tmp_path):
    draft = tmp_path.parent / f"{tmp_path.name}-{card_id}.md"
    draft.write_text(DRAFT, encoding="utf-8")
    run(monkeypatch, vault, "assign", card_id, "--worker", "parent")
    run(monkeypatch, vault, "propose", card_id, "--file", str(draft))
    run(monkeypatch, vault, "approve", card_id)


# --- unassign ---

def test_unassign_returns_the_card_to_backlog(initialized_vault, monkeypatch):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "assign", "a", "--worker", "parent")
    assert run(monkeypatch, v, "unassign", "a") == 0
    assert colors(v)["a"] == canvas.BACKLOG
    meta, _ = frontmatter.read(v / "content" / "a.md")
    assert "worker" not in meta and "assigned_to" not in meta
    last = events.read(v)[-1]
    assert last["event"] == "unassigned" and last["data"]["idle"] is True


def test_unassign_refuses_another_workers_card_and_cards_not_in_progress(initialized_vault, monkeypatch):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    assert run(monkeypatch, v, "unassign", "a") == 1  # Backlog
    run(monkeypatch, v, "assign", "a", "--worker", "sub-a")
    assert run(monkeypatch, v, "unassign", "a") == 1  # held by sub-a, not parent
    assert run(monkeypatch, v, "unassign", "a", "--worker", "sub-a") == 0


def test_unassign_with_takeover_lets_go_of_anothers_card(initialized_vault, monkeypatch):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "assign", "a", "--worker", "sub-a")
    assert run(monkeypatch, v, "unassign", "a", "--takeover") == 0
    assert events.read(v)[-1]["data"]["takeover"] is True


def test_unassign_back_to_blocked_when_a_dependency_is_open(initialized_vault, monkeypatch, tmp_path):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "add-card", "b", "--title", "B")
    run(monkeypatch, v, "assign", "b", "--worker", "parent")
    data = json.loads((v / "project.canvas").read_text(encoding="utf-8"))
    canvas.add_edge(data, "a", "b")  # a dependency appears while b is being worked
    (v / "project.canvas").write_text(json.dumps(data), encoding="utf-8")
    run(monkeypatch, v, "unassign", "b")
    assert colors(v)["b"] == canvas.BLOCKED


def test_an_idle_stretch_is_not_counted_but_real_work_is(initialized_vault, monkeypatch, tmp_path):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "assign", "a", "--worker", "parent")
    run(monkeypatch, v, "unassign", "a")
    # rewrite the timestamps so the idle stretch lasts a day
    log = v / ".histos" / "events.jsonl"
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    for e in lines:
        if e["event"] == "assigned":
            e["ts"] = "2026-12-01T00:00:00.000Z"
        if e["event"] == "unassigned":
            e["ts"] = "2026-12-02T00:00:00.000Z"
    log.write_text("".join(json.dumps(e) + "\n" for e in lines), encoding="utf-8")
    approve(monkeypatch, v, "a", tmp_path)
    [s] = history.vault_samples(v)
    assert s.agent_hours < 1  # the idle day is gone; only the real stretch counts


def test_unassign_after_a_proposal_attempt_is_not_idle(initialized_vault, monkeypatch, tmp_path):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "assign", "a", "--worker", "parent")
    bad = tmp_path.parent / f"{tmp_path.name}-bad.md"
    bad.write_text("# A\n\nTODO\n", encoding="utf-8")
    run(monkeypatch, v, "propose", "a", "--file", str(bad))  # refused by the evals: still work
    run(monkeypatch, v, "unassign", "a")
    assert events.read(v)[-1]["data"]["idle"] is False


# --- link --remove ---

def test_remove_takes_the_arrow_away_and_unblocks(initialized_vault, monkeypatch):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "add-card", "b", "--title", "B", "--depends-on", "a", "--authorized")
    assert colors(v)["b"] == canvas.BLOCKED
    assert run(monkeypatch, v, "link", "b", "--remove", "a", "--authorized") == 0
    assert deps(v, "b") == set() and colors(v)["b"] == canvas.BACKLOG
    assert events.read(v)[-1]["event"] == "dependency_removed"


def test_remove_needs_authorization_and_an_existing_dependency(initialized_vault, monkeypatch):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "add-card", "b", "--title", "B", "--depends-on", "a", "--authorized")
    assert run(monkeypatch, v, "link", "b", "--remove", "a") == 1
    assert run(monkeypatch, v, "link", "a", "--remove", "b", "--authorized") == 1
    assert run(monkeypatch, v, "link", "b", "--authorized") == 1  # neither --depends-on nor --remove
    assert deps(v, "b") == {"a"}


def test_remove_an_implied_dependency(initialized_vault, monkeypatch):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "add-card", "b", "--title", "B")
    path = v / "content" / "b.md"
    meta, body = frontmatter.read(path)
    meta["implied_dependencies"] = ["a"]
    frontmatter.write(path, meta, body)
    assert run(monkeypatch, v, "link", "b", "--remove", "a", "--authorized") == 0
    assert "implied_dependencies" not in frontmatter.read(path)[0]


def test_an_approved_card_keeps_approved_dependencies_but_loses_a_mistaken_one(
        initialized_vault, monkeypatch, tmp_path):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "add-card", "b", "--title", "B", "--depends-on", "a", "--authorized")
    approve(monkeypatch, v, "a", tmp_path)
    approve(monkeypatch, v, "b", tmp_path)
    assert run(monkeypatch, v, "link", "b", "--remove", "a", "--authorized") == 1  # both Approved
    run(monkeypatch, v, "add-card", "c", "--title", "C")
    data = json.loads((v / "project.canvas").read_text(encoding="utf-8"))
    canvas.add_edge(data, "c", "b")  # the mistake: an Approved card depending on an open one
    (v / "project.canvas").write_text(json.dumps(data), encoding="utf-8")
    assert run(monkeypatch, v, "link", "b", "--remove", "c", "--authorized") == 0
    assert deps(v, "b") == {"a"} and colors(v)["b"] == canvas.APPROVED


def test_undo_reverts_both(initialized_vault, monkeypatch):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "add-card", "b", "--title", "B", "--depends-on", "a", "--authorized")
    run(monkeypatch, v, "link", "b", "--remove", "a", "--authorized")
    assert run(monkeypatch, v, "undo") == 0
    assert deps(v, "b") == {"a"}
    run(monkeypatch, v, "assign", "a", "--worker", "parent")
    run(monkeypatch, v, "unassign", "a")
    assert run(monkeypatch, v, "undo") == 0
    assert colors(v)["a"] == canvas.IN_PROGRESS
