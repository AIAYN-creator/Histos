"""The only place Histos runs git (cod-yolo-git, dec-yolo-loop section 4).

Only a yolo session uses it: outside one, Histos never touches git. Workers never run git
either -- they only write files in the working tree, and `check_worker_untouched` verifies it
when they come back. Every call goes through `_git`: an argument list, never a shell, and only
the subcommands in ALLOWED, so a `reset` or a `push --force` can't slip in.

It writes nothing to `.histos/`: it returns results, and the yolo runner records them.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from .errors import HistosError

ALLOWED = frozenset({"rev-parse", "status", "switch", "branch", "merge", "commit", "push", "log", "add",
                     "merge-base", "diff", "ls-files"})
PROTECTED = frozenset({"main", "master"})
CARD_SUFFIX = "-cards/"  # yolo-cards/<card>: git can't hold both "yolo" and "yolo/<card>"
FORBIDDEN_FLAGS = frozenset({"--force", "-f", "--force-with-lease", "-D", "--delete-force"})


class GitError(HistosError):
    """git said no (exit code != 0)."""


class BranchGuardError(HistosError):
    """The active branch isn't one this yolo session may write to."""


class WorkerTouchedGit(HistosError):
    """The worker committed or switched branches: only Histos runs git."""


@dataclass(frozen=True)
class Snapshot:
    """Where a worker starts: the branch Histos left active and its HEAD."""
    branch: str
    head: str


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    if not args or args[0] not in ALLOWED:
        raise HistosError(f"gitops: 'git {args[0] if args else ''}' isn't allowed")
    if FORBIDDEN_FLAGS.intersection(args):
        raise HistosError(f"gitops: forbidden flag in 'git {' '.join(args)}'")
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, shell=False,
                            encoding="utf-8", errors="replace")  # git speaks UTF-8, whatever the console uses
    if check and result.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {(result.stderr or result.stdout).strip()}")
    return result


def card_branch(session_branch: str, card_id: str) -> str:
    """A card's own branch. Not yolo/<card>, as dec-yolo-loop said: git refuses a branch
    "yolo/x" while a branch "yolo" exists (one would be a folder, the other a file)."""
    return f"{session_branch}{CARD_SUFFIX}{card_id}"


def current_branch(repo: Path) -> str:
    return _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _exists(repo: Path, branch: str) -> bool:
    return _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0


def is_clean(repo: Path) -> bool:
    return _git(repo, "status", "--porcelain").stdout.strip() == ""


def changed_paths(repo: Path) -> list[str]:
    """Every file that isn't as the last commit has it, new ones included (read only)."""
    fields = _git(repo, "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames").stdout.split("\0")
    return [f[3:] for f in fields if f]


def tracked_files(repo: Path) -> list[str]:
    return [f for f in _git(repo, "ls-files", "-z").stdout.split("\0") if f]


def files_of_card(repo: Path, card_id: str) -> list[str]:
    """What the commits made for a card touched, newest first (read only)."""
    out = _git(repo, "log", "--format=", "--name-only", "-z", "--fixed-strings",
               f"--grep=Coordinated-by: Histos ({card_id})").stdout
    return list(dict.fromkeys(name for f in out.split("\0") if (name := f.strip("\n"))))


def assert_clean(repo: Path) -> None:
    if not is_clean(repo):
        raise HistosError(f"{repo}: the working tree has uncommitted changes -- commit or stash them first")


def guard(repo: Path, session_branch: str, cards: set[str] | frozenset[str] = frozenset()) -> str:
    """The active branch must be the session's yolo branch or one of its card branches -- never
    main/master. Returns it; raises BranchGuardError (the runner stops with branch_guard)."""
    active = current_branch(repo)
    allowed = {session_branch, *(card_branch(session_branch, c) for c in cards)}
    if active in PROTECTED or session_branch in PROTECTED or active not in allowed:
        raise BranchGuardError(f"active branch '{active}' isn't this yolo session's -- stopping")
    return active


def ensure_session_branch(repo: Path, branch: str, base: str) -> None:
    """Creates the yolo branch from `base`, or reuses it if it descends from `base`; leaves it
    active. Never main/master."""
    if branch in PROTECTED:
        raise BranchGuardError(f"'{branch}' can't be a yolo branch")
    if _exists(repo, branch):
        if _git(repo, "merge-base", "--is-ancestor", base, branch, check=False).returncode != 0:
            raise HistosError(f"branch '{branch}' exists but doesn't descend from {base} -- pick another --branch")
        _git(repo, "switch", branch)
    else:
        _git(repo, "switch", "-c", branch, base)


