"""Writing the yolo state (cod-yolo-runner, part 1)."""
import json

import pytest

from histos import yolo
from histos.errors import HistosError


def state(**kw):
    s = {"version": 1, "session_id": yolo.new_session_id(), "status": "running", "started_at": yolo.now(),
         "started_by": "human", "branch": "yolo", "roles": {"orchestrator": [], "builder": [], "reviewer": []},
         "run": True}
    s.update(kw)
    return s


def test_save_load_and_archive(initialized_vault):
    v = initialized_vault
    s = state()
    yolo.card_entry(s, "cod-a")["builders"].append(yolo.next_identity(s, "claude", "builder"))
    yolo.save(v, s)
    session = yolo.load(v)
    assert session.running and session.builders_of("cod-a") == {"claude:build:1"}
    assert session.role_of("claude:build:1") == "builder" and session.state["updated_at"]

    target = yolo.archive(v, s)
    assert yolo.load(v) is None and json.loads(target.read_text(encoding="utf-8"))["session_id"] == s["session_id"]


def test_identities_count_per_worker_and_role():
    s = state()
    assert yolo.next_identity(s, "claude", "builder") == "claude:build:1"
    assert yolo.next_identity(s, "claude", "builder") == "claude:build:2"
    assert yolo.next_identity(s, "claude", "reviewer") == "claude:review:1"
    assert s["roles"]["builder"] == ["claude:build:1", "claude:build:2"]


def test_without_run_the_human_declares_builders_and_reviewers(initialized_vault):
    v = initialized_vault
    yolo.save(v, state(run=False))  # the schema allows it...
    with pytest.raises(HistosError, match="at least one builder"):
        yolo.load(v)                # ...but a session without --run needs them


def test_an_invalid_state_is_never_written(initialized_vault):
    with pytest.raises(HistosError, match="invalid yolo state"):
        yolo.save(initialized_vault, state(branch="main"))
    assert not yolo.state_path(initialized_vault).exists()


def test_parked_ids():
    s = state(parked=[{"card": "cod-a", "reason": "no_worker"}])
    assert yolo.parked_ids(s) == {"cod-a"}
