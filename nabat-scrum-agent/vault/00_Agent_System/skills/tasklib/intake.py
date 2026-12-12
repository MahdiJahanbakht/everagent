"""The intake state machine: questions, proposals, attempts, and expiry.

A Draft holds at most one ``pending`` question. This module owns the question
order, the accepted form of every answer, the missing-field computation, the
parked-task bookkeeping, and the one re-ask after a question expires. It is
pure: it reads and mutates a Draft mapping but never touches a file, a lock, or
the clock of its own accord (callers pass ``now``).

The command layer owns identity, locking, persistence, audit, and checkpoints.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Mapping

from . import config_schema, language, model

# The question order from D6. ``assignee`` is skipped for self intake: the
# Draft owner is the assignee and is never asked who they are.
FIELD_ORDER = (
    "title",
    "assignee",
    "cause",
    "proposed_solution",
    "acceptance_criteria",
    "hours_needed",
)

EDITABLE_FIELDS = FIELD_ORDER

PROPOSAL_KEYS = model.PROPOSAL_KEYS

EXPIRY_HOURS = 24
MAX_ATTEMPTS = 2

QUESTION = {
    "title": "عنوان تسک چیست؟ یک خط با 1 تا 255 نویسه بفرستید.",
    "assignee": "مسئول این تسک کیست؟ یک نام کاربری ثبت‌شده در Mattermost یا `me` بفرستید.",
    "cause": "این کار چرا اهمیت دارد؟ یک یا دو جمله بفرستید.",
    "proposed_solution": "این کار چطور باید حل شود؟ یک یا دو جمله بفرستید.",
    "acceptance_criteria": (
        "وقتی این کار تمام شد چه چیزی باید درست باشد؟ یک یا چند معیار بفرستید، "
        "هر کدام در یک خط یا جداشده با `;`."
    ),
    "hours_needed": (
        "این کار چند ساعت یا چند روز طول می‌کشد؟ یک عدد ساعت با گام 0.5 بفرستید، "
        "مثلاً 4 یا 4.5، یا روز: «۲ روز»، «نیم‌روز»، «۱.۵ روز» یا «یک روز و نیم»."
    ),
}

# The accepted estimate forms, named in every rejection. Day and half-day are
# input units only: they are converted here and never stored or re-rendered.
ACCEPTED_HOURS = (
    "عدد ساعت مثل 4 یا 4.5، یا روز: «۲ روز»، «نیم‌روز»، «۱.۵ روز» یا «یک روز و نیم»"
)

ACCEPTED = {
    "title": "یک خط با 1 تا 255 نویسه",
    "assignee": "یک نام کاربری ثبت‌شده در Mattermost",
    "cause": "یک یا چند جمله غیرخالی",
    "proposed_solution": "یک یا چند جمله غیرخالی",
    "acceptance_criteria": "یک یا چند معیار غیرخالی",
    "hours_needed": ACCEPTED_HOURS,
}

_AUDIT_RESET_ACTIONS = (
    "intake.answered",
    "intake.proposal_saved",
    "intake.resumed",
    "task.added",
    "task.edited",
    "task.ready",
    "task.cancelled",
)


class FieldValueError(Exception):
    """One rejected answer, carrying the manifest code and accepted form."""

    def __init__(
        self,
        code: str,
        field: str,
        what_failed: str,
        *,
        accepted: str | None = None,
        value: Any = None,
    ) -> None:
        super().__init__(what_failed)
        self.code = code
        self.field = field
        self.what_failed = what_failed
        self.accepted = accepted or ACCEPTED.get(field, "یک مقدار اصلاح‌شده")
        self.value = value


# ── Pending shape ───────────────────────────────────────────────────────────


def empty_pending() -> dict[str, Any]:
    return {
        "action": None,
        "task_id": None,
        "field": None,
        "question": None,
        "proposal": _proposal(),
        "attempts": 0,
        "asked_at": None,
        "expires_at": None,
    }


def _proposal() -> dict[str, Any]:
    return {
        "title": None,
        "cause": None,
        "proposed_solution": None,
        "acceptance_criteria": [],
        "hours_needed": None,
    }


def _expires(at: str) -> str:
    try:
        asked = datetime.fromisoformat(str(at))
    except (TypeError, ValueError):
        return at
    return (asked + timedelta(hours=EXPIRY_HOURS)).replace(microsecond=0).isoformat()


def new_pending(task_id: str, field: str, *, at: str) -> dict[str, Any]:
    return {
        "action": "intake_question",
        "task_id": task_id,
        "field": field,
        "question": QUESTION[field],
        "proposal": _proposal(),
        "attempts": 0,
        "asked_at": at,
        "expires_at": _expires(at),
    }


# ── Missing fields and question order ───────────────────────────────────────


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def hours_accepted(value: Any) -> bool:
    if not _number(value):
        return False
    number = float(value)
    return number > 0 and abs(round(number * 2) - number * 2) <= 1e-9


def missing_fields(task: Mapping[str, Any], developer: str) -> list[str]:
    """The ordered fields this task still needs. Self assignees are inferred."""
    missing: list[str] = []
    title = task.get("title")
    if not _text(title) or len(str(title).strip()) > model.MAX_TITLE_LENGTH:
        missing.append("title")
    assignee = task.get("assignee")
    if not _text(assignee) or str(assignee).strip().lower() != str(developer).strip().lower():
        missing.append("assignee")
    if not _text(task.get("cause")):
        missing.append("cause")
    if not _text(task.get("proposed_solution")):
        missing.append("proposed_solution")
    criteria = task.get("acceptance_criteria")
    if not isinstance(criteria, list) or not any(_text(item) for item in criteria):
        missing.append("acceptance_criteria")
    if not hours_accepted(task.get("hours_needed")):
        missing.append("hours_needed")
    return missing


def next_question(task: Mapping[str, Any], developer: str) -> tuple[str, str] | None:
    """The first missing field and its question, or ``None`` when complete."""
    missing = missing_fields(task, developer)
    if not missing:
        return None
    return missing[0], QUESTION[missing[0]]


def awaiting_assignee_confirmation(task: Mapping[str, Any]) -> bool:
    """A manager-seeded task is not ready until its assignee confirms content."""
    confirmation = task.get("assignee_confirmation")
    if not isinstance(confirmation, Mapping):
        return False
    return confirmation.get("state") in ("pending", "change_requested")


def draft_missing_fields(metadata: Mapping[str, Any]) -> dict[str, list[str]]:
    developer = str(metadata.get("developer") or "")
    result: dict[str, list[str]] = {}
    for task in metadata.get("tasks") or []:
        if not isinstance(task, Mapping) or task.get("state") == "cancelled":
            continue
        missing = missing_fields(task, developer)
        if missing:
            result[str(task.get("id"))] = missing
    return result


# ── Task ordering and summaries ─────────────────────────────────────────────


def task_order(task: Mapping[str, Any]) -> tuple[int, str]:
    identifier = str(task.get("id") or "")
    if "-T" in identifier:
        tail = identifier.rsplit("-T", 1)[1]
        if tail.isdigit():
            return int(tail), identifier
    return 2**31, identifier


def ordered_tasks(metadata: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    tasks = [task for task in metadata.get("tasks") or [] if isinstance(task, Mapping)]
    tasks.sort(key=task_order)
    return tasks


def parked_task_ids(metadata: Mapping[str, Any]) -> set[str]:
    """Tasks parked after repeated invalid answers, read from the audit.

    ``intake.parked`` marks a task; a later answered/edited/ready/cancelled
    event for the same task clears it. The audit is canonical, so no extra
    schema field is needed.
    """
    parked: dict[str, bool] = {}
    for entry in metadata.get("audit") or []:
        if not isinstance(entry, Mapping):
            continue
        task_id = entry.get("task_id")
        if not task_id:
            continue
        action = entry.get("action")
        if action == "intake.parked":
            parked[str(task_id)] = True
        elif action in _AUDIT_RESET_ACTIONS:
            parked[str(task_id)] = False
    return {task_id for task_id, value in parked.items() if value}


def task_summary(task: Mapping[str, Any], *, developer: str, parked: bool = False) -> dict[str, Any]:
    criteria = task.get("acceptance_criteria")
    return {
        "id": task.get("id"),
        "title": task.get("title"),
        "state": task.get("state"),
        "assignee": task.get("assignee"),
        "hours_needed": task.get("hours_needed"),
        "criteria_count": len([item for item in criteria or [] if _text(item)])
        if isinstance(criteria, list)
        else 0,
        "missing_fields": missing_fields(task, developer),
        "parked": parked,
    }


def task_summaries(metadata: Mapping[str, Any]) -> list[dict[str, Any]]:
    developer = str(metadata.get("developer") or "")
    parked = parked_task_ids(metadata)
    return [
        task_summary(task, developer=developer, parked=str(task.get("id")) in parked)
        for task in ordered_tasks(metadata)
    ]


def find_task(metadata: Mapping[str, Any], task_id: str) -> Mapping[str, Any] | None:
    for task in ordered_tasks(metadata):
        if str(task.get("id")) == str(task_id):
            return task
    return None


# ── Estimate units: the one day/half-day converter ──────────────────────────
#
# Day and half-day are input units only. This section converts a developer's
# phrase into hours at ``capacity.estimate_hours_per_day`` (8 by default) and
# stops there: nothing below stores or renders a day unit. A capacity day stays
# nine hours, so a leave half-day (4.5h) is converted in ``tasklib.capacity``,
# never here.

DEFAULT_ESTIMATE_HOURS_PER_DAY = config_schema.DEFAULT_ESTIMATE_HOURS_PER_DAY

# Persian and Arabic keyboard variants fold before matching; ZWNJ and the
# Arabic decimal separator are part of what people actually type.
_ESTIMATE_FOLD = str.maketrans(
    {
        "ي": "ی",
        "ك": "ک",
        "\u200c": "",
        "\u200d": "",
        "\u200e": "",
        "\u200f": "",
        "\u066b": ".",
        "\u066c": "",
    }
)

_PERSIAN_CARDINALS = {
    "یک": 1,
    "دو": 2,
    "سه": 3,
    "چهار": 4,
    "پنج": 5,
    "شش": 6,
    "شیش": 6,
    "هفت": 7,
    "هشت": 8,
    "نه": 9,
    "ده": 10,
    "یازده": 11,
    "دوازده": 12,
}

_NUMBER_TOKEN = r"(?:\d+(?:\.\d+)?|" + "|".join(_PERSIAN_CARDINALS) + ")"

_HALF_DAY = re.compile(r"^(?:نیم\s*روز|half\s*(?:a\s+)?day|halfday)$")
_QUARTER_DAY = re.compile(
    r"^(?:ربع\s*روز|یک\s*چهارم\s*روز|quarter\s*(?:of\s*(?:a\s+)?)?day)$"
)
_ONE_DAY = re.compile(r"^(?:روز|day|d)$")
_DAY_FORM = re.compile(
    rf"^(?P<num>{_NUMBER_TOKEN})\s*(?:روز|days?|d)"
    r"(?:\s*(?:و\s*نیم|and\s*(?:a\s+)?half))?$"
)
_HOURS_FORM = re.compile(
    rf"^(?P<num>-?{_NUMBER_TOKEN})\s*(?:h|hours?|ساعت)?$"
)


class EstimateError(ValueError):
    """One estimate phrase that is not a positive 0.5-step amount of hours."""

    def __init__(self, what_failed: str, *, raw: Any) -> None:
        super().__init__(what_failed)
        self.what_failed = what_failed
        self.raw = raw


@dataclass(frozen=True)
class Estimate:
    """Hours plus the developer's original phrase when a day unit was used."""

    hours: float
    phrase: str | None = None

    @property
    def value(self) -> int | float:
        return int(self.hours) if self.hours.is_integer() else self.hours

    @property
    def is_day_unit(self) -> bool:
        return self.phrase is not None


