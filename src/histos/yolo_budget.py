"""The token budget of a yolo session as a stop condition (dec-yolo-loop section 5).

Usage is what tokens.py reads from every source since the session started -- every window, so
the reviewer and the orchestrator count too -- plus the sources the workers declare. Of Claude
Code, only this session's work counts: with --run, where its workers ran; without it, what ran in
the vault or the repository, plus the sessions that took part from another folder. Unmetered
workers spend no quota and don't count. With a USD-only budget, usage without a price stops the
session: an unknown cost is never taken as zero.
"""
from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from . import config, tokens

OK = "ok"
RESERVE = "reserve"      # no new cards: only what's under way may finish
EXHAUSTED = "exhausted"  # stop: budget
DEFAULT_RESERVE_PCT = 10


@dataclass(frozen=True)
class Usage:
    tokens: int
    usd: float
    unpriced: bool  # some usage had no price in token_pricing


SCRATCH_PREFIX = "histos-yolo-"  # the folder a non-code worker runs in: tempdir/histos-yolo-XXXX


def _claude_project(path: Path) -> str:
    """The folder name Claude Code gives a session's transcripts: its cwd, with every character
    that isn't a letter or a digit turned into '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def run_project_filter(repo: Path):
    """For a --run session: only the transcripts of its workers -- the ones that ran in the
    repository or in a yolo scratch folder. This conversation, or any other Claude Code session on
    the machine, isn't the session's spending (the pru-v400-clis-reales finding)."""
    repo_name = _claude_project(Path(repo).resolve())
    scratch = _claude_project(Path(tempfile.gettempdir()).resolve() / SCRATCH_PREFIX)
    return lambda name: name == repo_name or name.startswith(scratch)


def project_filter(vault_root: Path, repo: Path | None):
    """For a session without --run: the transcripts of Claude Code sessions opened in the vault, in
    the repository or in a folder inside them (a worktree next to one, `<repo>-...`, matches too).
    Not their parent folder: that's where the human's own conversation tends to be."""
    names = [_claude_project(Path(p).resolve()).casefold() for p in (vault_root, repo) if p is not None]
    return lambda name: any(name.casefold() == n or name.casefold().startswith(n + "-") for n in names)


def sources_for(vault_root: Path, cfg, worker_sources: Iterable[dict] = (), *, run_repo: Path | None = None,
                repo: Path | None = None, sessions: Iterable[str] = ()) -> list:
    """tokens.py's default sources plus what the workers declare, each read once. Claude Code
    transcripts count only where the workers ran (`run_repo`, a --run session), or in the vault, in
    `repo` and in the Claude Code `sessions` that took part (without --run). With neither, all."""
    found = list(tokens.default_sources(vault_root, cfg))
    keep = run_project_filter(run_repo) if run_repo is not None \
        else project_filter(vault_root, repo) if repo is not None else None
    found = [tokens.ClaudeCodeSource(project_filter=keep, sessions=sessions)
             if isinstance(s, tokens.ClaudeCodeSource) else s for s in found]
    has_claude = any(isinstance(s, tokens.ClaudeCodeSource) for s in found)
    paths: list[str] = []
    for ts in worker_sources:
        if ts.get("kind") == "claude-code" and not has_claude:
            found.append(tokens.ClaudeCodeSource(project_filter=keep, sessions=sessions))
            has_claude = True
        elif ts.get("kind") == "generic-jsonl":
            paths += [p for p in ts.get("paths") or [] if p not in paths]
    if paths:
        found.append(tokens.GenericJsonlSource(paths, vault_root=vault_root))
    return found


def measure(vault_root: Path, started_at: str, sources: Iterable, *, until: str | None = None) -> Usage:
    since = datetime.fromisoformat(started_at)
    end = datetime.fromisoformat(until) if until else None
    cfg = config.load(vault_root)
    table = tokens._build_pricing_table(cfg.token_pricing if cfg else None)
    total, usd, unpriced = 0, 0.0, False
    for source in sources:
        for record in source.read_records():
            if record.ts < since or (end is not None and record.ts > end):
                continue
            total += (record.input_tokens + record.output_tokens
                      + record.cache_creation_tokens + record.cache_read_tokens)
            cost = tokens.record_cost_usd(record, table)
            if cost is None:
                unpriced = True
            else:
                usd += cost
    return Usage(total, round(usd, 6), unpriced)


def check(budget: dict | None, usage: Usage) -> str:
    """ok, reserve or exhausted. No budget at all (only unmetered workers): always ok."""
    budget = budget or {}
    fractions = []
    if budget.get("tokens"):
        fractions.append(usage.tokens / budget["tokens"])
    if budget.get("usd"):
        if usage.unpriced and not budget.get("tokens"):
            return EXHAUSTED  # USD only and a cost we can't know: stop, by prudence
        fractions.append(usage.usd / budget["usd"])
    if not fractions:
        return OK
    used = max(fractions)
    if used >= 1:
        return EXHAUSTED
    reserve = budget.get("reserve_pct", DEFAULT_RESERVE_PCT)
    return RESERVE if used >= 1 - reserve / 100 else OK
