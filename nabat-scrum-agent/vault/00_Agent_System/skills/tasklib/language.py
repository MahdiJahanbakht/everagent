"""Persian rendering and Jalali dates for team-facing text.

The agent speaks Persian to the team (``docs/agents/language.md`` in the repo).
Two rules need one deterministic home:

* **Display** keeps the Gregorian ISO date and adds the Jalali date in
  parentheses with Persian digits: ``2026-12-08 (۱۷ آذر)``.
* **Input** accepts Jalali as well as Gregorian, so a person can say «۱۹ آذر»
  and this helper, never the model, decides the Gregorian value.

Machine values never pass through here: envelope keys, enum values, Jira keys,
file paths and command names stay exactly as stored.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from zoneinfo import ZoneInfo

import jdatetime

from .errors import UsageError

DEFAULT_TIMEZONE = "Asia/Tehran"

# Artifact headings, shared by the renderers and the contract validator so a
# rendered body and its contract can never drift apart.
HEADINGS = {
    # Draft
    "draft": "# پیش‌نویس —",
    "summary": "## خلاصه",
    "capacity": "## ظرفیت",
    "declared_days_off": "### روزهای مرخصی اعلام‌شده",
    "tasks": "## تسک‌ها",
    "peer_requests": "## درخواست‌های همتا",
    "deferred_changes": "## تغییرات تعویق‌افتاده",
    "audit": "## حسابرسی",
    "metrics_captured": "## متریک‌های ثبت‌شده",
    # Manager review
    "manager_review": "# بازبینی مدیر —",
    "batches": "## دسته‌ها",
    "report_log": "## گزارش ارسال",
    # Carry-over review
    "carry_review": "# بازبینی انتقال —",
    "candidates": "## کاندیدها",
    "proposals": "## پیشنهادها",
    "progress_notes": "### یادداشت‌های پیشرفت",
    "unmatched": "## بی‌تطبیق",
    "imports": "## واردشده‌ها",
    # Dedup log
    "dedup_log": "# گزارش تکراری‌زدایی —",
    "entries": "## ورودی‌ها",
    # Sprint overview and clarifications
    "carried_over": "## تسک‌های منتقل‌شده از",
    "notes": "## یادداشت‌ها",
    "daily_clarifications": "# شفاف‌سازی‌های روزانه —",
    # Subsections shared by more than one artifact
    "edits": "#### ویرایش‌ها",
    "consent": "#### تأیید",
}

# The field/value table shape used by the Draft and the manager review.
FIELD_VALUE_HEADER = "| عنوان | مقدار |"
TABLE_SEPARATOR = "|---|---|"

# Sprint overview columns: canonical key -> the Persian label written now.
OVERVIEW_COLUMNS = {
    "key": "کلید",
    "title": "عنوان",
    "assignee": "مسئول",
    "hours": "ساعت",
    "status": "وضعیت",
}

# Both the English header written before the switch and the Persian one written
# now map to the same canonical key, so an older sprint overview still parses.
OVERVIEW_ALIASES = {
    "#": "#",
    "key": "key",
    "کلید": "key",
    "title": "title",
    "عنوان": "title",
    "assignee": "assignee",
    "مسئول": "assignee",
    "hours": "hours",
    "ساعت": "hours",
    "status": "status",
    "وضعیت": "status",
}

# The Iranian calendar month names, in order. The tuple, not the library
# locale, is authoritative: ``jdatetime``'s English ``%B`` must never leak.
PERSIAN_MONTHS = (
    "فروردین",
    "اردیبهشت",
    "خرداد",
    "تیر",
    "مرداد",
    "شهریور",
    "مهر",
    "آبان",
    "آذر",
    "دی",
    "بهمن",
    "اسفند",
)

_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_EN_DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)

# Month-name folding: the shapes a Persian keyboard actually produces.
_LETTER_FOLD = str.maketrans(
    {
        "ي": "ی",
        "ك": "ک",
        "آ": "ا",
        "أ": "ا",
        "إ": "ا",
        "ٱ": "ا",
        "ة": "ه",
        "\u200c": "",
        "\u200d": "",
        "\u200e": "",
        "\u200f": "",
    }
)

_NUMERIC = re.compile(r"^(\d{1,4})[/-](\d{1,2})[/-](\d{1,2})$")
_MONTH_NAME = re.compile(r"^(\d{1,2})\s+([^\d\s]+)(?:\s+(\d{2,4}))?$")

_JALALI_YEAR_MIN = 1200
_JALALI_YEAR_MAX = 1599
_GREGORIAN_YEAR_MIN = 1900
_GREGORIAN_YEAR_MAX = 2100


def en_digits(value: object) -> str:
    """Return ``value`` with Persian and Arabic-Indic digits as ASCII."""
    return str(value).translate(_EN_DIGITS)


def fa_digits(value: object) -> str:
    """Return ``value`` with ASCII digits as Persian digits."""
    return str(value).translate(_FA_DIGITS)


def today_in(timezone: str = DEFAULT_TIMEZONE) -> date:
    """Today's local date in the sprint timezone."""
    return datetime.now(ZoneInfo(timezone)).date()


