"""gitops.py: the only place Histos runs git (cod-yolo-git). A real temporary repo with a local
bare remote as origin -- no network, nothing outside tmp_path."""
import re
import subprocess
from pathlib import Path

import pytest

from histos import gitops
from histos.errors import HistosError


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    git(work, "config", "user.email", "human@example.com")
    git(work, "config", "user.name", "Human")
    git(work, "config", "commit.gpgsign", "false")
    (work / "README.md").write_text("hello\n", encoding="utf-8")
    git(work, "add", "README.md")
    git(work, "commit", "-q", "-m", "init")
    git(work, "remote", "add", "origin", str(remote))
    git(work, "push", "-q", "origin", "main")
    return work


def test_a_whole_cycle_leaves_commits_only_on_the_yolo_branch(repo):
    main_before = git(repo, "rev-parse", "main")
    gitops.ensure_session_branch(repo, "yolo", "main")
    snap = gitops.start_card(repo, "yolo", "cod-a")
    assert gitops.current_branch(repo) == "yolo-cards/cod-a"

    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")  # the worker only writes files
    gitops.check_worker_untouched(repo, snap)
    trailers = gitops.trailers_for("Opus 5.5", "cod-a", "r1")
    assert gitops.commit_card_work(repo, snap, "cod-a", trailers)
    commit = gitops.integrate(repo, "yolo", "cod-a", trailers)
    assert gitops.push(repo, "yolo") is True

    body = git(repo, "log", "-1", "--format=%B", commit)
    assert "Supervised-by: Opus 5.5" in body and "Coordinated-by: Histos (cod-a)" in body
    assert "Reviewed-by: agent:r1" in body
    assert len(git(repo, "log", "-1", "--format=%P", commit).split()) == 2  # --no-ff: a merge commit
    assert git(repo, "rev-parse", "main") == main_before
    assert git(repo, "ls-remote", "origin", "refs/heads/main").split()[0] == main_before
    assert git(repo, "ls-remote", "origin", "refs/heads/yolo").split()[0] == commit
    assert git(repo, "branch", "--list", "yolo-cards/cod-a") == ""  # deleted once integrated
    assert git(repo, "ls-remote", "origin", "refs/heads/yolo-cards/cod-a") == ""  # never pushed


def test_the_guard_refuses_main_and_foreign_branches(repo):
    with pytest.raises(gitops.BranchGuardError):
        gitops.guard(repo, "yolo")  # main is active
    with pytest.raises(gitops.BranchGuardError):
        gitops.ensure_session_branch(repo, "main", "main")
    gitops.ensure_session_branch(repo, "yolo", "main")
    git(repo, "switch", "-q", "-c", "other")
    with pytest.raises(gitops.BranchGuardError):
        gitops.start_card(repo, "yolo", "cod-a")
    with pytest.raises(gitops.BranchGuardError):
        gitops.push(repo, "main")
    with pytest.raises(gitops.BranchGuardError):
        gitops.push(repo, "yolo-cards/cod-a")


def test_integrate_on_main_never_commits(repo):
    gitops.ensure_session_branch(repo, "yolo", "main")
    before = git(repo, "rev-parse", "main")
    with pytest.raises(gitops.BranchGuardError):
        gitops.integrate(repo, "main", "cod-a", [])
    assert git(repo, "rev-parse", "main") == before


def test_a_worker_that_commits_or_switches_is_caught(repo):
    gitops.ensure_session_branch(repo, "yolo", "main")
    snap = gitops.start_card(repo, "yolo", "cod-a")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", "a.py")
    git(repo, "commit", "-q", "-m", "the worker committed")
    with pytest.raises(gitops.WorkerTouchedGit):
        gitops.check_worker_untouched(repo, snap)

    snap = gitops.Snapshot(branch="yolo-cards/cod-a", head=gitops.head(repo))
    git(repo, "switch", "-q", "yolo")
    with pytest.raises(gitops.WorkerTouchedGit):
        gitops.check_worker_untouched(repo, snap)


def test_only_allowed_subcommands_and_no_forcing(repo):
    with pytest.raises(HistosError):
        gitops._git(repo, "reset", "--hard")
    with pytest.raises(HistosError):
        gitops._git(repo, "push", "--force", "origin", "main")
    with pytest.raises(HistosError):
        gitops._git(repo, "branch", "-D", "x")


def test_a_card_without_changes_commits_nothing(repo):
    gitops.ensure_session_branch(repo, "yolo", "main")
    snap = gitops.start_card(repo, "yolo", "dec-a")
    assert gitops.commit_card_work(repo, snap, "dec-a", []) is None


def test_push_without_network_returns_false(repo):
    gitops.ensure_session_branch(repo, "yolo", "main")
    git(repo, "remote", "set-url", "origin", str(repo.parent / "nowhere.git"))
    assert gitops.push(repo, "yolo") is False
    assert gitops.current_branch(repo) == "yolo"


def test_a_rejected_card_reuses_its_branch(repo):
    gitops.ensure_session_branch(repo, "yolo", "main")
    snap = gitops.start_card(repo, "yolo", "cod-a")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    first = gitops.commit_card_work(repo, snap, "cod-a", [])
    git(repo, "switch", "-q", "yolo")  # rejected: back on the yolo branch
    again = gitops.start_card(repo, "yolo", "cod-a")
    assert again.head == first and (repo / "a.py").exists()


def test_an_existing_branch_that_does_not_descend_from_base_is_refused(repo):
    git(repo, "switch", "-q", "--orphan", "yolo")
    (repo / "x").write_text("x", encoding="utf-8")
    git(repo, "add", "x")
    git(repo, "commit", "-q", "-m", "unrelated")
    git(repo, "switch", "-q", "main")
    with pytest.raises(HistosError):
        gitops.ensure_session_branch(repo, "yolo", "main")


def test_assert_clean(repo):
    gitops.assert_clean(repo)
    (repo / "dirty").write_text("x", encoding="utf-8")
    with pytest.raises(HistosError):
        gitops.assert_clean(repo)


def test_no_other_module_runs_git():
    src = Path(gitops.__file__).parent
    offenders = []
    for path in src.rglob("*.py"):
        if path.name in ("gitops.py", "vault_sync.py"):  # the code's repository, and the vault's own
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"""["']git["']""", text) and "subprocess" in text:
            offenders.append(path.name)
    assert offenders == []


def test_integrate_reports_a_tree_moved_to_main_instead_of_undoing_it(repo):
    gitops.ensure_session_branch(repo, "yolo", "main")
    snap = gitops.start_card(repo, "yolo", "cod-a")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    gitops.commit_card_work(repo, snap, "cod-a", [])
    git(repo, "switch", "-q", "main")  # someone moved the tree
    with pytest.raises(gitops.BranchGuardError):
        gitops.integrate(repo, "yolo", "cod-a", [])
    assert gitops.current_branch(repo) == "main"  # reported, left as it was


def test_diff_shows_what_a_card_branch_changes(repo):
    gitops.ensure_session_branch(repo, "yolo", "main")
    snap = gitops.start_card(repo, "yolo", "cod-a")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    gitops.commit_card_work(repo, snap, "cod-a", [])
    assert "+x = 1" in gitops.diff(repo, "yolo", "cod-a")
