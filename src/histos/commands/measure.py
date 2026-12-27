"""`histos measure propose | show | approve | check | run` (measure.py)."""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from .. import canvas, measure, yolo
from ..errors import HistosError
from ._shared import _vault_root, typed_confirmation


def _confirm(card_id: str) -> bool:
    return typed_confirmation("the card's name", card_id, "histos measure approve", "nothing approved")


CONFIRM = _confirm  # tests swap it


def _repo(vault_root: Path, given: str | None) -> Path:
    if given:
        return Path(given).resolve()
    session = yolo.active_session(vault_root)
    if session is None or not session.state.get("repo"):
        raise HistosError("say where the instrument is: --repo <path>")
    return Path(session.state["repo"])


def _show(vault_root: Path, card_id: str) -> tuple[dict, bool]:
    spec, opens, proposed = measure.pending(vault_root, card_id)
    print(f"{card_id}: {spec['question']}" + ("  [proposed, not approved]" if proposed else ""))
    print(f"  runs, in the repository: {subprocess.list2cmdline(spec['command'])}")
    print(f"  time limit per case: {spec['timeout_sec']} s")
    print("  known cases, which must come out like this:")
    for k in spec["known"]:
        print(f"    - {k['case']}: {k['expect']}")
    print(f"  real case, measured once: {spec['real']}")
    for outcome in canvas.OUTCOMES:
        print(f"  if {outcome}: {', '.join(opens[outcome]) or '(opens no card of its own)'}")
    return spec, proposed


def _results(result: measure.Result) -> None:
    for got, expect in result.known:
        ok = "ok " if got.outcome == expect else "BAD"
        print(f"  {ok} {got.case}: expected {expect}, got {got.outcome or got.detail} ({got.seconds:g} s)")


def cmd_measure(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        return {"propose": _propose, "show": _just_show, "approve": _approve, "check": _check,
                "run": _run}[args.measure_action](vault_root, args)
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


def _propose(vault_root: Path, args) -> int:
    path = Path(args.file)
    if not path.is_file():
        raise HistosError(f"can't find '{path}'")
    measure.propose(vault_root, args.id, path.read_text(encoding="utf-8"))
    print(f"measurement of '{args.id}' proposed -- the human reads it and freezes it with: histos measure approve {args.id}")
    return 0


def _just_show(vault_root: Path, args) -> int:
    _show(vault_root, args.id)
    return 0


def _approve(vault_root: Path, args) -> int:
    spec, _ = _show(vault_root, args.id)
    seen = measure.digest(canvas.load(vault_root), args.id, spec)
    print("Once approved it's frozen, and Histos measures the real case once when its turn comes.")
    if not CONFIRM(args.id):
        return 1
    measure.approve(vault_root, args.id, seen)
    print(f"measurement of '{args.id}' approved")
    return 0


def _check(vault_root: Path, args) -> int:
    result = measure.check(vault_root, args.id, _repo(vault_root, args.repo))
    _results(result)
    print("known cases: all as expected" if not result.problem else "known cases: the instrument isn't ready")
    return 1 if result.problem else 0


def _run(vault_root: Path, args) -> int:
    result = measure.run(vault_root, args.id, _repo(vault_root, args.repo))
    _results(result)
    if result.outcome:
        print(f"'{args.id}' measured: {result.outcome}")
        return 0
    print(f"'{args.id}' -> Frozen: {result.problem}. It waits for the human")
    return 1
