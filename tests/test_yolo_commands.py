"""yolo start/stop/status/next/park/resume without --run (cod-yolo-runner, part 3)."""
import json
import subprocess

import pytest
from conftest import run

from histos import canvas, events, frontmatter, gitops, lock, operations, yolo
from histos.commands import yolo as yolo_cmd


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    remote, work = tmp_path / "remote.git", tmp_path / "repo"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    for k, v in (("user.email", "h@example.com"), ("user.name", "H"), ("commit.gpgsign", "false")):
        git(work, "config", k, v)
    (work / "README.md").write_text("hi\n", encoding="utf-8")
    git(work, "add", "README.md")
    git(work, "commit", "-q", "-m", "init")
    git(work, "remote", "add", "origin", str(remote))
    git(work, "push", "-q", "origin", "main")
    return work


@pytest.fixture
def vault(initialized_vault, monkeypatch):
    monkeypatch.setattr(yolo_cmd, "CONFIRM", lambda v: True)
    for c in ("cod-a", "dec-b"):
        run(monkeypatch, initialized_vault, "add-card", c, "--title", c)
    return initialized_vault


def start(monkeypatch, vault, repo, *extra):
    return run(monkeypatch, vault, "yolo", "start", "--repo", str(repo), "--budget-tokens", "1000000",
               "--orchestrator", "o1", "--builder", "b1", "--builder", "b2", "--reviewer", "r1", *extra)


def test_start_needs_a_terminal(initialized_vault, monkeypatch, repo):
    assert start(monkeypatch, initialized_vault, repo) == 1  # pytest's stdin isn't a TTY
    assert yolo.load(initialized_vault) is None
    assert gitops.current_branch(repo) == "main"


def test_start_writes_the_state_and_the_branch(vault, monkeypatch, repo):
    assert start(monkeypatch, vault, repo, "--model", "reasoning=Opus 5.5") == 0
    s = yolo.load(vault).state
    assert s["status"] == "running" and s["branch"] == "yolo" and s["models"] == {"reasoning": "Opus 5.5"}
    assert s["base_commit"] == git(repo, "rev-parse", "main") and gitops.current_branch(repo) == "yolo"
    assert [e for e in events.read(vault) if e["event"] == "yolo_started"]
    assert start(monkeypatch, vault, repo) == 1  # one session at a time


@pytest.mark.parametrize("extra, why", [
    (["--branch", "main"], "main"),
    (["--model", "huge=X"], "TIER"),
])
def test_start_refuses(vault, monkeypatch, repo, capsys, extra, why):
    assert start(monkeypatch, vault, repo, *extra) == 1
    assert why in capsys.readouterr().err and yolo.load(vault) is None


def test_start_refuses_a_dirty_repo_and_no_budget(vault, monkeypatch, repo):
    (repo / "dirty").write_text("x", encoding="utf-8")
    assert start(monkeypatch, vault, repo) == 1
    (repo / "dirty").unlink()
    assert run(monkeypatch, vault, "yolo", "start", "--repo", str(repo), "--orchestrator", "o1",
               "--builder", "b1", "--reviewer", "r1") == 1


def test_stop_status_and_finish_need_no_terminal(vault, monkeypatch, repo, capsys):
    start(monkeypatch, vault, repo)
    monkeypatch.setattr(yolo_cmd, "CONFIRM", yolo_cmd._confirm)
    assert run(monkeypatch, vault, "yolo", "stop") == 0
    assert yolo.load(vault).state["stop_reason"] == "human"
    capsys.readouterr()
    assert run(monkeypatch, vault, "yolo", "status") == 0
    assert "stopped (human)" in capsys.readouterr().out
    assert run(monkeypatch, vault, "yolo", "stop", "--finish") == 0
    assert yolo.load(vault) is None and list((vault / ".histos").glob("yolo-*.json"))


