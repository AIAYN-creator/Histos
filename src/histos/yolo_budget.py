"""The token budget of a yolo session as a stop condition (dec-yolo-loop section 5).

Usage is what tokens.py reads from every source since the session started -- every window, so
the reviewer and the orchestrator count too -- plus the sources the workers declare. Unmetered
workers spend no quota and don't count. With a USD-only budget, usage without a price stops the
session: an unknown cost is never taken as zero.
"""
from __future__ import annotations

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


def sources_for(vault_root: Path, cfg, worker_sources: Iterable[dict] = ()) -> list:
    """tokens.py's default sources plus what the workers declare, each read once."""
    found = list(tokens.default_sources(vault_root, cfg))
    has_claude = any(isinstance(s, tokens.ClaudeCodeSource) for s in found)
    paths: list[str] = []
    for ts in worker_sources:
        if ts.get("kind") == "claude-code" and not has_claude:
            found.append(tokens.ClaudeCodeSource())
            has_claude = True
        elif ts.get("kind") == "generic-jsonl":
            paths += [p for p in ts.get("paths") or [] if p not in paths]
    if paths:
        found.append(tokens.GenericJsonlSource(paths, vault_root=vault_root))
    return found


def measure(vault_root: Path, started_at: str, sources: Iterable) -> Usage:
    since = datetime.fromisoformat(started_at)
    cfg = config.load(vault_root)
    table = tokens._build_pricing_table(cfg.token_pricing if cfg else None)
    total, usd, unpriced = 0, 0.0, False
    for source in sources:
        for record in source.read_records():
            if record.ts < since:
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
