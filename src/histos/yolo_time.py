"""Times the human types for a yolo session: `--until 07:00`, `--at 23:30`.

A time without a date is the first one *after* a given moment, by the wall clock of this computer:
after the session starts for --until, after now for --at. Everything is kept with its date and zone.
"""
from __future__ import annotations

import re
from datetime import datetime, time, timedelta, tzinfo

from . import events
from .errors import HistosError

_TIME = re.compile(r"(\d{1,2}):(\d{2})")


def now() -> datetime:  # tests swap it
    return datetime.now().astimezone()


def _local(naive: datetime, tz: tzinfo | None) -> datetime:
    return naive.replace(tzinfo=tz) if tz else naive.astimezone()


def parse(text: str, after: datetime, flag: str, tz: tzinfo | None = None) -> datetime:
    """`tz` is only for tests: normally, the computer's own zone."""
    text = text.strip()
    try:
        if match := _TIME.fullmatch(text):
            wanted = time(int(match[1]), int(match[2]))
            day = after.astimezone(tz).date()
            # By calendar days, not by adding 24 h: 07:00 is 07:00 also when the clocks change.
            return next(at for d in range(3)
                        if (at := _local(datetime.combine(day + timedelta(days=d), wanted), tz)) > after)
        found = datetime.fromisoformat(text)
        if len(text) <= 10:
            raise ValueError("no time")
    except ValueError:
        raise HistosError(f'{flag} takes a time, 07:00, or a date and a time, "2026-12-25 07:00" (got \'{text}\')') from None
    at = found if found.tzinfo else _local(found, tz)
    if at <= after:
        raise HistosError(f"{flag}: {show(at)} isn't after {show(after)}")
    return at


def show(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M")


def passed(state: dict) -> bool:
    until = events.parse_ts(state.get("until"))
    return until is not None and now() >= until
