"""Deterministic calendar math for the reminder sweep.

The sweep is window-first: every reminder has a logical due moment, and it is
delivered at the first sweep at/after that moment when the recipient's local day
is a working day and the local time is inside ``preferred_dm_hours``. A due date
that falls on a non-working day rolls to 09:00 on the next working day. A
reminder whose own deadline passed is skipped, never sent late.

T-2 and T-1 are working-day offsets before the sprint start, so a Saturday start
with a Sat–Wed workweek reminds on Tuesday, Wednesday, and Saturday. This module
is pure: it reads no vault and writes nothing.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Iterable, Mapping, Sequence

from . import capacity as capacity_module

WEEKDAYS = capacity_module.WEEKDAYS
DEFAULT_WINDOW = "07:00-20:00"
INTAKE_TIME = time(9, 0)
NEXT_DAY_TIME = time(9, 0)
MORNING_SLOT = time(9, 0)
NOON_SLOT = time(12, 0)
EVENING_SLOT = time(17, 0)
MIDNIGHT_SLOT = time(0, 5)
DEFAULT_DEADLINE_TIME = time(23, 59, 59)
# The moments the scheduler sweep actually runs. A deferred message is due at
# the first of these that falls inside the recipient's window on a working day.
SEND_SLOTS = (MORNING_SLOT, NOON_SLOT, EVENING_SLOT)

_DATE_FORMAT = "%Y-%m-%d"


def parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def is_working_day(day: date, *, workdays: Sequence[str], holidays: Iterable[date] = ()) -> bool:
    names = {str(name).lower() for name in workdays} or set(WEEKDAYS)
    return WEEKDAYS[day.weekday()] in names and day not in set(holidays)


def next_working_date(
    day: date, *, workdays: Sequence[str], holidays: Iterable[date] = ()
) -> date:
    """``day`` when it is a working day, else the next working day."""
    holiday_set = set(holidays)
    names = {str(name).lower() for name in workdays} or set(WEEKDAYS)
    current = day
    for _ in range(370):
        if WEEKDAYS[current.weekday()] in names and current not in holiday_set:
            return current
        current += timedelta(days=1)
    raise ValueError("no working day found within a year; check capacity.workdays")


def working_days_before(
    start: date, count: int, *, workdays: Sequence[str], holidays: Iterable[date] = ()
) -> list[date]:
    """The ``count`` working days strictly before ``start``, oldest first."""
    if count <= 0:
        return []
    found: list[date] = []
    current = start - timedelta(days=1)
    for _ in range(370):
        if is_working_day(current, workdays=workdays, holidays=holidays):
            found.append(current)
            if len(found) == count:
                return list(reversed(found))
        current -= timedelta(days=1)
    raise ValueError("not enough working days found before the sprint; check the calendar")


def intake_due_dates(
    start_date: date, *, workdays: Sequence[str], holidays: Iterable[date] = ()
) -> list[tuple[str, date]]:
    """``[("T-2", date), ("T-1", date), ("day 1", date)]``."""
    prior = working_days_before(start_date, 2, workdays=workdays, holidays=holidays)
    day_one = next_working_date(start_date, workdays=workdays, holidays=holidays)
    return [("T-2", prior[0]), ("T-1", prior[1]), ("day 1", day_one)]


def next_calendar_working_date(
    day: date, *, workdays: Sequence[str], holidays: Iterable[date] = ()
) -> date:
    """Roll a calendar-derived due date forward to 09:00 on the next working day."""
    return next_working_date(day, workdays=workdays, holidays=holidays)


def due_moment(day: date, at: time, timezone: Any) -> datetime:
    return datetime.combine(day, at, tzinfo=timezone)


def deadline_end(day: date, timezone: Any) -> datetime:
    return datetime.combine(day, DEFAULT_DEADLINE_TIME, tzinfo=timezone)


def parse_window(value: Any) -> tuple[time, time] | None:
    """Parse ``HH:MM-HH:MM``; anything malformed returns ``None``."""
    text = str(value or "").strip()
    if not text or "-" not in text:
        return None
    start_text, end_text = (part.strip() for part in text.split("-", 1))
    try:
        start = time.fromisoformat(start_text)
        end = time.fromisoformat(end_text)
    except ValueError:
        return None
    if start >= end:
        return None
    return start, end


def preferred_window(entry: Mapping[str, Any] | None) -> str:
    """The recipient's window, falling back to 07:00–20:00 when unusable."""
    if isinstance(entry, Mapping):
        text = str(entry.get("preferred_dm_hours") or "").strip()
        if parse_window(text) is not None:
            return text
    return DEFAULT_WINDOW


def preferred_window_for(
    team: Mapping[str, Mapping[str, Any]] | None, recipient: str
) -> str:
    """One recipient's window from the team mapping; the shared adapter."""
    entry = (team or {}).get(recipient)
    return preferred_window(entry)


def window_contains(window: str, moment: datetime) -> bool:
    parsed = parse_window(window)
    if parsed is None:
        parsed = parse_window(DEFAULT_WINDOW)
    assert parsed is not None
    start, end = parsed
    return start <= moment.time() <= end


def delivery_day(day: date, *, workdays: Sequence[str], holidays: Iterable[date] = ()) -> date:
    """A due date on a non-working day rolls to the next working day."""
    return next_working_date(day, workdays=workdays, holidays=holidays)


def next_delivery_moment(
    now: datetime,
    window: str,
    *,
    workdays: Sequence[str],
    holidays: Iterable[date] = (),
    slots: Sequence[time] = SEND_SLOTS,
) -> datetime:
    """The first sweep moment inside ``window`` on a working day after ``now``.

    A deferred message is never dropped: it is due at the next moment the sweep
    can deliver it, so the envelope can name a real slot instead of a guess.
    """
    parsed = parse_window(window) or parse_window(DEFAULT_WINDOW)
    assert parsed is not None
    start, end = parsed
    holiday_set = set(holidays)
    day = now.date()
    for _ in range(370):
        if is_working_day(day, workdays=workdays, holidays=holiday_set):
            for slot in sorted(slots):
                if not (start <= slot <= end):
                    continue
                moment = datetime.combine(day, slot, tzinfo=now.tzinfo)
                if moment > now:
                    return moment
        day += timedelta(days=1)
    raise ValueError("no delivery slot found within a year; check capacity.workdays")


def working_days_elapsed(
    opened: datetime,
    now: datetime,
    *,
    workdays: Sequence[str],
    holidays: Iterable[date] = (),
) -> int:
    """Working dates strictly after ``opened``'s date up to ``now``'s date."""
    count = 0
    holiday_set = set(holidays)
    day = opened.date() + timedelta(days=1)
    while day <= now.date():
        if is_working_day(day, workdays=workdays, holidays=holiday_set):
            count += 1
        day += timedelta(days=1)
    return count


def previous_working_date(
    day: date, *, workdays: Sequence[str], holidays: Iterable[date] = ()
) -> date:
    """``day`` when it is a working day, else the last working day before it."""
    holiday_set = set(holidays)
    names = {str(name).lower() for name in workdays} or set(WEEKDAYS)
    current = day
    for _ in range(370):
        if WEEKDAYS[current.weekday()] in names and current not in holiday_set:
            return current
        current -= timedelta(days=1)
    raise ValueError("no working day found within a year; check capacity.workdays")


def parse_now(value: str | None, timezone: Any) -> datetime:
    from .errors import UsageError

    if value is None or not str(value).strip():
        return datetime.now(timezone)
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise UsageError(
            "--now must be an ISO date-time, for example 2026-12-02T10:00:00+03:30",
            details={"now": value},
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone)
    return parsed
