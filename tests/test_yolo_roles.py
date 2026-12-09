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


# --- agent review: the hard builder != reviewer block -----------------------------------------

def snapshot(vault):
    """Everything a refused review must leave byte for byte as it was."""
    files = [vault / "project.canvas", vault / ".histos" / "events.jsonl"]
    files += sorted((vault / "content").glob("*.md")) + sorted((vault / "proposals").glob("*.md"))
    return {str(f): f.read_bytes() for f in files if f.exists()}


def review(monkeypatch, vault, card_id, reviewer, *extra):
    return run(monkeypatch, vault, "yolo", "review", card_id, "--reviewer", reviewer, *extra)


@pytest.fixture
def yolo_card(initialized_vault, monkeypatch, tmp_path):
    """A running yolo session and card 'a' proposed by builder b1, with 'b' depending on it."""
    v = initialized_vault
    write_state(v, cards={"a": {"builders": ["b1"]}})
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "add-card", "b", "--title", "B", "--depends-on", "a", "--authorized")
    proposed_card(monkeypatch, v, tmp_path, worker="b1")
    return v


def test_a_reviewer_approves_a_card_it_did_not_build(yolo_card, monkeypatch):
    v = yolo_card
    assert review(monkeypatch, v, "a", "r1", "--approve") == 0
    data = canvas.load(v)
    assert canvas.find_card(data, "a")["color"] == canvas.APPROVED
    assert canvas.find_card(data, "b")["color"] == canvas.BACKLOG  # dependents unblock as with approve
    assert meta_of(v, "a")["approved_by"] == "agent:r1"
    approved = log(v)[-1]
    assert approved["event"] == "approved" and approved["actor"] == "agent"
    assert approved["data"]["approved_by"] == "agent:r1"


def test_a_reviewer_rejects_with_feedback(yolo_card, monkeypatch):
    v = yolo_card
    assert review(monkeypatch, v, "a", "r1", "--reject", "--feedback", "tests missing") == 0
    assert canvas.find_card(canvas.load(v), "a")["color"] == canvas.BACKLOG
    rejected = log(v)[-1]
    assert rejected["actor"] == "agent"
    assert rejected["data"] == {"feedback": "tests missing", "rejected_by": "agent:r1"}


def test_human_approve_still_works_during_a_session(yolo_card, monkeypatch):
    assert run(monkeypatch, yolo_card, "approve", "a") == 0
    assert meta_of(yolo_card, "a")["approved_by"] == "human"


@pytest.mark.parametrize("reviewer, extra, why", [
    ("b1", ["--approve"], "is the session's builder"),   # the builder itself: not a reviewer
    ("o1", ["--approve"], "is the session's orchestrator"),
    ("b2", ["--approve"], "is the session's builder"),
    ("stranger", ["--approve"], "isn't one of the session's identities"),
    ("  ", ["--approve"], "say who reviews"),
    ("r1", ["--reject"], "needs --feedback"),
    ("r1", ["--reject", "--feedback", "   "], "needs --feedback"),
])
def test_refused_reviews_write_nothing(yolo_card, monkeypatch, capsys, reviewer, extra, why):
    before = snapshot(yolo_card)
    assert review(monkeypatch, yolo_card, "a", reviewer, *extra) == 1
    assert why in capsys.readouterr().err
    assert snapshot(yolo_card) == before


def test_no_session_no_agent_review(yolo_card, monkeypatch, capsys):
    yolo.state_path(yolo_card).unlink()
    before = snapshot(yolo_card)
    assert review(monkeypatch, yolo_card, "a", "r1", "--approve") == 1
    assert "no yolo session is running" in capsys.readouterr().err
    assert snapshot(yolo_card) == before


@pytest.mark.parametrize("status", ["stopped", "finished"])
def test_a_stopped_session_allows_no_agent_review(yolo_card, monkeypatch, status):
    write_state(yolo_card, status=status, cards={"a": {"builders": ["b1"]}})
    assert review(monkeypatch, yolo_card, "a", "r1", "--approve") == 1
    assert canvas.find_card(canvas.load(yolo_card), "a")["color"] == canvas.PENDING_REVIEW


def test_a_builder_replaced_by_takeover_still_cannot_review(initialized_vault, monkeypatch, tmp_path):
    """b2 built first, b1 took over: b2 is still hands-on, even if it becomes a reviewer later."""
    v = initialized_vault
    write_state(v, roles={"orchestrator": ["o1"], "builder": ["b1"], "reviewer": ["r1", "b2"]})
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "assign", "a", "--worker", "b2")
    run(monkeypatch, v, "assign", "a", "--worker", "b1", "--takeover")
    run(monkeypatch, v, "propose", "a", "--file", draft(tmp_path))
    assert review(monkeypatch, v, "a", "b2", "--approve") == 1
    assert review(monkeypatch, v, "a", "r1", "--approve") == 0


def test_builders_recorded_by_the_session_cannot_review(initialized_vault, monkeypatch, tmp_path):
    """The session remembers a builder from before a resume, even with no event naming it."""
    v = initialized_vault
    write_state(v, roles={"orchestrator": [], "builder": ["b1"], "reviewer": ["r1", "r2"]},
                cards={"a": {"builders": ["r2"]}})
    proposed_card(monkeypatch, v, tmp_path, worker="b1")
    assert review(monkeypatch, v, "a", "r2", "--approve") == 1