def _estimate_text(raw: Any) -> str:
    normalised = language.en_digits(str(raw or "")).translate(_ESTIMATE_FOLD)
    return re.sub(r"\s+", " ", normalised).strip().lower()


def _estimate_rate(hours_per_day: Any) -> float:
    if isinstance(hours_per_day, bool) or not isinstance(hours_per_day, (int, float)):
        raise ValueError("estimate hours per day must be a number")
    rate = float(hours_per_day)
    if rate <= 0 or not _is_half_step(rate):
        raise ValueError("estimate hours per day must be a positive multiple of 0.5")
    return rate


def _is_half_step(value: float) -> bool:
    return abs(round(float(value) * 2) - float(value) * 2) <= 1e-9


def _cardinal(token: str) -> float:
    if token in _PERSIAN_CARDINALS:
        return float(_PERSIAN_CARDINALS[token])
    return float(token)


def _day_days(text: str) -> float | None:
    """Days named by a recognised phrase, or ``None`` when it is not a day form."""
    if _HALF_DAY.match(text):
        return 0.5
    if _QUARTER_DAY.match(text):
        return 0.25
    if _ONE_DAY.match(text):
        return 1.0
    match = _DAY_FORM.match(text)
    if not match:
        return None
    days = _cardinal(match.group("num"))
    if "نیم" in text or "half" in text:
        days += 0.5
    return days