def test_next_walks_build_then_review(vault, monkeypatch, repo, capsys, tmp_path):
    start(monkeypatch, vault, repo)
    capsys.readouterr()
    run(monkeypatch, vault, "yolo", "next", "--as", "b1")
    action = capsys.readouterr().out.strip()
    assert action.startswith("build ")
    card = action.split()[1]

    run(monkeypatch, vault, "assign", card, "--worker", "b1")
    draft = tmp_path / "d.md"
    draft.write_text("# Draft\n\nA proposal with enough words here.\n", encoding="utf-8")
    assert run(monkeypatch, vault, "propose", card, "--file", str(draft)) == 0
    capsys.readouterr()
    run(monkeypatch, vault, "yolo", "next", "--as", "r1")
    assert capsys.readouterr().out.strip() == f"review {card}"
    run(monkeypatch, vault, "yolo", "next", "--as", "b1")
    assert not capsys.readouterr().out.strip().startswith(f"review {card}")  # its builder never reviews it


def test_park_by_the_holder_only(vault, monkeypatch, repo):
    start(monkeypatch, vault, repo)
    run(monkeypatch, vault, "assign", "cod-a", "--worker", "b1")
    assert run(monkeypatch, vault, "yolo", "park", "cod-a", "--as", "b2", "--reason", "x") == 1
    assert run(monkeypatch, vault, "yolo", "park", "cod-a", "--as", "b1", "--reason", "needs ARCHITECTURE.md") == 0
    card = canvas.find_card(canvas.load(vault), "cod-a")
    meta = frontmatter.read(canvas.card_file_path(vault, card))[0]
    assert card["color"] == canvas.BACKLOG and "parked" in meta["status_note"]
    assert yolo.parked_ids(yolo.load(vault).state) == {"cod-a"}


def test_resume_hands_cards_over_and_retries_the_push(vault, monkeypatch, repo):
    start(monkeypatch, vault, repo)
    run(monkeypatch, vault, "assign", "dec-b", "--worker", "b1")
    with lock.vault_lock(vault, "t", actor="human"):
        s = yolo.load(vault).state
        s["push_pending"] = True
        yolo.save(vault, s)
    run(monkeypatch, vault, "yolo", "stop")

    assert run(monkeypatch, vault, "yolo", "resume", "--budget-tokens", "2000000") == 0
    s = yolo.load(vault).state
    assert s["status"] == "running" and s["budget"]["tokens"] == 2000000 and s["resumed_at"]
    assert s["cards"]["dec-b"]["builders"] == ["b1", "b2"]
    meta = frontmatter.read(canvas.card_file_path(vault, canvas.find_card(canvas.load(vault), "dec-b")))[0]
    assert meta[operations.WORKER_KEY] == "b2"
    assert s["push_pending"] is False and git(repo, "ls-remote", "origin", "refs/heads/yolo")


def test_resume_stops_on_uncommitted_changes(vault, monkeypatch, repo, capsys):
    start(monkeypatch, vault, repo)
    run(monkeypatch, vault, "yolo", "stop")
    (repo / "half-done.py").write_text("x", encoding="utf-8")
    assert run(monkeypatch, vault, "yolo", "resume") == 1
    assert "nothing was discarded" in capsys.readouterr().err
    assert (repo / "half-done.py").exists()


def test_resume_needs_a_terminal(vault, monkeypatch, repo):
    start(monkeypatch, vault, repo)
    run(monkeypatch, vault, "yolo", "stop")
    monkeypatch.setattr(yolo_cmd, "CONFIRM", yolo_cmd._confirm)
    assert run(monkeypatch, vault, "yolo", "resume") == 1
    assert yolo.load(vault).state["status"] == "stopped"


# --- A session without --run whose only available card is under way (4.0.1) ---

@pytest.fixture
def chain(initialized_vault, monkeypatch, repo, capsys):
    """cod-a, and cod-b blocked by it: while cod-a is under way there is no Backlog at all."""
    monkeypatch.setattr(yolo_cmd, "CONFIRM", lambda v: True)
    run(monkeypatch, initialized_vault, "add-card", "cod-a", "--title", "A")
    run(monkeypatch, initialized_vault, "add-card", "cod-b", "--title", "B", "--depends-on", "cod-a", "--authorized")
    assert start(monkeypatch, initialized_vault, repo) == 0
    capsys.readouterr()
    return initialized_vault


def ask(monkeypatch, vault, capsys, identity):
    capsys.readouterr()
    assert run(monkeypatch, vault, "yolo", "next", "--as", identity) == 0
    return capsys.readouterr().out.strip()


def propose(monkeypatch, vault, tmp_path, card):
    draft = tmp_path / "d.md"
    draft.write_text("# Draft\n\nA proposal with enough words here.\n", encoding="utf-8")
    assert run(monkeypatch, vault, "propose", card, "--file", str(draft)) == 0


