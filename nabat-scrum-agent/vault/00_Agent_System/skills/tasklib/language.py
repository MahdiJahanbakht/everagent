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

from .errors import READERS, UsageError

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

# ── The person-facing voice ─────────────────────────────────────────────────

# A person-facing failure is «problem؛ action» (ADR 0004): what is wrong, the
# Persian semicolon, then the one thing the person can do, last. Ids, numbers,
# commands and enum values stay Latin and go inside backticks, so the copy
# never contains an English sentence. The four exemplars below are the final
# voice S5–S13 copy; do not invent a second shape.

_PERSIAN_LETTER = re.compile(r"[\u0600-\u06FF]")
_BACKTICKED = re.compile(r"`[^`]*`")
_LATIN_RUN = re.compile(r"[A-Za-z][A-Za-z'’_-]*(?:\s+[A-Za-z][A-Za-z'’_-]*){3,}")
_GREETING = re.compile(r"^(?:سلام|درود|وقت بخیر|روز بخیر)\b")

# Canonical person-reader failures. Each is copied verbatim by later slices;
# the test suite composes them through ``failure`` and pins the shape.
EXEMPLARS = (
    {
        "reader": "person",
        "problem": "پاسخ شما برای `hours_needed` عدد معتبر نیست",
        "action": "یک عدد مثبت با گام 0.5 بفرستید",
    },
    {
        "reader": "person",
        "problem": "روزی که اعلام کرده‌اید بیرون از بازه اسپرینت است",
        "action": "تاریخ را داخل تقویم اسپرینت بفرستید یا از مدیر بخواهید تقویم را اصلاح کند",
    },
    {
        "reader": "person",
        "problem": "این درخواست همتا دیگر قابل پذیرش نیست",
        "action": "وضعیت آن را با `request status` ببینید و اگر لازم است درخواست تازه‌ای بسازید",
    },
    {
        "reader": "person",
        "problem": "شما اجازه انجام این کار را ندارید",
        "action": "از مدیر بخواهید دسترسی لازم را بدهد یا با صاحب تسک هماهنگ کنید",
    },
)

# The two remaining readers, pinned so later slices copy the framing rule.
OPERATOR_EXEMPLAR = {
    "reader": "operator",
    "problem": "the sprint registry record is unreadable: <exact provider error>",
    "action": "این خطا را به مدیر سیستم بگویید تا رکورد رجیستری را بررسی کند",
}
AGENT_EXEMPLAR = "the command is missing --sprint"

# ── Vault commit messages ───────────────────────────────────────────────────

# The fixed subject vocabulary (D9). Every vault commit message starts with one
# of these five subjects; ids, dates, sprint names and paths stay Latin after it.
COMMIT_SUBJECTS = {
    "intake": "دریافت برنامه",
    "kickoff": "آغاز اسپرینت",
    "lifecycle": "چرخه اسپرینت",
    "report": "گزارش روزانه",
    "audit": "ممیزی شبانه",
}

# The intake checkpoint's phase, in Persian. Producers pass the stored event
# name; no module writes the human words itself.
COMMIT_PHASES = {
    "task ready": "تسک آماده",
    "task cancelled": "تسک لغو شد",
    "declarations confirmed": "اعلام ظرفیت تأیید شد",
    "submitted": "پیش‌نویس ارسال شد",
    "task written": "تسک در Jira نوشته شد",
    "day boundary": "مرز روز",
    "stop": "توقف",
}


def failure(
    what_is_wrong: str,
    what_to_do: str | None = None,
    *,
    reader: str = "person",
) -> str:
    """Compose one failure in the voice of its reader (ADR 0004).

    ``person``
        Persian, second person plural, ``problem؛ action``: the action clause
        is last and is the only thing the person has to do. Domain terms use
        their `_Persian_` rendering from ``GLOSSARY.md``; ids, numbers
        and commands stay Latin inside backticks. No greeting, emoji or
        exclamation mark, and no English sentence.

    ``operator``
        The exact English diagnostic is kept verbatim; ``what_to_do`` is a
        Persian sentence telling the person that an admin must repair it.

    ``agent``
        English text returned unchanged. It is never repeated to a person;
        :func:`relayable` says so.

    The function raises :class:`ValueError` when a person- or operator-reader
    failure breaks the shape, because that is a programming error in the
    calling module, not something a person can fix.
    """
    if reader not in READERS:
        raise ValueError(f"unknown reader {reader!r}; expected one of {READERS}")
    wrong = str(what_is_wrong).strip()
    if not wrong:
        raise ValueError("a failure needs a problem clause")
    if reader == "agent":
        return wrong
    if what_to_do is None or not str(what_to_do).strip():
        raise ValueError("a person- or operator-reader failure needs an action clause")
    action = str(what_to_do).strip()
    if reader == "person":
        _check_person_part(wrong, "problem")
        _check_person_part(action, "action")
    else:
        _check_person_part(action, "action")
    return f"{wrong}؛ {action}"


