"""The yolo trust model (dec-yolo-trust / cod-yolo-roles): the session state on disk, approved_by,
and agent review with a hard builder != reviewer block."""
import json

import pytest

from histos import canvas, yolo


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