def test_an_earlier_rejected_cycle_does_not_bar_a_reviewer(initialized_vault, monkeypatch, tmp_path):
    """Only who worked on the card since it last went back to the Backlog is hands-on."""
    v = initialized_vault
    write_state(v, roles={"orchestrator": [], "builder": ["b1"], "reviewer": ["r1"]})
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "assign", "a", "--worker", "sub-old")
    run(monkeypatch, v, "propose", "a", "--file", draft(tmp_path))
    run(monkeypatch, v, "reject", "a", "--feedback", "redo")
    proposed_card(monkeypatch, v, tmp_path, worker="b1")
    from histos import operations as ops
    assert "sub-old" not in ops.hands_on(v, "a", meta_of(v, "a"), yolo.active_session(v))
    assert review(monkeypatch, v, "a", "r1", "--approve") == 0


def test_no_passing_evals_no_agent_review(yolo_card, monkeypatch, capsys):
    path = yolo_card / "content" / "a.md"
    meta, body = frontmatter.read(path)
    del meta["eval_results"]
    frontmatter.write(path, meta, body)
    assert review(monkeypatch, yolo_card, "a", "r1", "--approve") == 1
    assert "no passing evals" in capsys.readouterr().err


def test_content_changed_behind_histos_blocks_agent_review(yolo_card, monkeypatch, capsys):
    path = yolo_card / "content" / "b.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nhand edit\n", encoding="utf-8")
    assert review(monkeypatch, yolo_card, "a", "r1", "--approve") == 1
    assert "changed behind histos" in capsys.readouterr().err
    assert canvas.find_card(canvas.load(yolo_card), "a")["color"] == canvas.PENDING_REVIEW


def test_a_card_without_a_pending_proposal_cannot_be_reviewed(initialized_vault, monkeypatch):
    v = initialized_vault
    write_state(v)
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    assert review(monkeypatch, v, "a", "r1", "--approve") == 1
    assert review(monkeypatch, v, "zz", "r1", "--approve") == 1


def test_review_needs_exactly_one_decision(yolo_card, monkeypatch):
    with pytest.raises(SystemExit):
        review(monkeypatch, yolo_card, "a", "r1")
    with pytest.raises(SystemExit):
        review(monkeypatch, yolo_card, "a", "r1", "--approve", "--reject")


# --- what the human sees: status, report, doctor, undo -----------------------------------------

def test_status_singles_out_agent_approvals(yolo_card, monkeypatch, capsys, tmp_path):
    v = yolo_card
    review(monkeypatch, v, "a", "r1", "--approve")
    run(monkeypatch, v, "assign", "b", "--worker", "b2")
    run(monkeypatch, v, "propose", "b", "--file", draft(tmp_path))
    run(monkeypatch, v, "approve", "b")
    capsys.readouterr()
    assert run(monkeypatch, v, "status") == 0
    out = capsys.readouterr().out
    assert "Approved (2, 1 by agents)" in out
    line_a = next(line for line in out.splitlines() if line.startswith("  - a "))
    line_b = next(line for line in out.splitlines() if line.startswith("  - b "))
    assert "approved by agent:r1" in line_a
    assert "approved by" not in line_b

    groups = {g.label: g for g in operations.get_status(v).groups}
    assert {c.id: c.approved_by for c in groups["Approved"].cards} == {"a": "agent:r1", "b": "human"}
    assert all(c.approved_by is None for g in groups.values() if g.label != "Approved" for c in g.cards)


def test_status_without_agent_approvals_is_unchanged(initialized_vault, monkeypatch, capsys, tmp_path):
    proposed_card(monkeypatch, initialized_vault, tmp_path)
    run(monkeypatch, initialized_vault, "approve", "a")
    capsys.readouterr()
    run(monkeypatch, initialized_vault, "status")
    out = capsys.readouterr().out
    assert "Approved (1)" in out and "by agents" not in out and "approved by" not in out


def test_report_shows_who_approved(yolo_card, monkeypatch, tmp_path):
    v = yolo_card
    review(monkeypatch, v, "a", "r1", "--approve")
    assert run(monkeypatch, v, "report", "--output", "REPORT.md") == 0
    text = (v / "REPORT.md").read_text(encoding="utf-8")
    assert "| Card | Estimated | Actual | Error | Ratio | Within p80 | Approved by |" in text
    assert "### By Approver" in text
    approver = text.split("### By Approver")[1].split("##")[0]
    assert "| agent:r1 | 1 |" in approver


def test_report_without_agent_approvals_has_no_approver_table(initialized_vault, monkeypatch, tmp_path):
    proposed_card(monkeypatch, initialized_vault, tmp_path)
    run(monkeypatch, initialized_vault, "approve", "a")
    assert run(monkeypatch, initialized_vault, "report", "--output", "REPORT.md") == 0
    text = (initialized_vault / "REPORT.md").read_text(encoding="utf-8")
    assert "### By Approver" not in text
    assert "| a |" in text and "| human |" in text  # the accuracy table still says who approved


def test_doctor_flags_an_agent_approval_missing_from_the_log(yolo_card, monkeypatch):
    from histos import doctor

    v = yolo_card
    review(monkeypatch, v, "a", "r1", "--approve")
    finding = next(f for f in doctor.diagnose(v).findings if f.check == "agent_approvals")
    assert finding.status == "ok"
    path = v / "content" / "a.md"
    meta, body = frontmatter.read(path)
    meta["approved_by"] = "agent:someone-else"
    frontmatter.write(path, meta, body)
    finding = next(f for f in doctor.diagnose(v).findings if f.check == "agent_approvals")
    assert finding.status == "warn" and "a" in finding.message


@pytest.mark.parametrize("extra", [["--approve"], ["--reject", "--feedback", "no"]])
def test_undo_never_reverts_a_yolo_decision(yolo_card, monkeypatch, extra):
    v = yolo_card
    assert review(monkeypatch, v, "a", "r1", *extra) == 0
    before = snapshot(v)
    assert run(monkeypatch, v, "undo") == 1
    assert snapshot(v) == before
