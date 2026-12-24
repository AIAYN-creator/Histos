"""The output contract of a worker (cod-output-contract). Histos never interprets a worker's free
text: an output only counts if it carries exactly one `## Output` line, and what follows has a
fixed shape -- read with tolerance for the markdown real models wrap it in.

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
_VERDICT = re.compile(r"verdict\s*:\s*[*_`]*\s*(approve|reject)(?:d|ed)?[*_`.!]*", re.IGNORECASE)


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


def _plain(line: str) -> str:
    """A line without the markdown a model wraps things in: a quote or list marker, backticks,
    bold, italics (pru-v400-clis-reales: real reviewers decorate the verdict)."""
    text = re.sub(r"^\s*(?:>\s*)*(?:[-*+]\s+|\d+[.)]\s+)?", "", line)
    return text.strip().strip("`*_").strip()


def parse_review(output: str) -> Verdict:
    """The verdict is the line that reads `verdict: approve` or `verdict: reject` (any case, any
    markdown around it, nothing else on the line). After an approval, text is a comment and is
    ignored; after a rejection it's the feedback, with or without a `feedback:` label. Verdict
    lines that disagree are refused: Histos never guesses which one was meant."""
    lines = _body(output).splitlines()
    found = [(i, m.group(1).lower()) for i, ln in enumerate(lines) if (m := _VERDICT.fullmatch(_plain(ln)))]
    if not found:
        raise ContractError("bad_verdict", "no line reading 'verdict: approve' or 'verdict: reject'")
    if len({v for _, v in found}) > 1:
        raise ContractError("bad_verdict", "both 'verdict: approve' and 'verdict: reject'")
    if found[0][1] == "approve":
        return Verdict(True)
    verdict_lines = {i for i, _ in found}
    text = "\n".join(ln for i, ln in enumerate(lines) if i > found[0][0] and i not in verdict_lines).strip()
    label = re.match(r"(?is)^[\s>*_`-]*feedback\s*:[\s*_`]*", text)
    feedback = text[label.end():].strip() if label else text
    if not feedback:
        raise ContractError("missing_feedback", "'verdict: reject' needs the feedback after it")
    return Verdict(False, feedback)


def write_draft(vault_root: Path, card_id: str, draft: Draft) -> Path:
    path = vault_root / DRAFTS_DIR / f"{card_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, draft.text)
    return path


REJECTED_DIR = Path(events.LOG_DIR) / "yolo" / "rejected"
NOTICES_DIR = Path(events.LOG_DIR) / "yolo" / "notices"
MAX_NOTICE_CHARS = 5000


def rejected_path(vault_root: Path, card_id: str, role: str) -> Path:
    return vault_root / REJECTED_DIR / f"{card_id}.{role}.txt"


def reject_output(vault_root: Path, card_id: str, role: str, identity: str, error: ContractError,
                  output: str | None = None) -> None:
    """Records an invalid output -- it uses up an attempt. The output text never goes to the log:
    the last refused one of each card and role is kept, overwritten, in .histos/yolo/rejected/,
    so the human can see why (pru-v400-clis-reales: without it a refusal can't be diagnosed)."""
    with lock.vault_lock(vault_root, "yolo output_rejected", actor="agent"):
        if output is not None:
            path = rejected_path(vault_root, card_id, role)
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(path, f"# {identity}: {error}\n\n{output}")
        events.emit("output_rejected", card=card_id, role=role, identity=identity, reason=error.reason)


def _notice_path(vault_root: Path, card_id: str) -> Path:
    return vault_root / NOTICES_DIR / f"{card_id}.txt"


def write_notice(vault_root: Path, card_id: str, text: str) -> None:
    """What the card's next builder has to know about the attempt that just failed."""
    path = _notice_path(vault_root, card_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, text[:MAX_NOTICE_CHARS])


def read_notice(vault_root: Path, card_id: str) -> str:
    try:
        return _notice_path(vault_root, card_id).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def clear_notice(vault_root: Path, card_id: str) -> None:
    _notice_path(vault_root, card_id).unlink(missing_ok=True)


def attempts_used(log: Iterable[dict], card_id: str, role: str = "builder", since: str | None = None) -> int:
    """Attempts spent on a card, read from events.jsonl (no counter of its own that could drift).

    Builder: runs that didn't end in a proposal passing the evals -- a failed or timed-out run, an
    invalid output, an oracle that didn't pass, or a proposal the evals refused. A human `rejected` or `retry` gives 3 new ones.
    Reviewer: failed runs and invalid verdicts since the last proposal."""
    resets = {"builder": ("rejected", "retry"), "reviewer": ("proposed",)}[role]
    used = 0
    for e in log:
        if e.get("card") != card_id or not events.at_or_after(e.get("ts"), since):
            continue
        name, data = e.get("event"), e.get("data") or {}
        if name in resets:
            used = 0
        elif name == "worker_finished" and data.get("role") == role and data.get("outcome") not in ("success", "unavailable"):
            used += 1
        elif name == "oracle_finished" and role == "builder" and data.get("outcome") != "success":
            used += 1
        elif name == "output_rejected" and data.get("role") == role:
            used += 1
        elif name == "proposal_refused" and role == "builder":
            used += 1
    return used