def format_date(value: date, *, today: date | None = None) -> str:
    """``2026-12-08 (۱۷ آذر)`` — ISO Gregorian, Jalali in parentheses.

    The Jalali year appears only when it differs from ``today``'s Jalali year,
    so an ordinary sprint message stays short and a cross-Nowruz date stays
    unambiguous.
    """
    day = _as_date(value)
    reference = _as_date(today) if today is not None else today_in()
    return f"{day.isoformat()} ({_jalali_label(day, reference)})"


def format_moment(value: date | datetime | str | None, *, today: date | None = None) -> str:
    """A deadline or timestamp: the date with Jalali, the clock kept Latin.

    A date-only value renders ``2026-12-08 (۱۷ آذر)``; a value that carries a
    time renders ``2026-12-08 (۱۷ آذر) 23:59``. ``None`` is the empty marker.
    """
    if value is None or value == "":
        return "—"
    if isinstance(value, datetime):
        return f"{format_date(value.date(), today=today)} {value.strftime('%H:%M')}"
    if isinstance(value, date):
        return format_date(value, today=today)
    text = str(value)
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return text
    label = format_date(moment.date(), today=today)
    if "T" in text or " " in text:
        return f"{label} {moment.strftime('%H:%M')}"
    return label


def format_range(start: date, end: date, *, today: date | None = None) -> str:
    """``2026-12-08 → 2026-12-19 (۱۷ آذر → ۲۸ آذر)`` — one parenthetical."""
    first = _as_date(start)
    last = _as_date(end)
    if first == last:
        return format_date(first, today=today)
    reference = _as_date(today) if today is not None else today_in()
    labels = f"{_jalali_label(first, reference)} → {_jalali_label(last, reference)}"
    return f"{first.isoformat()} → {last.isoformat()} ({labels})"


def parse_date(
    text: str,
    *,
    window: tuple[date, date] | None = None,
    today: date | None = None,
) -> date:
    """Parse a Persian or Gregorian date phrase into a Gregorian ``date``.

    Accepted shapes, after Persian/Arabic digit normalisation:

    * Gregorian ISO: ``2026-12-08`` or ``2026/12/08``.
    * Jalali numeric: ``1405/09/17`` (first component 1200–1599).
    * Month name: ``۱۹ آذر`` or ``۱۹ آذر ۱۴۰۵``.

    A year-less month-name date resolves inside ``window`` when the caller has
    one (the sprint window for a declared day off); otherwise the nearest
    occurrence around ``today`` wins and a tie prefers the future. Zero or two
    candidates inside a window raise :class:`UsageError` instead of guessing.
    Relative words ("امروز") are the skill's job, not this parser's.
    """
    if not isinstance(text, str):
        raise UsageError("date must be text", code="USAGE_ERROR")
    normalized = " ".join(en_digits(text).split())
    if not normalized:
        raise UsageError("date is empty", code="USAGE_ERROR")

    numeric = _NUMERIC.match(normalized)
    if numeric:
        year, month, day = (int(part) for part in numeric.groups())
        if len(numeric.group(1)) < 4:
            raise UsageError(
                "write the full year (a two-digit year is ambiguous)",
                code="USAGE_ERROR",
            )
        if _JALALI_YEAR_MIN <= year <= _JALALI_YEAR_MAX:
            return _from_jalali(year, month, day)
        if _GREGORIAN_YEAR_MIN <= year <= _GREGORIAN_YEAR_MAX:
            return _from_gregorian(year, month, day)
        raise UsageError(
            f"year {year} is neither a Jalali nor a Gregorian year",
            code="USAGE_ERROR",
        )

    named = _MONTH_NAME.match(normalized)
    if named:
        day = int(named.group(1))
        month = _month_number(named.group(2))
        reference = _as_date(today) if today is not None else today_in()
        if named.group(3) is None:
            return _resolve_yearless(month, day, reference=reference, window=window)
        year_text = named.group(3)
        if len(year_text) < 4:
            raise UsageError(
                "write the full Jalali year (a two-digit year is ambiguous)",
                code="USAGE_ERROR",
            )
        year = int(year_text)
        if not _JALALI_YEAR_MIN <= year <= _JALALI_YEAR_MAX:
            raise UsageError(
                f"{year} is not a Jalali year",
                code="USAGE_ERROR",
            )
        return _from_jalali(year, month, day)

    raise UsageError(
        "unrecognised date; use YYYY-MM-DD, 1405/09/17, or ۱۹ آذر",
        code="USAGE_ERROR",
    )