def is_day_estimate(raw: Any) -> bool:
    """Whether the phrase names a day unit (so it never belongs in storage)."""
    if not isinstance(raw, str):
        return False
    return _day_days(_estimate_text(raw)) is not None


def _hours_text(value: float) -> str:
    number = float(value)
    return f"{int(number)}" if number.is_integer() else f"{number:g}"


def _checked_estimate(
    hours: float, *, raw: Any, phrase: str | None = None
) -> Estimate:
    if hours <= 0:
        raise EstimateError("hours_needed must be positive", raw=raw)
    if not _is_half_step(hours):
        if phrase is None:
            raise EstimateError("hours_needed must be a multiple of 0.5", raw=raw)
        raise EstimateError(
            f"«{phrase}» معادل {language.fa_digits(_hours_text(hours))} ساعت است "
            "که روی گام 0.5 نمی‌افتد",
            raw=raw,
        )
    return Estimate(hours=hours, phrase=phrase)


def parse_estimate(
    raw: Any,
    *,
    hours_per_day: float = DEFAULT_ESTIMATE_HOURS_PER_DAY,
) -> Estimate:
    """Convert one estimate phrase into hours at the configured estimate day.

    A bare number means hours; ``8h`` and ``8 ساعت`` work. Day forms are
    ``روز`` / ``day`` / ``d``, ``نیم‌روز`` / ``half day``, ``quarter day``, and
    a number with a half suffix (``1.5 روز``, «یک روز و نیم»). A day fraction
    whose hours do not land on the 0.5 step is refused instead of rounded.
    """
    rate = _estimate_rate(hours_per_day)
    if isinstance(raw, bool):
        raise EstimateError(f"hours_needed must be a number; {raw!r} is not", raw=raw)
    if isinstance(raw, (int, float)):
        return _checked_estimate(float(raw), raw=raw)

    text = _estimate_text(raw)
    if not text:
        raise EstimateError(f"hours_needed must be a number; {raw!r} is not", raw=raw)

    days = _day_days(text)
    if days is not None:
        phrase = " ".join(str(raw).split())
        return _checked_estimate(days * rate, raw=raw, phrase=phrase)

    match = _HOURS_FORM.match(text)
    if not match:
        raise EstimateError(f"hours_needed must be a number; {raw!r} is not", raw=raw)
    return _checked_estimate(_cardinal(match.group("num")), raw=raw)