def test_next_never_ends_the_session_with_a_card_under_way(chain, monkeypatch, capsys, tmp_path):
    assert ask(monkeypatch, chain, capsys, "o1") == "build cod-a"
    run(monkeypatch, chain, "assign", "cod-a", "--worker", "b1")
    assert yolo.load(chain).state["cards"]["cod-a"]["builders"] == ["b1"]
    assert ask(monkeypatch, chain, capsys, "b1") == "build cod-a"
    for identity in ("o1", "b2", "r1"):
        assert ask(monkeypatch, chain, capsys, identity) == "wait"

    propose(monkeypatch, chain, tmp_path, "cod-a")
    for identity in ("b1", "b2"):
        assert ask(monkeypatch, chain, capsys, identity) == "wait"
    assert ask(monkeypatch, chain, capsys, "o1") == "review cod-a"
    assert ask(monkeypatch, chain, capsys, "r1") == "review cod-a"

    assert run(monkeypatch, chain, "yolo", "review", "cod-a", "--reviewer", "r1", "--approve") == 0
    assert ask(monkeypatch, chain, capsys, "o1") == "build cod-b"
    assert yolo.load(chain).running


def test_a_new_session_picks_up_a_proposal_its_builder_left(chain, monkeypatch, repo, capsys, tmp_path):
    run(monkeypatch, chain, "assign", "cod-a", "--worker", "b1")
    propose(monkeypatch, chain, tmp_path, "cod-a")
    run(monkeypatch, chain, "yolo", "stop", "--finish")
    assert start(monkeypatch, chain, repo) == 0
    assert yolo.load(chain).state["cards"] == {}
    assert ask(monkeypatch, chain, capsys, "b1") == "wait"
    assert ask(monkeypatch, chain, capsys, "r1") == "review cod-a"


def test_a_card_the_orchestrator_built_is_not_offered_to_it_for_review(chain, monkeypatch, capsys, tmp_path):
    run(monkeypatch, chain, "assign", "cod-a", "--worker", "o1")
    propose(monkeypatch, chain, tmp_path, "cod-a")
    assert ask(monkeypatch, chain, capsys, "o1") == "wait"
    assert ask(monkeypatch, chain, capsys, "r1") == "review cod-a"


def test_someone_elses_card_is_not_the_sessions(chain, monkeypatch, capsys, tmp_path):
    """A proposal waiting for the human isn't handed to an agent reviewer, nor keeps yolo open."""
    run(monkeypatch, chain, "assign", "cod-a", "--worker", "parent")
    propose(monkeypatch, chain, tmp_path, "cod-a")
    assert yolo.load(chain).state["cards"] == {}
    assert ask(monkeypatch, chain, capsys, "r1") == "stop waiting_for_human"


def test_three_rejections_park_the_card(chain, monkeypatch, capsys, tmp_path):
    for n in range(3):
        assert ask(monkeypatch, chain, capsys, "o1") == "build cod-a"
        run(monkeypatch, chain, "assign", "cod-a", "--worker", "b1")
        propose(monkeypatch, chain, tmp_path, "cod-a")
        assert run(monkeypatch, chain, "yolo", "review", "cod-a", "--reviewer", "r1", "--reject",
                   "--feedback", f"no {n}") == 0
    capsys.readouterr()
    assert run(monkeypatch, chain, "yolo", "next", "--as", "o1") == 0
    out = capsys.readouterr()
    assert out.out.strip() == "stop waiting_for_human"
    assert "cod-a (parked: rejections); cod-b (blocked by cod-a)" in out.err
    assert yolo.load(chain) is None  # it closes the session, like backlog_empty
    archived = json.loads(next((chain / ".histos").glob("yolo-*.json")).read_text(encoding="utf-8"))
    assert [(p["card"], p["reason"]) for p in archived["parked"]] == [("cod-a", "rejections")]
    assert archived["status"] == "finished" and archived["stop_reason"] == "waiting_for_human"
    assert [x["card"] for x in archived["left"]] == ["cod-a", "cod-b"]