def _as_date(value: date) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise TypeError(f"expected a date, got {type(value).__name__}")


def _fold(text: str) -> str:
    folded = text.translate(_LETTER_FOLD)
    return "".join(ch for ch in folded if not unicodedata.combining(ch)).strip()


def _month_number(name: str) -> int:
    folded = _fold(name)
    for index, month in enumerate(PERSIAN_MONTHS, start=1):
        if _fold(month) == folded:
            return index
    raise UsageError(f"unknown month name {name!r}", code="USAGE_ERROR")


def _from_jalali(year: int, month: int, day: int) -> date:
    try:
        return jdatetime.date(year, month, day).togregorian()
    except ValueError as exc:
        raise UsageError(f"invalid Jalali date: {exc}", code="USAGE_ERROR") from exc


def _from_gregorian(year: int, month: int, day: int) -> date:
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise UsageError(f"invalid Gregorian date: {exc}", code="USAGE_ERROR") from exc


def _jalali_label(value: date, reference: date) -> str:
    jalali = jdatetime.date.fromgregorian(date=value)
    anchor = jdatetime.date.fromgregorian(date=reference)
    label = f"{fa_digits(jalali.day)} {PERSIAN_MONTHS[jalali.month - 1]}"
    if jalali.year != anchor.year:
        label += f" {fa_digits(jalali.year)}"
    return label


def _resolve_yearless(
    month: int,
    day: int,
    *,
    reference: date,
    window: tuple[date, date] | None,
) -> date:
    anchor = jdatetime.date.fromgregorian(date=reference)
    years = (anchor.year - 1, anchor.year, anchor.year + 1)

    if window is None:
        candidates = [
            candidate
            for candidate in (_jalali_or_none(year, month, day) for year in years)
            if candidate is not None
        ]
        if not candidates:
            raise UsageError(
                f"no {PERSIAN_MONTHS[month - 1]} {day} near {reference.isoformat()}",
                code="USAGE_ERROR",
            )
        # Nearest occurrence; a tie prefers the future so planning stays forward.
        return min(candidates, key=lambda item: (abs((item - reference).days), item < reference))

    low, high = _as_date(window[0]), _as_date(window[1])
    if high < low:
        raise UsageError("date window is reversed", code="USAGE_ERROR")
    candidates = [
        candidate
        for candidate in (_jalali_or_none(year, month, day) for year in years)
        if candidate is not None and low <= candidate <= high
    ]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise UsageError(
            f"date falls outside {low.isoformat()} to {high.isoformat()}; give the Jalali year",
            code="USAGE_ERROR",
        )
    raise UsageError(
        "date is ambiguous inside that window; give the Jalali year",
        code="USAGE_ERROR",
    )


def _jalali_or_none(year: int, month: int, day: int) -> date | None:
    try:
        return jdatetime.date(year, month, day).togregorian()
    except ValueError:
        return None


__all__ = (
    "DEFAULT_TIMEZONE",
    "PERSIAN_MONTHS",
    "en_digits",
    "fa_digits",
    "format_date",
    "format_moment",
    "format_range",
    "parse_date",
    "today_in",
)
