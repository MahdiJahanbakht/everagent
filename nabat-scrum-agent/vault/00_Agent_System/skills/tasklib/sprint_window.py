"""Sprint window arithmetic: both dates are inclusive.

A sprint is live from 00:05 on ``start_date`` through the whole of
``end_date``; the 00:05 tick on the following day completes it. The successor
of a 14-day sprint therefore runs ``Tuesday → Monday``, and adjacent sprints
never share a day.

The sprint registry (owned by the ``sprint-lifecycle`` skill) and the tasklib
readers must agree on this, so both import these helpers instead of repeating
the comparisons.
"""

from __future__ import annotations

from datetime import date, timedelta

# Total calendar days in an automatic rollover, inclusive of both ends.
ROLLOVER_DAYS = 14


def contains(start: date, end: date, day: date) -> bool:
    """True when ``day`` is inside the sprint, end date included."""
    return start <= day <= end


def is_complete(end: date, today: date) -> bool:
    """True once the whole end date has passed (the next 00:05 tick)."""
    return today > end


def day_count(start: date, end: date) -> int:
    """Calendar days in the window, both ends included."""
    return (end - start).days + 1


def days_remaining(end: date, today: date) -> int:
    """Days left in the sprint including today; zero once it is complete."""
    return max(0, (end - today).days + 1)


def overlaps(
    first_start: date, first_end: date, second_start: date, second_end: date
) -> bool:
    """True when two inclusive windows share at least one day."""
    return first_start <= second_end and second_start <= first_end


def rollover(end: date, days: int = ROLLOVER_DAYS) -> tuple[date, date]:
    """The successor window: the day after ``end``, then ``days`` inclusive."""
    start = end + timedelta(days=1)
    return start, start + timedelta(days=days - 1)
