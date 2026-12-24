"""`histos prices` and `histos prices update` (prices.py)."""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import config, events, prices, tokens
from ..errors import HistosError
from ..lock import file_lock
from ._shared import has_terminal, typed_confirmation

RECENT_DAYS = 90  # a model used since then has to be in the new list
SHOWN = 30


def _terminal() -> bool:
    return has_terminal("histos prices update")


def _confirm() -> bool:
    return typed_confirmation("the word", "update", "histos prices update", "nothing saved")


TERMINAL, CONFIRM = _terminal, _confirm  # tests swap them


def cmd_prices(args: argparse.Namespace) -> int:
    try:
        return _update() if args.action == "update" else _show()
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


def _config() -> config.Config | None:
    try:
        return config.load(Path.cwd())
    except (HistosError, OSError, ValueError):
        return None


def _rates(p: prices.ModelPricing) -> str:
    def usd(value: float | None) -> str:
        return "no data" if value is None else f"${value:g}"
    text = (f"in {usd(p.input_per_1m)} · out {usd(p.output_per_1m)} · cache write {usd(p.cache_write_per_1m)}"
            f" (1 h {usd(p.cache_write_1h_per_1m)}) · cache read {usd(p.cache_read_per_1m)}")
    return text + "".join(f" · over {limit:,} tokens: in {usd(d.input_per_1m)}, out {usd(d.output_per_1m)}"
                          for limit, d in p.above)


def _show() -> int:
    listed = prices.load()
    cfg = _config()
    own = prices.book(cfg.token_pricing if cfg else None).overrides
    print("USD per million tokens")
    if own:
        print("\nYours (token_pricing in this vault's histos.config.yaml)")
        for name, p in sorted(own.items()):
            print(f"  {name}: {_rates(p)}")
    if listed:
        print(f"\nDownloaded {listed.fetched_at[:10]} from {listed.source}")
        for name, known in sorted(listed.models.items()):
            print(f"  {name} (from {known[-1].since}): {_rates(known[-1].pricing)}")
    rest = {n: p for n, p in prices.DEFAULT_PRICING.items() if not listed or n not in listed.models}
    if rest:
        print("\nBuilt in")
        for name, p in rest.items():
            print(f"  {name}: {_rates(p)}")
    return 0


def _used(now: datetime) -> tuple[set[str], set[str]]:
    """(every model in the human's local logs, the ones used lately). Only the names are looked at."""
    every, recent = set(), set()
    for source in tokens.default_sources(Path.cwd(), _config()):
        for record in source.read_records():
            if record.model and not record.model.startswith("<"):  # Claude Code's "<synthetic>"
                every.add(record.model)
                if record.ts >= now - timedelta(days=RECENT_DAYS):
                    recent.add(record.model)
    return every, recent


def _update() -> int:
    if not TERMINAL():
        return 1
    try:
        current = prices.load()
    except HistosError as e:
        raise HistosError(f"{e}\nmove that file away first: it isn't overwritten, it may hold older prices") from None
    in_use = prices.Book(listed=current)
    try:
        now = datetime.now(timezone.utc)
        print("looking at which models your logs name...")
        every, recent = _used(now)
        print(f"downloading {prices.URL} ...")
        found, odd = prices.read_list(prices.download(), every)
        if not found:
            raise HistosError("the price list has none of the models Histos looks for")
        if gone := prices.missing(found, recent, in_use, now.date().isoformat()):
            raise HistosError(f"the price list doesn't have models you use: {', '.join(gone)}")
    except HistosError as e:
        raise HistosError(f"{e}\nnothing saved; still using the {in_use.origin()}") from None

    new, changes = prices.merge(current, found, now)
    if odd:
        print(f"skipped, their price makes no sense: {', '.join(odd[:SHOWN])}")
    if unknown := sorted(m for m in every if prices.Book(listed=new).find(m, now.date().isoformat()) is None):
        print(f"without a price in the list: {', '.join(unknown)}")
    changed = [c for c in changes if c.old is not None]
    for c in changed:
        print(f"{c.model}\n  before: {_rates(c.old)}\n  now:    {_rates(c.new)}")
    added = [c for c in changes if c.old is None]
    mine = {n for m in every for n in prices.names(m)}
    added.sort(key=lambda c: (c.model not in mine, c.model))  # the ones you use, first
    for c in added[:SHOWN]:
        print(f"new: {c.model}: {_rates(c.new)}")
    if len(added) > SHOWN:
        print(f"... and {len(added) - SHOWN} new more")
    if not changes:
        print("no price has changed")
    elif not CONFIRM():
        return 1
    target = prices.path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(events.home() / ".prices.lock", "prices update"):
        if prices.load() != current:
            raise HistosError("another update finished meanwhile: run it again")
        prices.save(new)
    print(f"saved in {target}: {len(changed)} changed, {len(added)} new")
    return 0
