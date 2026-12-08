"""The yolo trust model (dec-yolo-trust / cod-yolo-roles): the session state on disk, approved_by,
and agent review with a hard builder != reviewer block."""
import json

import pytest

from conftest import run

from histos import canvas, frontmatter, operations, validation, yolo


def write_state(vault, *, status="running", roles=None, cards=None, **extra):
    """A yolo state as the runner would write it (the runner itself is cod-yolo-runner)."""
    state = {
        "version": 1,
        "session_id": "20261208-abcd",
        "status": status,
        "stop_reason": None,
        "started_at": "2026-12-08T10:00:00Z",
        "started_by": "human",
        "branch": "yolo",
        "roles": roles or {"orchestrator": ["o1"], "builder": ["b1", "b2"], "reviewer": ["r1"]},
        "cards": cards or {},
    }
    state.update(extra)
    path = yolo.state_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding="utf-8")
    return path


# --- the session state -------------------------------------------------------------------------

def test_no_state_file_means_no_session(tmp_path):
    assert yolo.load(tmp_path) is None
    assert yolo.active_session(tmp_path) is None


def test_running_session_is_read_with_its_roles(tmp_path):
    write_state(tmp_path, cards={"cod-a": {"builders": ["b1", "b2"]}})
    session = yolo.active_session(tmp_path)
    assert session is not None and session.running
    assert session.role_of("r1") == "reviewer"
    assert session.role_of("b2") == "builder"
    assert session.role_of("o1") == "orchestrator"
    assert session.role_of("nobody") is None
    assert session.role_of("") is None and session.role_of(None) is None
    assert session.builders_of("cod-a") == {"b1", "b2"}
    assert session.builders_of("cod-b") == set()


@pytest.mark.parametrize("status", ["stopped", "finished"])
def test_a_session_that_is_not_running_is_not_active(tmp_path, status):
    write_state(tmp_path, status=status)
    assert yolo.load(tmp_path).status == status
    assert yolo.active_session(tmp_path) is None


def test_unreadable_state_is_an_error_not_no_session(tmp_path):
    path = yolo.state_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(canvas.HistosError, match="can't read the yolo state"):
        yolo.active_session(tmp_path)


def test_unknown_format_version_is_an_error(tmp_path):
    write_state(tmp_path, version=2)
    with pytest.raises(canvas.HistosError, match="format version 2"):
        yolo.load(tmp_path)


def test_one_identity_holds_one_role(tmp_path):
    write_state(tmp_path, roles={"orchestrator": ["o1"], "builder": ["b1"], "reviewer": ["b1"]})
    with pytest.raises(canvas.HistosError, match="'b1' is both builder and reviewer"):
        yolo.load(tmp_path)


@pytest.mark.parametrize("change", [
    {"started_by": "agent"},
    {"branch": "main"},
    {"branch": "master"},
    {"status": "paused"},
    {"roles": {"orchestrator": [], "builder": [], "reviewer": ["r1"]}},
    {"roles": {"orchestrator": [], "builder": ["b 1"], "reviewer": ["r1"]}},
])
def test_schema_rejects_states_the_trust_model_forbids(tmp_path, change):
    write_state(tmp_path, **change)
    with pytest.raises(canvas.HistosError, match="is not valid"):
        yolo.load(tmp_path)


# --- approved_by and proposed_by ---------------------------------------------------------------

def log(vault):
    path = vault / ".histos" / "events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def meta_of(vault, card_id):
    return frontmatter.read(vault / "content" / f"{card_id}.md")[0]


def draft(tmp_path, text="# Draft\n\nSome real content here.\n"):
    path = tmp_path / "draft.md"
    path.write_text(text, encoding="utf-8")
    return str(path)


def proposed_card(monkeypatch, vault, tmp_path, card_id="a", worker="parent"):
    """A card with a pending proposal, built by `worker`."""
    if canvas.find_card(canvas.load(vault), card_id) is None:
        run(monkeypatch, vault, "add-card", card_id, "--title", card_id.upper())
    assert run(monkeypatch, vault, "assign", card_id, "--worker", worker) == 0
    assert run(monkeypatch, vault, "propose", card_id, "--file", draft(tmp_path)) == 0


def test_propose_records_who_proposed(initialized_vault, monkeypatch, tmp_path):
    proposed_card(monkeypatch, initialized_vault, tmp_path, worker="sub-a")
    meta = meta_of(initialized_vault, "a")
    assert meta["proposed_by"] == "sub-a"
    assert "yolo_role" not in meta  # no yolo session


def test_propose_in_a_yolo_session_records_the_builder_role(initialized_vault, monkeypatch, tmp_path):
    write_state(initialized_vault)
    proposed_card(monkeypatch, initialized_vault, tmp_path, worker="b1")
    meta = meta_of(initialized_vault, "a")
    assert (meta["proposed_by"], meta["yolo_role"]) == ("b1", "builder")


def test_propose_refuses_on_a_broken_yolo_state(initialized_vault, monkeypatch, tmp_path):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "assign", "a", "--worker", "b1")
    yolo.state_path(v).write_text("{broken", encoding="utf-8")
    assert run(monkeypatch, v, "propose", "a", "--file", draft(tmp_path)) == 1
    assert canvas.find_card(canvas.load(v), "a")["color"] == canvas.IN_PROGRESS


def test_human_approve_records_approved_by_human(initialized_vault, monkeypatch, tmp_path):
    v = initialized_vault
    proposed_card(monkeypatch, v, tmp_path)
    assert run(monkeypatch, v, "approve", "a") == 0
    assert meta_of(v, "a")["approved_by"] == "human"
    approved = log(v)[-1]
    assert approved["event"] == "approved" and approved["actor"] == "human"
    assert approved["data"]["approved_by"] == "human"


def test_human_reject_records_rejected_by_and_clears_the_proposer(initialized_vault, monkeypatch, tmp_path):
    v = initialized_vault
    write_state(v)
    proposed_card(monkeypatch, v, tmp_path, worker="b1")
    assert run(monkeypatch, v, "reject", "a", "--feedback", "shorter") == 0
    rejected = log(v)[-1]
    assert rejected["data"] == {"feedback": "shorter", "rejected_by": "human"}
    meta = meta_of(v, "a")
    assert "proposed_by" not in meta and "yolo_role" not in meta and "worker" not in meta


def test_cards_approved_before_v4_count_as_human():
    assert operations.approved_by_of({}) == "human"
    assert operations.approved_by_of({"approved_by": "agent:r1"}) == "agent:r1"


@pytest.mark.parametrize("value, ok", [
    ("human", True), ("agent:r1", True), ("agent:yolo-reviewer-1", True),
    ("agent:", False), ("Human", False), ("r1", False), ("agent:r 1", False),
])
def test_frontmatter_schema_checks_approved_by(initialized_vault, monkeypatch, value, ok):
    v = initialized_vault
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    path = v / "content" / "a.md"
    meta, body = frontmatter.read(path)
    meta["approved_by"] = value
    frontmatter.write(path, meta, body)
    errors = validation.validate_frontmatter(v, canvas.load(v))
    assert (errors == []) is ok
