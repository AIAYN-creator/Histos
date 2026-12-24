"""Edit blocks inside a yolo session: from the worker's answer to the commit on the card's branch, or
back to how everything was (cod-diff-apply).

Each card's journal lives in .histos/yolo/apply/<card>/ from just before its first change until its
commit. Finding one at the start means that Histos was cut off in between: `recover` finishes that
card's commit if its proposal had already gone in, and otherwise undoes the changes.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import canvas, contract, edit_blocks, events, gitops
from .contract import ContractError
from .errors import HistosError

APPLY_DIR = Path(events.LOG_DIR) / "yolo" / "apply"
RUN_LOCK = Path(events.LOG_DIR) / "yolo" / "run.lock"  # held while a process runs the session

FORMAT_RULES = """- You have no tools: you can't open files or run anything. You change files by writing blocks.
- After `## Output`, first a short summary of what you did and how it meets the card's "Done when":
  that is the proposal. Then the blocks, one per change, exactly like this:

FILE: src/app.py
<<<<<<< SEARCH
the exact lines there now
=======
the new lines
>>>>>>> REPLACE

- SEARCH must be whole lines, copied exactly, that appear only once in the file. Leave it empty to
  create a new file. You can't delete or rename files.
- You may only change files matching: {writable}
"""


@dataclass(frozen=True)
class Answer:
    summary: str                         # the output without its blocks, for the contract
    blocks: list[edit_blocks.Block]


def journal(vault_root: Path, card_id: str) -> Path:
    return vault_root / APPLY_DIR / card_id


def read(output: str) -> Answer:
    """Takes the blocks out before the contract looks at the output, so a file may have its own
    `## Output` line."""
    lines = edit_blocks.split_lines(output or "")
    start = next((i + 1 for i, line in enumerate(lines) if line.rstrip() == contract.HEADING), None)
    if start is None:
        return Answer(output, [])  # the contract says what's wrong with it
    try:
        prose, blocks = edit_blocks.parse("\n".join(lines[start:]))
    except edit_blocks.EditError as e:
        raise ContractError("bad_blocks", str(e)) from None
    return Answer("\n".join([*lines[:start], prose]), blocks)


def apply(vault_root: Path, repo: Path, card_id: str, blocks: list[edit_blocks.Block], writable: list[str],
          snapshot: gitops.Snapshot, trailers: list[str]) -> list[str]:
    """Leaves the changes in the working tree, uncommitted. Returns the files. ContractError if the
    blocks don't fit: then nothing has changed."""
    if not blocks:
        raise ContractError("no_blocks", "there are no blocks, so nothing would change in the repository")
    where = journal(vault_root, card_id)
    try:
        planned = edit_blocks.plan(repo, blocks, writable)
    except edit_blocks.EditError as e:
        raise ContractError("bad_blocks", str(e)) from None
    try:
        edit_blocks.apply(planned, where, card=card_id, branch=snapshot.branch, head=snapshot.head, trailers=trailers)
    except OSError as e:
        edit_blocks.restore(where)
        raise ContractError("not_written", f"a file couldn't be written: {e}") from None
    return [c.path for c in planned.changes]


def with_files(draft: str, files: list[str]) -> str:
    return draft.rstrip() + "\n\n**Files changed:** " + ", ".join(f"`{f}`" for f in files) + "\n"


def recover(vault_root: Path) -> list[str]:
    """What a cut left halfway, put right. Returns a line for each card. HistosError if someone has
    touched those files since."""
    root = vault_root / APPLY_DIR
    done = []
    for where in sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else ():
        data = edit_blocks.read_journal(where)
        if data is None:
            edit_blocks.discard(where)
            continue
        repo, card_id = Path(data["repo"]), data["card"]
        if gitops.current_branch(repo) != data["branch"]:
            raise HistosError(f"'{card_id}' was left halfway on branch '{data['branch']}': switch {repo} to it and try again")
        if gitops.head(repo) != data["head"]:  # it was cut right after its commit
            edit_blocks.discard(where)
            continue
        card = canvas.find_card(canvas.load(vault_root), card_id)
        ours = {entry["path"] for entry in data["files"]}
        if card is not None and card["color"] == canvas.PENDING_REVIEW and edit_blocks.is_applied(where) \
                and set(gitops.changed_paths(repo)) <= ours:
            gitops.commit_card_work(repo, gitops.Snapshot(data["branch"], data["head"]), card_id, data["trailers"])
            edit_blocks.discard(where)
            done.append(f"'{card_id}' was cut off before its commit: committed now")
        else:
            edit_blocks.restore(where)
            done.append(f"'{card_id}' was cut off halfway: its changes were undone")
    return done
