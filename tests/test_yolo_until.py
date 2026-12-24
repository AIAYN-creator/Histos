"""`yolo start --until`: past that time no new card is handed out, and what's under way finishes."""
from datetime import datetime, timedelta, timezone

import pytest

from histos import yolo_time
from histos.errors import HistosError

TZ = timezone(timedelta(hours=1))


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=TZ)


@pytest.mark.parametrize("text, after, expected", [
    ("07:00", "2026-12-24 23:00", "2026-12-25 07:00"),
    ("07:00", "2026-12-24 06:00", "2026-12-24 07:00"),
    ("7:00", "2026-12-24 07:00", "2026-12-25 07:00"),                 # strictly after
    ("2026-12-26 01:30", "2026-12-24 06:00", "2026-12-26 01:30"),
])
def test_a_time_without_a_date_is_the_first_one_after(text, after, expected):
    assert yolo_time.parse(text, at(after), "--until", TZ) == at(expected)


def test_until_counts_from_the_start_of_the_session():
    """Typed at 06:00, `--at 23:30 --until 07:00` ends the next day, not an hour later."""
    begins = yolo_time.parse("23:30", at("2026-12-24 06:00"), "--at", TZ)
    assert yolo_time.parse("07:00", begins, "--until", TZ) == at("2026-12-25 07:00")


@pytest.mark.parametrize("text", ["25:00", "soon", "2026-12-26", "7", "2026-12-23 07:00"])
def test_refuses_what_it_cannot_read_and_the_past(text):
    with pytest.raises(HistosError, match="--until"):
        yolo_time.parse(text, at("2026-12-24 06:00"), "--until", TZ)


def test_the_wall_clock_wins_when_the_clocks_change():
    zone = pytest.importorskip("zoneinfo")
    try:
        madrid = zone.ZoneInfo("Europe/Madrid")
    except zone.ZoneInfoNotFoundError:
        pytest.skip("no time zone data here")
    found = yolo_time.parse("07:00", datetime(2027, 3, 27, 23, 0, tzinfo=madrid), "--until", madrid)
    assert (found.day, found.hour) == (28, 7)
    assert found.astimezone(timezone.utc).hour == 5  # already summer time