def relayable(reader: str) -> bool:
    """Whether a failure in ``reader``'s voice may be repeated to a person."""
    if reader not in READERS:
        raise ValueError(f"unknown reader {reader!r}; expected one of {READERS}")
    return reader != "agent"


def vault_commit(
    kind: str,
    *,
    developer: str | None = None,
    sprint: str | None = None,
    phase: str | None = None,
    action: str | None = None,
    number: int | str | None = None,
    day: date | str | None = None,
    path: str | None = None,
) -> str:
    """Compose one vault commit message (D9).

    ``kind`` selects the fixed Persian subject from :data:`COMMIT_SUBJECTS`;
    everything else is appended after it and stays Latin — usernames, sprint
    names, command tokens, ``#number`` and ISO dates. ``phase`` is the stored
    checkpoint event name, rendered through :data:`COMMIT_PHASES` so the
    message never carries an English word.

    This is the only place a vault commit message is composed. An unknown kind
    or phase is a programming error, not something the caller may fall back on.
    """
    subject = COMMIT_SUBJECTS.get(str(kind))
    if subject is None:
        raise ValueError(
            f"unknown vault commit kind {kind!r}; expected one of {tuple(COMMIT_SUBJECTS)}"
        )
    parts: list[str] = []
    for value in (developer, sprint, action):
        if value:
            parts.append(str(value))
    if phase:
        label = COMMIT_PHASES.get(str(phase))
        if label is None:
            raise ValueError(
                f"unknown vault commit phase {phase!r}; expected one of {tuple(COMMIT_PHASES)}"
            )
        parts.append(label)
    if number not in (None, ""):
        parts.append(f"#{number}")
    if day is not None:
        parts.append(day.isoformat() if isinstance(day, date) else str(day))
    if path:
        parts.append(str(path))
    if not parts:
        return subject
    return f"{subject}: {' · '.join(parts)}"