def start_card(repo: Path, session_branch: str, card_id: str) -> Snapshot:
    """Leaves <yolo>-cards/<card> active -- new from the tip of the yolo branch, or the existing one after
    a rejection, with the work done so far -- and returns where the worker starts."""
    guard(repo, session_branch, {card_id})
    branch = card_branch(session_branch, card_id)
    if _exists(repo, branch):
        _git(repo, "switch", branch)
    else:
        _git(repo, "switch", "-c", branch, session_branch)
    return Snapshot(branch=branch, head=head(repo))


def diff(repo: Path, session_branch: str, card_id: str) -> str:
    """What a card's branch changes against the yolo branch (read only), for its reviewer."""
    return _git(repo, "diff", f"{session_branch}...{card_branch(session_branch, card_id)}").stdout


def unmerged_cards(repo: Path, session_branch: str) -> set[str]:
    """The cards whose branch has work the yolo branch doesn't have yet (read only)."""
    prefix = session_branch + CARD_SUFFIX
    out = _git(repo, "branch", "--list", prefix + "*", "--no-merged", session_branch, "--format=%(refname:short)").stdout
    return {line.strip()[len(prefix):] for line in out.splitlines() if line.strip()}


def keep_unfinished(repo: Path, session_branch: str, card_id: str) -> None:
    """What a card leaves uncommitted when it's set aside goes on its own branch: it isn't lost, and
    it doesn't end up in the next card's commit."""
    branch = card_branch(session_branch, card_id)
    if current_branch(repo) == branch and not is_clean(repo):
        _git(repo, "add", "--all")
        _git(repo, "commit", "-m", _message(f"{card_id}: trabajo sin terminar", [f"Coordinated-by: Histos ({card_id})"]))


def return_to_session(repo: Path, session_branch: str) -> None:
    """Back on the yolo branch (a parked card gives up the working tree; its branch stays)."""
    if session_branch in PROTECTED:
        raise BranchGuardError(f"'{session_branch}' can't be a yolo branch")
    _git(repo, "switch", session_branch)


def switch_back(repo: Path, branch: str) -> None:
    """To the branch the human was on, when a session doesn't get to start."""
    _git(repo, "switch", branch)


def check_worker_untouched(repo: Path, snapshot: Snapshot) -> None:
    """After the worker: same branch, same HEAD. Anything else means it ran git; nothing is undone,
    the runner counts it as a failed attempt and leaves the branch for the human."""
    branch, now = current_branch(repo), head(repo)
    if branch != snapshot.branch or now != snapshot.head:
        raise WorkerTouchedGit(
            f"the worker ran git: expected {snapshot.branch}@{snapshot.head[:8]}, found {branch}@{now[:8]}")


def trailers_for(builder_model: str, card_id: str, reviewer: str | None = None) -> list[str]:
    lines = [f"Supervised-by: {builder_model}", f"Coordinated-by: Histos ({card_id})"]
    if reviewer:
        lines.append(f"Reviewed-by: agent:{reviewer}")
    return lines


def _message(subject: str, trailers: list[str]) -> str:
    return subject + ("\n\n" + "\n".join(trailers) if trailers else "")


def commit_card_work(repo: Path, snapshot: Snapshot, card_id: str, trailers: list[str]) -> str | None:
    """Commits what the builder left in the tree, on its card branch. None if it left nothing: a card
    with no changes in the repository (a dec-, say)."""
    if current_branch(repo) != snapshot.branch:
        raise BranchGuardError(f"expected to be on {snapshot.branch}")
    if is_clean(repo):
        return None
    _git(repo, "add", "--all")
    _git(repo, "commit", "-m", _message(f"{card_id}: trabajo del builder", trailers))
    return head(repo)


def integrate(repo: Path, session_branch: str, card_id: str, trailers: list[str]) -> str:
    """After approval: merge --no-ff the card branch into the yolo branch with the trailers, then
    delete the card branch with `branch -d`, which refuses an unmerged branch -- no work is ever lost.
    Returns the integration commit. The guard runs before switching: if someone moved the tree to
    main (or anywhere else), that is reported, never silently undone."""
    branch = card_branch(session_branch, card_id)
    guard(repo, session_branch, {card_id})
    _git(repo, "switch", session_branch)
    guard(repo, session_branch, {card_id})
    _git(repo, "merge", "--no-ff", branch, "-m", _message(f"yolo: {card_id}", trailers))
    commit = head(repo)
    _git(repo, "branch", "-d", branch)
    return commit


def push(repo: Path, session_branch: str, remote: str = "origin") -> bool:
    """Pushes the yolo branch -- never a card branch. False on failure (e.g. no network): the
    runner keeps push_pending and tries again later; it never stops the loop."""
    if session_branch in PROTECTED or CARD_SUFFIX in session_branch:
        raise BranchGuardError(f"'{session_branch}' is never pushed by yolo")
    return _git(repo, "push", remote, session_branch, check=False).returncode == 0