def estimate_confirmation(raw: Any, value: Any) -> str | None:
    """The one echo of a day phrase, or ``None`` when the input was hours.

    «نیم‌روز ≈ ۴ ساعت ثبت شد» — the developer's own phrase, once, followed by
    the recorded hours. The day unit never returns as a rendered value.
    """
    if not is_day_estimate(raw):
        return None
    phrase = " ".join(str(raw).split())
    return (
        f"{phrase} ≈ {language.fa_digits(_hours_text(float(value)))} ساعت ثبت شد"
    )


# ── Value parsing ───────────────────────────────────────────────────────────

_CRITERIA_SPLIT = ("\n", ";")


def _split_criteria(raw: Any) -> list[str]:
    if isinstance(raw, list):
        parts = [str(item) for item in raw]
    else:
        text = str(raw or "")
        parts = [text]
        for separator in _CRITERIA_SPLIT:
            parts = [piece for part in parts for piece in part.split(separator)]
    return [part.strip() for part in parts if part.strip()]


def parse_field(
    field: str,
    raw: Any,
    *,
    hours_per_day: float | None = None,
) -> Any:
    """Parse and validate one answer, raising :class:`FieldValueError`.

    ``hours_per_day`` is the configured estimate day and applies only to
    ``hours_needed``; ``None`` means the shipped 8-hour default. Callers that
    can read the config pass it only when the phrase names a day unit.
    """
    if field == "title":
        value = str(raw or "").strip()
        if not value:
            raise FieldValueError(
                "INVALID_TITLE", field, "the title cannot be empty", value=raw
            )
        if len(value) > model.MAX_TITLE_LENGTH:
            raise FieldValueError(
                "INVALID_TITLE",
                field,
                f"the title is {len(value)} characters; the limit is "
                f"{model.MAX_TITLE_LENGTH}",
                value=raw,
            )
        return value
    if field in ("cause", "proposed_solution"):
        value = str(raw or "").strip()
        if not value:
            label = "the cause" if field == "cause" else "the proposed solution"
            raise FieldValueError("INVALID_VALUE", field, f"{label} cannot be empty", value=raw)
        return value
    if field == "acceptance_criteria":
        criteria = _split_criteria(raw)
        if not criteria:
            raise FieldValueError(
                "INVALID_CRITERIA",
                field,
                "at least one non-empty acceptance criterion is required",
                value=raw,
            )
        return criteria
    if field == "hours_needed":
        try:
            estimate = parse_estimate(
                raw,
                hours_per_day=(
                    DEFAULT_ESTIMATE_HOURS_PER_DAY
                    if hours_per_day is None
                    else hours_per_day
                ),
            )
        except EstimateError as error:
            raise FieldValueError(
                "INVALID_HOURS",
                field,
                error.what_failed,
                accepted=ACCEPTED_HOURS,
                value=raw,
            ) from None
        return estimate.value
    raise FieldValueError(
        "INVALID_VALUE", field, f"{field!r} is not an intake field", value=raw
    )


