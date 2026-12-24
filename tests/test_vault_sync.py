"""The vault in its own git repository, and its read-only copies (cod-vault-sync)."""
import json
import shlex
import shutil
import subprocess
import time

import pytest
from conftest import run
from test_yolo_run import Fake, env, git, go  # noqa: F401 -- env is a fixture

from histos import canvas, cli, config, doctor, mirror, operations, vault_sync, yolo
from histos.commands import yolo as yolo_cmd


def files(folder):
    return {p.relative_to(folder).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in folder.rglob("*") if p.is_file() and ".git/" not in p.relative_to(folder).as_posix()}


@pytest.fixture
def synced(env, tmp_path):  # noqa: F811
    """The usual yolo project, with the vault in a repository of its own."""
    vault, repo, usage = env
    path = config.config_path(vault)
    path.write_text(path.read_text(encoding="utf-8") + "\nsync: {git: true}\n", encoding="utf-8")
    remote = tmp_path / "vault.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(remote)], check=True)
    git(vault, "init", "-q", "-b", "main")
    for k, v in (("user.email", "h@example.com"), ("user.name", "H"), ("commit.gpgsign", "false")):
        git(vault, "config", k, v)
    git(vault, "remote", "add", "origin", str(remote))
    return vault, repo, usage, remote


@pytest.fixture
def copy(initialized_vault, monkeypatch):
    """A copy with a card waiting for review."""
    monkeypatch.setattr(mirror, "COMMAND", None)
    vault = initialized_vault
    run(monkeypatch, vault, "add-card", "cod-a", "--title", "A")
    run(monkeypatch, vault, "assign", "cod-a")
    draft = vault / "draft.md"
    draft.write_text("# A\n\nThe proposal, with enough words to pass the evals.\n", encoding="utf-8")
    assert run(monkeypatch, vault, "propose", "cod-a", "--file", str(draft)) == 0
    vault_sync.write_manifest(vault)
    (vault / mirror.PATH).write_text(json.dumps({"ssh": "casa", "path": "/home/histos/vault"}), encoding="utf-8")
    return vault


def test_a_session_commits_and_pushes_each_step(synced, monkeypatch, capsys):
    vault, repo, usage, remote = synced
    (vault / "secret.env").write_text("KEY=1\n", encoding="utf-8")
    assert go(monkeypatch, vault, repo, Fake(usage)) == 0
    log = git(remote, "log", "--format=%s", "main").splitlines()
    assert log == git(vault, "log", "--format=%s").splitlines()
    for step in ("cod-a, build started", "cod-a, build finished", "cod-a, review finished", "dec-c, build finished"):
        assert log.count(f"yolo: {step}") == 1
    there = git(remote, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert {"project.canvas", "content/cod-a.md", ".histos/events.jsonl", ".histos/manifest.json", ".gitignore"} <= set(there)
    assert not [f for f in there if f in (".histos.lock", "secret.env", ".histos/undo_last.json", ".histos/sync.json")
                or f.startswith(".histos/yolo/")]
    assert ".gitignore: .histos.lock" in capsys.readouterr().out
    assert vault_sync.missing_ignores(vault) == [] and vault_sync.pending_text(vault) is None
    clone = remote.parent / "clone"
    git(remote.parent, "-c", "core.autocrlf=true", "clone", "-q", str(remote), str(clone))
    assert vault_sync.changed_by_hand(clone) == []


def test_without_sync_the_vault_is_left_alone(synced, monkeypatch):
    vault, repo, usage, remote = synced
    path = config.config_path(vault)
    path.write_text(path.read_text(encoding="utf-8").replace("sync: {git: true}", ""), encoding="utf-8")
    assert go(monkeypatch, vault, repo, Fake(usage)) == 0
    assert not (vault / vault_sync.MANIFEST).exists() and not (vault / ".gitignore").exists()
    assert git(remote, "branch") == ""


def test_a_push_that_fails_is_tried_again(synced, capsys):
    vault, _, _, remote = synced
    away = remote.with_name("away.git")
    remote.rename(away)
    syncer = vault_sync.Syncer(vault)
    syncer.step("yolo: one")
    syncer.pushing.result()
    assert "didn't get there" in vault_sync.pending_text(vault)
    away.rename(remote)
    (vault / "PROJECT.md").write_text("changed\n", encoding="utf-8")
    syncer.close("yolo: two")
    assert git(remote, "log", "--format=%s", "main").splitlines() == ["yolo: two", "yolo: one"]
    assert vault_sync.pending_text(vault) is None
    assert capsys.readouterr().out.count("didn't get there") == 1


def test_a_remote_that_is_ahead_is_said_and_never_merged(synced, tmp_path, monkeypatch, capsys):
    vault, _, _, remote = synced
    vault_sync.Syncer(vault).close("yolo: one")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(remote), str(other))
    (other / "x.md").write_text("x\n", encoding="utf-8")
    git(other, "add", "x.md")
    git(other, "-c", "user.name=O", "-c", "user.email=o@example.com", "commit", "-q", "-m", "somebody else")
    git(other, "push", "-q", "origin", "main")
    (vault / "PROJECT.md").write_text("changed\n", encoding="utf-8")
    vault_sync.Syncer(vault).close("yolo: two")
    assert git(remote, "log", "-1", "--format=%s", "main") == "somebody else"
    assert git(vault, "log", "--format=%s").splitlines() == ["yolo: two", "yolo: one"]
    assert run(monkeypatch, vault, "status") == 0
    assert "Sync: the vault's remote has commits that aren't here" in capsys.readouterr().out
    finding = next(f for f in doctor.diagnose(vault).findings if f.check == "sync")
    assert finding.status == "warn" and "somebody else" in finding.message


