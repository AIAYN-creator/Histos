"""`histos done`: the human closes a task they did themselves (human_tasks.py)."""
from __future__ import annotations

import argparse
import sys

from .. import human_tasks
from ..errors import HistosError
from ._shared import _vault_root, typed_confirmation


def _confirm(card_id: str) -> bool:
    return typed_confirmation("the card's name", card_id, "histos done", "nothing closed")


CONFIRM = _confirm  # tests swap it


def cmd_done(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        task = human_tasks.check(vault_root, args.id, args.hours)
        print(f"{task.card_id}: {task.title}")
        print(f"  done when: {task.done_when or '(not written)'}")
        print(f"  note: {args.note or '(none)'}")
        print(f"  hours: {'no data' if args.hours is None else f'{args.hours:g}'}")
        print("Once closed it can't be undone.")
        if not CONFIRM(args.id):
            return 1
        human_tasks.done(vault_root, args.id, args.note, args.hours)
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"'{args.id}' -> Approved (done by you)")
    return 0
