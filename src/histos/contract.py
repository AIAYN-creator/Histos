"""The output contract of a worker (cod-output-contract). Histos never interprets a worker's free
text: an output only counts if it carries exactly one `## Output` line, and what follows has a
strict shape.

Builder: everything after `## Output` is the proposal draft (markdown), handed to `propose`, which
runs the evals as always. Reviewer: `verdict: approve`, or `verdict: reject` + `feedback:` and text.

Anything before `## Output` is ignored: CLIs print noise, reasoning and warnings.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from . import events, lock
from .errors import HistosError
from .fsutil import write_text_atomic

HEADING = "## Output"
MAX_DRAFT_BYTES = 200 * 1024
MAX_ATTEMPTS = 3
DRAFTS_DIR = Path(events.LOG_DIR) / "yolo" / "drafts"
_VERDICT = re.compile(r"verdict: (approve|reject)")


class ContractError(HistosError):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(f"{reason}: {message}")
        self.reason = reason


@dataclass(frozen=True)
class Draft:
    text: str


@dataclass(frozen=True)
class Verdict:
    approve: bool
    feedback: str = ""


def _body(output: str) -> str:
    lines = (output or "").splitlines()
    hits = [i for i, ln in enumerate(lines) if ln.rstrip() == HEADING]
    if not hits:
        near = [ln for ln in lines if ln.startswith(HEADING)]
        hint = f" (found {near[0]!r}: the line must be exactly '{HEADING}')" if near else ""
        raise ContractError("no_output_section", f"no '{HEADING}' line{hint}")
    if len(hits) > 1:
        raise ContractError("several_output_sections", f"{len(hits)} '{HEADING}' lines; exactly one is allowed")
    return "\n".join(lines[hits[0] + 1:]).strip()


def parse_builder(output: str) -> Draft:
    body = _body(output)
    if not body:
        raise ContractError("empty", f"nothing after '{HEADING}'")
    if len(body.encode("utf-8")) > MAX_DRAFT_BYTES:
        raise ContractError("too_large", f"the draft is over {MAX_DRAFT_BYTES // 1024} KB")
    return Draft(body + "\n")


def parse_review(output: str) -> Verdict:
    lines = _body(output).splitlines()
    if not lines or not (m := _VERDICT.fullmatch(lines[0].rstrip())):
        raise ContractError("bad_verdict", "the first line must be 'verdict: approve' or 'verdict: reject'")
    rest = lines[1:]
    if m.group(1) == "approve":
        if any(ln.strip() for ln in rest):
            raise ContractError("bad_verdict", "'verdict: approve' takes nothing after it")
        return Verdict(True)
    if not rest or rest[0].rstrip() != "feedback:":
        raise ContractError("missing_feedback", "'verdict: reject' needs a 'feedback:' line followed by text")
    feedback = "\n".join(rest[1:]).strip()
    if not feedback:
        raise ContractError("missing_feedback", "'feedback:' is empty")
    return Verdict(False, feedback)


def write_draft(vault_root: Path, card_id: str, draft: Draft) -> Path:
    path = vault_root / DRAFTS_DIR / f"{card_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, draft.text)
    return path


def reject_output(vault_root: Path, card_id: str, role: str, identity: str, error: ContractError) -> None:
    """Records an invalid output -- it uses up an attempt. The output text never goes to the log."""
    with lock.vault_lock(vault_root, "yolo output_rejected", actor="agent"):
        events.emit("output_rejected", card=card_id, role=role, identity=identity, reason=error.reason)


def attempts_used(log: Iterable[dict], card_id: str, role: str = "builder", since: str | None = None) -> int:
    """Attempts spent on a card, read from events.jsonl (no counter of its own that could drift).

    Builder: runs that didn't end in a proposal passing the evals -- a failed or timed-out run, an
    invalid output, or a proposal the evals refused. A human `rejected` or `retry` gives 3 new ones.
    Reviewer: failed runs and invalid verdicts since the last proposal."""
    resets = {"builder": ("rejected", "retry"), "reviewer": ("proposed",)}[role]
    used = 0
    for e in log:
        if e.get("card") != card_id or not events.at_or_after(e.get("ts"), since):
            continue
        name, data = e.get("event"), e.get("data") or {}
        if name in resets:
            used = 0
        elif name == "worker_finished" and data.get("role") == role and data.get("outcome") != "success":
            used += 1
        elif name == "output_rejected" and data.get("role") == role:
            used += 1
        elif name == "proposal_refused" and role == "builder":
            used += 1
    return used
