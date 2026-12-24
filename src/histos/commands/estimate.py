"""histos estimate --coverage: how many closed cards each estimate group has. Read only."""
from __future__ import annotations

import argparse
import statistics
import sys

from .. import estimates, operations, report
from ..errors import HistosError
from ._shared import _vault_root

NAME_WIDTH = 34


def cmd_estimate(args: argparse.Namespace) -> int:
    if not args.coverage:
        print(
            "error: 'histos estimate' only exists for --coverage in this version "
            "(how many closed cards each estimate group has). Each card's estimates are in 'histos status'.",
            file=sys.stderr,
        )
        return 1
    aliases = None
    try:
        from .. import config
        cfg = config.load(_vault_root())
        if cfg and cfg.model_aliases:
            aliases = cfg.model_aliases
    except Exception:
        aliases = None
    report = operations.coverage(aliases=aliases, include_outliers=getattr(args, "include_outliers", False))
    if not report.samples:
        _human(report.human)
        print("no closed cards yet: estimates start after the first approvals with histos 3.1+")
        for entry in report.skipped:
            print(f"skipped: {entry}")
        return 0

    vaults = len(report.vault_names)
    approximate = sum(s.approximate for s in report.samples)
    skipped = f" -- {len(report.skipped)} vault{'' if len(report.skipped) == 1 else 's'} skipped" if report.skipped else ""
    print(f"History: {len(report.samples)} closed cards in {vaults} vault{'' if vaults == 1 else 's'} "
          f"({approximate} approximate){skipped}")
    for entry in report.skipped:
        print(f"  skipped: {entry}")

    _table("Agent time", report.agent)
    if report.models:
        _table("Agent time by model", report.models)
    if report.executors:
        _table("Agent time by executor", report.executors)
    _table("Review time", report.review)
    print(f"\nOpen cards with an estimate right now: agent {report.open_with_agent} of {report.open_cards}, "
          f"review {report.open_with_review} of {report.open_cards}")

    _human(report.human)
    if report.excluded:
        print(f"\nLeft out of the estimates ({len(report.excluded)}; --include-outliers counts them)")
        for e in report.excluded:
            vault = report.vault_names.get(e.sample.vault, e.sample.vault)
            print(f"  {vault} · {e.sample.card}: the agent took {e.real_hours:.2f} h, estimated {e.estimated_hours:.2f} h -- {e.reason}")
    if report.outliers:
        print(f"\nAgent time over {estimates.OUTLIER_AGENT_HOURS // 24} days (forgotten In progress?)")
        for s in report.outliers:
            vault = report.vault_names.get(s.vault, s.vault)
            print(f"  {vault} · {s.card}: {s.agent_hours / 24:.1f} days")
    return 0


def _human(tasks: list) -> None:
    """The tasks the human closed with `done`: listed apart, since no agent estimate uses them."""
    if tasks:
        hours = [t.hours for t in tasks if t.hours is not None]
        usual = f"median {statistics.median(hours):.2f} h, from {len(hours)}" if hours else "no data"
        print(f"\nHuman tasks closed: {len(tasks)} ({usual})")


def _table(title: str, groups: list[tuple]) -> None:
    print(f"\n{title:<{NAME_WIDTH + 2}}{'cards':>5}   enough?")
    for item, count in groups:
        missing = estimates.still_needed(count)
        enough = "yes" if not missing else f"{missing} more"
        label = estimates.group_label(item) if isinstance(item, tuple) else str(item)
        print(f"  {label:<{NAME_WIDTH}}{count:>5}   {enough}")


def cmd_report(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        res = report.write_report(vault_root, output="-" if args.stdout else args.output, include_archived=args.include_archived,
                                  include_outliers=args.include_outliers)
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if res.output is None:
        print(res.text, end="")
        return 0
    rel = res.output.relative_to(vault_root.resolve()).as_posix()
    print(f"report written to {rel} ({res.metrics.approved_cards}/{res.metrics.total_cards} approved, {res.gantt_tasks} gantt task(s))")
    return 0