def test_yolo_only_starts_with_the_vault_in_its_own_main(synced, monkeypatch, capsys):
    vault, repo, usage, _ = synced
    git(vault, "switch", "-q", "-c", "other")
    assert go(monkeypatch, vault, repo, Fake(usage)) == 1
    assert "on 'main', not 'other'" in capsys.readouterr().err
    shutil.move(vault / ".git", vault.parent / "moved")  # now, at most, inside another repository
    git(vault.parent, "init", "-q", "-b", "main")
    assert go(monkeypatch, vault, repo, Fake(usage)) == 1
    assert "root of its own git repository" in capsys.readouterr().err
    assert yolo.load(vault) is None


def test_the_gitignore_is_only_written_if_the_human_confirms(synced, monkeypatch):
    vault, repo, usage, _ = synced
    monkeypatch.setattr(yolo_cmd, "CONFIRM", lambda v: False)
    assert go(monkeypatch, vault, repo, Fake(usage)) == 1
    assert not (vault / ".gitignore").exists()


def test_only_four_git_commands_and_never_force(tmp_path):
    for command, *args in (("push", "--force"), ("push", "--force-with-lease"), ("push", "-f"), ("pull",), ("merge",), ("reset",)):
        with pytest.raises(canvas.HistosError, match="isn't allowed"):
            vault_sync._git(tmp_path, command, *args)


def test_a_deleted_board_is_committed_and_other_files_are_not(synced):
    vault, *_ = synced
    (vault / "old.canvas").write_text("{}", encoding="utf-8")
    (vault / "notes.txt").write_text("mine", encoding="utf-8")
    assert vault_sync.commit(vault, "one")
    (vault / "old.canvas").unlink()
    assert vault_sync.commit(vault, "two") and not vault_sync.commit(vault, "three")
    tracked = git(vault, "ls-files").splitlines()
    assert "old.canvas" not in tracked and "notes.txt" not in tracked


# ---- the copy ----

WRITES = [
    ["init"], ["init", "--add-config"], ["add-card", "cod-b", "--title", "B"], ["link", "cod-a", "--depends-on", "cod-b"],
    ["unassign", "cod-a"], ["assign", "cod-a"], ["describe", "cod-a", "--text", "d"],
    ["propose", "cod-a", "--file", "draft.md"], ["classify", "cod-a"], ["model", "cod-a", "--proposed", "Opus 5.5"],
    ["implement", "cod-a"], ["approve", "cod-a"], ["reject", "cod-a", "--feedback", "no"], ["retry", "cod-a"],
    ["accept-edit", "cod-a"], ["arrange"], ["pause"], ["undo"], ["report"],
    ["guide", "propose", "PROJECT.md", "--file", "draft.md"], ["guide", "approve", "PROJECT.md"], ["guide", "reject", "PROJECT.md"],
    ["plan", "propose", "--file", "draft.md"], ["plan", "approve"], ["plan", "reject"],
    ["yolo", "start", "--run", "--repo", "."], ["yolo", "resume"], ["yolo", "stop"],
]
READS = [["status"], ["diff", "cod-a"], ["context", "cod-a"], ["report", "--stdout"], ["validate"], ["doctor"],
         ["estimate"], ["estimate", "--coverage"], ["yolo", "status"], ["guide", "diff", "PROJECT.md"], ["plan", "diff"]]


