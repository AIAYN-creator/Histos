"""`histos freeze | discard | reopen | promote`: what a result does to a line of the plan (research.py)."""
from __future__ import annotations

import argparse
import sys

from .. import research
from ..errors import HistosError
from ._shared import _vault_root, typed_confirmation


def _confirm(card_id: str, command: str) -> bool:
    return typed_confirmation("the card's name", card_id, f"histos {command}", "nothing changed")


CONFIRM = _confirm  # tests swap it


def _is_person() -> bool:
    return sys.stdin.isatty()


def cmd_freeze(args: argparse.Namespace) -> int:
    try:
        research.freeze(_vault_root(), args.id, args.reason, args.as_identity, human=_is_person())
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"'{args.id}' -> Frozen: what depends on it waits, the rest goes on. Only the human reopens it")
    return 0


def cmd_discard(args: argparse.Namespace) -> int:
    print(f"'{args.id}' will be declared dead: {args.reason.strip()}")
    if not CONFIRM(args.id, "discard"):
        return 1
    try:
        lost = research.discard(_vault_root(), args.id, args.reason)
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"'{args.id}' -> Discarded" + (f"; not taken any more: {', '.join(lost)}" if lost else ""))
    return 0


def cmd_reopen(args: argparse.Namespace) -> int:
    if not CONFIRM(args.id, "reopen"):
        return 1
    try:
        state = research.reopen(_vault_root(), args.id, args.reason)
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"'{args.id}' -> {state}")
    return 0


def cmd_promote(args: argparse.Namespace) -> int:
    print(f"the plan will be able to rest on what '{args.id}' explored; it still doesn't count as a measurement")
    if not CONFIRM(args.id, "promote"):
        return 1
    try:
        research.promote(_vault_root(), args.id)
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"'{args.id}' -> Approved")
    return 0