def _check_person_part(text: str, label: str) -> None:
    """Reject copy that cannot be part of the settled person voice."""
    if not _PERSIAN_LETTER.search(text):
        raise ValueError(f"{label} must be Persian, not English: {text!r}")
    if "!" in text:
        raise ValueError(f"{label} must not contain an exclamation mark: {text!r}")
    if any(unicodedata.category(char) == "So" for char in text):
        raise ValueError(f"{label} must not contain an emoji: {text!r}")
    if _GREETING.match(text):
        raise ValueError(f"{label} must not open with a greeting: {text!r}")
    if _LATIN_RUN.search(_BACKTICKED.sub(" ", text)):
        raise ValueError(f"{label} must not contain an English sentence: {text!r}")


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
        raise _clarify(
            "تاریخ باید متن باشد",
            "تاریخ را به شکل `2026-12-08` یا «۱۹ آذر» بفرستید",
        )
    normalized = " ".join(en_digits(text).split())
    if not normalized:
        raise _clarify(
            "تاریخ خالی است",
            "یک تاریخ مثل `2026-12-08` یا «۱۹ آذر» بفرستید",
        )

    numeric = _NUMERIC.match(normalized)
    if numeric:
        year, month, day = (int(part) for part in numeric.groups())
        if len(numeric.group(1)) < 4:
            raise _clarify(
                "سال دو رقمی دو سال را جواب می‌دهد",
                "سال را چهاررقمی بنویسید، مثل `1405/09/17`",
            )
        if _JALALI_YEAR_MIN <= year <= _JALALI_YEAR_MAX:
            return _from_jalali(year, month, day)
        if _GREGORIAN_YEAR_MIN <= year <= _GREGORIAN_YEAR_MAX:
            return _from_gregorian(year, month, day)
        raise _clarify(
            f"سال {year} نه جلالی است نه میلادی",
            "سال جلالی را بین 1200 تا 1599 یا سال میلادی را بین 1900 تا 2100 بنویسید",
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
            raise _clarify(
                "سال جلالی دو رقمی دو سال را جواب می‌دهد",
                "سال را چهاررقمی بنویسید، مثل «۱۹ آذر ۱۴۰۵»",
            )
        year = int(year_text)
        if not _JALALI_YEAR_MIN <= year <= _JALALI_YEAR_MAX:
            raise _clarify(
                f"سال {year} در بازه جلالی نیست",
                "سال جلالی را بین 1200 تا 1599 بنویسید",
            )
        return _from_jalali(year, month, day)

    raise _clarify(
        "تاریخ را نتوانستم بخوانم",
        "تاریخ را به شکل `2026-12-08`، `1405/09/17` یا «۱۹ آذر» بفرستید",
    )


def _clarify(problem: str, action: str) -> UsageError:
    """One person-facing clarifying question, never a guess and never two."""
    return UsageError(failure(problem, action), code="USAGE_ERROR")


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
    raise _clarify(
        f"نام ماه «{name}» را نمی‌شناسم",
        "نام ماه را از فروردین تا اسفند بنویسید یا تاریخ را عددی بفرستید",
    )


def _from_jalali(year: int, month: int, day: int) -> date:
    try:
        return jdatetime.date(year, month, day).togregorian()
    except ValueError as exc:
        raise UsageError(
            failure(
                "این تاریخ جلالی معتبر نیست",
                "روز و ماه را بررسی کنید و دوباره بفرستید",
            ),
            details={"value": f"{year}/{month}/{day}", "error": str(exc)},
            code="USAGE_ERROR",
        ) from exc


def _from_gregorian(year: int, month: int, day: int) -> date:
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise UsageError(
            failure(
                "این تاریخ میلادی معتبر نیست",
                "روز و ماه را بررسی کنید و دوباره بفرستید",
            ),
            details={"value": f"{year}/{month}/{day}", "error": str(exc)},
            code="USAGE_ERROR",
        ) from exc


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
            raise _clarify(
                "تاریخی با این روز و ماه نزدیک امروز پیدا نشد",
                "سال جلالی را هم بنویسید، مثل «۱۹ آذر ۱۴۰۵»",
            )
        # Nearest occurrence; a tie prefers the future so planning stays forward.
        return min(candidates, key=lambda item: (abs((item - reference).days), item < reference))

    low, high = _as_date(window[0]), _as_date(window[1])
    if high < low:
        raise _clarify(
            "بازه تاریخ برعکس است",
            "بازه را از تاریخ کوچک‌تر به تاریخ بزرگ‌تر بفرستید",
        )
    candidates = [
        candidate
        for candidate in (_jalali_or_none(year, month, day) for year in years)
        if candidate is not None and low <= candidate <= high
    ]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise _clarify(
            f"این تاریخ بیرون از بازه {format_date(low)} تا {format_date(high)} است",
            "سال جلالی را هم بنویسید یا تاریخی داخل بازه بفرستید",
        )
    raise _clarify(
        "این تاریخ در این بازه دو سال را جواب می‌دهد",
        "سال جلالی را هم بنویسید، مثل «۱۹ آذر ۱۴۰۵»",
    )


def _jalali_or_none(year: int, month: int, day: int) -> date | None:
    try:
        return jdatetime.date(year, month, day).togregorian()
    except ValueError:
        return None


__all__ = (
    "AGENT_EXEMPLAR",
    "COMMIT_PHASES",
    "COMMIT_SUBJECTS",
    "DEFAULT_TIMEZONE",
    "EXEMPLARS",
    "OPERATOR_EXEMPLAR",
    "PERSIAN_MONTHS",
    "READERS",
    "en_digits",
    "fa_digits",
    "failure",
    "format_date",
    "format_moment",
    "format_range",
    "parse_date",
    "relayable",
    "today_in",
    "vault_commit",
)