def proposal_value(
    field: str, value: Any, *, hours_per_day: float | None = None
) -> Any:
    """The unconfirmed form stored in ``pending.proposal``."""
    if field == "acceptance_criteria":
        return _split_criteria(value)
    try:
        return parse_field(field, value, hours_per_day=hours_per_day)
    except FieldValueError:
        return value


def proposal_text(field: str, value: Any) -> str:
    """Render a stored proposal back into the text a sender would confirm."""
    if isinstance(value, list):
        return "\n".join(str(item) for item in value)
    return "" if value is None else str(value)


def failure_message(error: FieldValueError, *, task_id: str | None) -> str:
    next_action = (
        f"دوباره پاسخ را بفرستید، یا `task edit --task-id {task_id} --field {error.field} "
        "--value <value>` را بزنید"
        if task_id
        else "دوباره پاسخ را بفرستید"
    )
    return f"{error.what_failed}؛ پذیرفته‌شده: {error.accepted}؛ قدم بعدی: {next_action}"


# ── Pending view, expiry, and refresh ───────────────────────────────────────


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def expired(pending: Mapping[str, Any], *, now: datetime) -> bool:
    if pending.get("action") != "intake_question":
        return False
    expires = _parse_time(pending.get("expires_at"))
    if expires is None:
        return False
    if expires.tzinfo is None and now.tzinfo is not None:
        expires = expires.replace(tzinfo=now.tzinfo)
    return expires <= now


def already_reasked(metadata: Mapping[str, Any], task_id: str, field: str) -> bool:
    """Whether this exact question was already re-asked after an expiry."""
    entries = [entry for entry in metadata.get("audit") or [] if isinstance(entry, Mapping)]
    last_answer = -1
    for index, entry in enumerate(entries):
        if entry.get("action") == "intake.answered" and str(entry.get("task_id")) == str(task_id):
            last_answer = index
    for entry in entries[last_answer + 1 :]:
        if entry.get("action") != "intake.reasked":
            continue
        if str(entry.get("task_id")) != str(task_id):
            continue
        if f"field={field}" in str(entry.get("detail") or ""):
            return True
    return False


def reask(pending: dict[str, Any], *, at: str) -> None:
    pending["asked_at"] = at
    pending["expires_at"] = _expires(at)