def test_backlog_empty_only_when_every_card_is_approved(chain, monkeypatch, capsys):
    data = canvas.load(chain)
    for card in canvas.cards(data):
        card["color"] = canvas.APPROVED
    canvas.save(chain, data)
    assert run(monkeypatch, chain, "yolo", "next", "--as", "o1") == 0
    out = capsys.readouterr()
    assert out.out.strip() == "stop backlog_empty" and "left for the human" not in out.err


def test_assign_with_a_broken_yolo_state_changes_nothing(chain, monkeypatch, capsys):
    yolo.state_path(chain).write_text("{", encoding="utf-8")
    assert run(monkeypatch, chain, "assign", "cod-a", "--worker", "b1") == 1
    assert "yolo state" in capsys.readouterr().err
    assert canvas.find_card(canvas.load(chain), "cod-a")["color"] == canvas.BACKLOG


# ---- the note of a card yolo set aside (cod-nota-parked) ----

def _meta(vault, card):
    return frontmatter.read(vault / "content" / f"{card}.md")[0]


def _set_note(vault, card, note):
    md = vault / "content" / f"{card}.md"
    meta, body = frontmatter.read(md)
    meta["status_note"] = note
    frontmatter.write(md, meta, body)


def _propose(monkeypatch, vault, tmp_path, card):
    draft = tmp_path / "d.md"
    draft.write_text("# Draft\n\nA proposal with enough words here.\n", encoding="utf-8")
    return run(monkeypatch, vault, "propose", card, "--file", str(draft))


PARKED = "yolo: parked (attempts) -- for the human"


@pytest.mark.parametrize("worker", [["--worker", "parent"], []])
def test_proposing_a_parked_card_again_removes_yolos_note(vault, monkeypatch, tmp_path, worker):
    _set_note(vault, "cod-a", PARKED)
    run(monkeypatch, vault, "assign", "cod-a", *worker)
    assert _meta(vault, "cod-a")["status_note"] == PARKED  # still there while it's worked
    assert _propose(monkeypatch, vault, tmp_path, "cod-a") == 0
    assert _meta(vault, "cod-a")["status_note"] is None


@pytest.mark.parametrize("note, after", [(PARKED, None), ("falta contexto", "falta contexto")])
def test_approving_removes_yolos_note_and_no_other(vault, monkeypatch, tmp_path, note, after):
    run(monkeypatch, vault, "assign", "cod-a")
    assert _propose(monkeypatch, vault, tmp_path, "cod-a") == 0
    _set_note(vault, "cod-a", note)  # parked with its proposal already waiting
    assert run(monkeypatch, vault, "approve", "cod-a") == 0
    assert _meta(vault, "cod-a")["status_note"] == after


def test_context_doesnt_call_yolos_note_a_rejection(vault, monkeypatch, capsys):
    _set_note(vault, "cod-a", PARKED)
    capsys.readouterr()
    run(monkeypatch, vault, "context", "cod-a")
    out = capsys.readouterr().out
    assert f"Note: {PARKED}" in out and "rejected proposal" not in out


def test_doctor_finds_old_notes_and_clear_note_removes_them(vault, monkeypatch, tmp_path, capsys):
    from histos import doctor

    def finding():
        return next(f for f in doctor.diagnose(vault).findings if f.check == "parked_notes")
    run(monkeypatch, vault, "assign", "cod-a")
    _propose(monkeypatch, vault, tmp_path, "cod-a")
    run(monkeypatch, vault, "approve", "cod-a")
    assert finding().status == "ok"
    _set_note(vault, "cod-a", PARKED)
    assert finding().status == "warn" and finding().fix == "histos describe cod-a --clear-note"
    assert run(monkeypatch, vault, "describe", "cod-a", "--clear-note") == 0
    assert finding().status == "ok" and _meta(vault, "cod-a")["status_note"] is None
    assert run(monkeypatch, vault, "undo") == 0
    assert _meta(vault, "cod-a")["status_note"] == PARKED


@pytest.mark.parametrize("note", ["falta contexto", None])
def test_clear_note_refuses_anything_but_yolos_note(vault, monkeypatch, capsys, note):
    _set_note(vault, "cod-a", note)
    assert run(monkeypatch, vault, "describe", "cod-a", "--clear-note", "--text", "x") == 1
    assert "no note from yolo" in capsys.readouterr().err
    meta = _meta(vault, "cod-a")
    assert meta["status_note"] == note and meta["description"] != "x"