@pytest.mark.parametrize("command", WRITES, ids=" ".join)
def test_a_copy_refuses_to_write(copy, monkeypatch, capsys, command):
    before = files(copy)
    monkeypatch.chdir(copy)
    assert cli.main(command) == 1
    err = capsys.readouterr().err
    assert "read-only copy" in err and mirror.ssh_command(mirror.Remote("casa", "/home/histos/vault"), command) in err
    assert files(copy) == before


@pytest.mark.parametrize("command", READS, ids=" ".join)
def test_reading_a_copy_touches_nothing(copy, monkeypatch, capsys, command):
    before = files(copy)
    monkeypatch.chdir(copy)
    cli.main(command)
    assert "read-only copy --" not in capsys.readouterr().err
    assert files(copy) == before


def test_a_copy_shows_the_board_and_the_report(copy, monkeypatch, capsys):
    monkeypatch.chdir(copy)
    assert cli.main(["status"]) == 0 and cli.main(["report", "--stdout"]) == 0
    out = capsys.readouterr().out
    assert "Read-only copy of casa:/home/histos/vault" in out and "cod-a" in out and "\n# " in out


def test_a_broken_remote_file_still_makes_it_a_copy(copy, capsys):
    (copy / mirror.PATH).write_text("{", encoding="utf-8")
    with pytest.raises(mirror.ReadOnlyCopy, match="doesn't say where"):
        operations.approve(copy, "cod-a")


@pytest.mark.parametrize("title", ["it's", 'say "hi"', "50% & more; rm -rf ~", "$HOME `id` \\ x"])
def test_the_ssh_command_survives_any_title(title):
    remote = mirror.Remote("casa", "/home/my vault")
    typed = ["add-card", "cod-x", "--title", title]
    meant = ["cd", "/home/my vault", "&&", "histos", *typed]
    line = mirror.ssh_command(remote, typed, windows=False)
    assert shlex.split(shlex.split(line)[2]) == meant
    there = mirror.ssh_command(remote, typed, windows=True)[len('ssh casa "'):-1]
    assert '"' not in there  # what would end the argument in cmd
    assert shlex.split(there.replace("'$(printf '\\042')'", "'\\\"'")) == meant


def test_a_command_that_asks_something_gets_a_terminal():
    assert mirror.ssh_command(mirror.Remote("casa", "/v"), ["yolo", "resume"], windows=False).startswith("ssh -t casa ")


def test_doctor_sees_what_was_changed_by_hand(copy):
    def finding():
        return next(f for f in doctor.diagnose(copy).findings if f.check == "mirror")
    (copy / "draft.md").unlink()
    assert finding().status == "ok"
    (copy / "content" / "cod-a.md").write_text("mine\n", encoding="utf-8")
    (copy / "content" / "new.md").write_text("mine\n", encoding="utf-8")
    assert finding().status == "warn" and "content/cod-a.md, content/new.md" in finding().message
    (copy / vault_sync.MANIFEST).unlink()
    assert finding().status == "ok"


def test_a_command_between_sessions_keeps_the_list_up_to_date(synced, monkeypatch):
    vault, *_ = synced
    vault_sync.write_manifest(vault)
    run(monkeypatch, vault, "add-card", "cod-z", "--title", "Z")
    assert vault_sync.changed_by_hand(vault) == []


def test_only_changed_files_are_read_again(synced, monkeypatch):
    vault, *_ = synced
    vault_sync.write_manifest(vault)
    seen = []
    real = vault_sync.hashlib.sha256
    monkeypatch.setattr(vault_sync.hashlib, "sha256", lambda data: seen.append(data) or real(data))
    vault_sync.write_manifest(vault)
    assert seen == []
    time.sleep(0.02)
    (vault / "PROJECT.md").write_text("changed\n", encoding="utf-8")
    vault_sync.write_manifest(vault)
    assert len(seen) == 1


def test_the_desktop_app_knows_it_is_a_copy(copy):
    app = pytest.importorskip("histos.gui.app")
    before = files(copy)
    res = app.Api().get_status(str(copy))
    assert res["ok"] and res["copy_of"] == "casa:/home/histos/vault"
    refused = app.Api().approve(str(copy), "cod-a")
    assert not refused["ok"] and "casa:/home/histos/vault" in refused["error"]
    assert not app.Api().pause(str(copy))["ok"]
    assert files(copy) == before