def pending_view(
    metadata: Mapping[str, Any], *, now: datetime | None = None
) -> dict[str, Any] | None:
    """The current question, with expiry and parked facts, or ``None``."""
    pending = metadata.get("pending")
    if not isinstance(pending, Mapping):
        return None
    current = now or datetime.now().astimezone()
    parked = parked_task_ids(metadata)
    action = pending.get("action")
    task_id = pending.get("task_id")
    is_parked = bool(task_id) and str(task_id) in parked
    if action is None and not is_parked:
        return None
    task = find_task(metadata, str(task_id)) if task_id else None
    missing = missing_fields(task, str(metadata.get("developer") or "")) if task else []
    return {
        "action": action,
        "task_id": task_id,
        "field": pending.get("field"),
        "question": pending.get("question"),
        "proposal": model.jsonable(pending.get("proposal") or {}),
        "attempts": pending.get("attempts") or 0,
        "asked_at": pending.get("asked_at"),
        "expires_at": pending.get("expires_at"),
        "expired": expired(pending, now=current),
        "parked": is_parked,
        "missing_fields": missing,
        "task": task_summary(task, developer=str(metadata.get("developer") or ""))
        if task
        else None,
        "next_action": _next_action(action, is_parked, task_id, pending.get("field")),
    }


def _next_action(
    action: Any, parked: bool, task_id: Any, field: Any
) -> str | None:
    if parked:
        return f"وقتی آماده بودید `task edit --task-id {task_id} --field {field} --value <value>` را بفرستید"
    if action == "intake_question":
        return "به این پرسش با `pending answer --value <value> --confirm` پاسخ دهید"
    if action:
        return f"به پرسش {action} پاسخ دهید"
    return None


def clear_pending(metadata: dict[str, Any]) -> None:
    metadata["pending"] = empty_pending()


def refresh_pending(metadata: dict[str, Any], *, at: str) -> dict[str, Any] | None:
    """Keep one question per Draft, or clear it when nothing is missing.

    An active question is preserved while its task is drafting and its field is
    still missing, so a reply that was not an answer never loses the question.
    Otherwise the first incomplete, non-parked drafting task gets a fresh
    question with a fresh 24h window.
    """
    developer = str(metadata.get("developer") or "")
    pending = metadata.get("pending")
    if isinstance(pending, Mapping) and pending.get("action") == "intake_question":
        task = find_task(metadata, str(pending.get("task_id") or ""))
        field = pending.get("field")
        if (
            task is not None
            and task.get("state") == "drafting"
            and field in missing_fields(task, developer)
        ):
            return pending_view(metadata)
    parked = parked_task_ids(metadata)
    for task in ordered_tasks(metadata):
        if task.get("state") != "drafting" or str(task.get("id")) in parked:
            continue
        missing = missing_fields(task, developer)
        if not missing:
            continue
        metadata["pending"] = new_pending(str(task.get("id")), missing[0], at=at)
        return pending_view(metadata)
    clear_pending(metadata)
    return None


def last_submission(metadata: Mapping[str, Any]) -> dict[str, Any] | None:
    for entry in reversed(list(metadata.get("audit") or [])):
        if isinstance(entry, Mapping) and entry.get("action") == "intake.submitted":
            return {
                "at": entry.get("at"),
                "by": entry.get("by"),
                "seq": entry.get("seq"),
            }
    return None


__all__ = (
    "ACCEPTED_HOURS",
    "DEFAULT_ESTIMATE_HOURS_PER_DAY",
    "Estimate",
    "EstimateError",
    "FIELD_ORDER",
    "EDITABLE_FIELDS",
    "QUESTION",
    "ACCEPTED",
    "EXPIRY_HOURS",
    "MAX_ATTEMPTS",
    "FieldValueError",
    "estimate_confirmation",
    "is_day_estimate",
    "parse_estimate",
    "empty_pending",
    "new_pending",
    "missing_fields",
    "next_question",
    "awaiting_assignee_confirmation",
    "draft_missing_fields",
    "task_order",
    "ordered_tasks",
    "parked_task_ids",
    "task_summary",
    "task_summaries",
    "find_task",
    "parse_field",
    "proposal_value",
    "proposal_text",
    "failure_message",
    "expired",
    "already_reasked",
    "reask",
    "pending_view",
    "clear_pending",
    "refresh_pending",
    "last_submission",
)
