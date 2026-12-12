"""Pure model for peer requests.

A peer request is a proposal from one person to another to own a unit of work.
It lives in the creator's Draft under ``requests``, it is never a Task, and it
contributes nothing to anyone's planned hours until the target accepts it.

This module owns the request shape, the request id, content validation, the
capacity preview, the delivery window, the deadline arithmetic, the
accept/counter/decline/withdraw shapes, and the cancellation rules. It performs
no I/O, so every rule here is testable in isolation; the command layer owns
identity, locks, audits, Draft writes, and the Mattermost call.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Iterable, Mapping, Sequence

from . import capacity as capacity_engine
from . import intake, language, model, scheduler as calendar
from .model import iso_moment as _iso

OPEN_STATES = (
    "pending_target",
    "target_countered",
    "escalated",
    "manager_pending",
)

# The states that already produced (or will produce) a Task in the target Draft.
ACCEPTED_STATES = ("target_accepted", "approved", "written", "overridden")

CONTENT_FIELDS = ("title", "cause", "proposed_solution", "acceptance_criteria", "hours_needed")

COUNTER_KEYS = model.REQUEST_COUNTER_KEYS
DECLINE_KEYS = model.REQUEST_DECLINE_KEYS

DEFAULT_CANCELLATION_REASONS = (
    "creator_withdrew",
    "creator_no_response",
    "target_declined",
    "sprint_closed",
    "kanban",
    "target_exempt",
    "target_removed",
)

# D4: the closed reason catalogue and the coarse band each code projects to the
# creator. One definition, owned by the model; only the code and note stay in
# the target's Draft, while the creator reads the band.
DECLINE_REASONS = model.DECLINE_REASONS
DECLINE_BANDS = model.DECLINE_BANDS
CONTEST_OUTCOMES = model.CONTEST_OUTCOMES


class RequestError(Exception):
    """A pure-model peer-request rule violation carrying a manifest code."""

    def __init__(self, code: str, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


# ── Shape ───────────────────────────────────────────────────────────────────


def empty_counter() -> dict[str, Any]:
    return {
        "at": None,
        "hours_needed": None,
        "scope_note": None,
        "accepted_at": None,
        "deadline_at": None,
    }


def empty_decline() -> dict[str, Any]:
    """The creator-side decline record: band and deadline only, never the code."""
    return {
        "at": None,
        "reason_band": None,
        "contest_deadline": None,
        "appealable": False,
    }


def empty_contest() -> dict[str, Any]:
    return {
        "by": None,
        "at": None,
        "reason": None,
        "outcome": "pending",
        "decided_by": None,
        "decided_at": None,
        "note": None,
    }


def decline_band(reason_code: str | None) -> str | None:
    """The coarse band for one catalogued code, or ``None`` when unknown."""
    return DECLINE_REASONS.get(str(reason_code or "").strip().lower())


def decline_fields(
    *,
    at: str,
    reason_band: str | None,
    contest_deadline: str | None,
    appealable: bool,
) -> dict[str, Any]:
    """The creator's copy of a decline: no exact code and no note, ever."""
    return {
        "at": at,
        "reason_band": reason_band,
        "contest_deadline": contest_deadline,
        "appealable": appealable,
    }


def peer_decline_entry(
    *,
    request_id: str,
    sprint: str,
    creator: str,
    title: str | None,
    at: str,
    reason_code: str,
    note: str | None,
) -> dict[str, Any]:
    """The target's own record: the exact code and note live only here."""
    return {
        "request_id": request_id,
        "sprint": sprint,
        "creator": creator,
        "title": title,
        "at": at,
        "reason_code": reason_code,
        "note": note,
    }


INFERRED_BAND = "unspecified"


def reason_band_of(request: Mapping[str, Any]) -> str:
    """The band a reader is allowed to see; a legacy decline reads unspecified."""
    decline = request.get("decline")
    if isinstance(decline, Mapping):
        band = decline.get("reason_band")
        if band in DECLINE_BANDS:
            return str(band)
    return INFERRED_BAND


def decline_view(request: Mapping[str, Any]) -> dict[str, Any] | None:
    """The creator- and admin-safe decline record: band and deadline only."""
    decline = request.get("decline")
    if not isinstance(decline, Mapping):
        return None
    return {
        "at": decline.get("at"),
        "reason_band": reason_band_of(request),
        "contest_deadline": decline.get("contest_deadline"),
        "appealable": bool(decline.get("appealable")),
    }


def contest_view(request: Mapping[str, Any]) -> dict[str, Any] | None:
    contest = request.get("contest")
    if not isinstance(contest, Mapping):
        return None
    return dict(contest)


def contest_deadline_moment(
    request: Mapping[str, Any], now: datetime
) -> datetime | None:
    decline = request.get("decline")
    if not isinstance(decline, Mapping):
        return None
    return _parse_moment(decline.get("contest_deadline"), now)


def is_contestable(request: Mapping[str, Any], now: datetime) -> bool:
    """A fresh decline, no deciding contest yet, and a deadline still open."""
    if request.get("state") != "target_declined":
        return False
    decline = request.get("decline")
    if not isinstance(decline, Mapping) or decline.get("appealable") is not True:
        return False
    contest = request.get("contest")
    if isinstance(contest, Mapping) and contest.get("outcome") not in (None, "pending"):
        return False
    deadline = contest_deadline_moment(request, now)
    return deadline is not None and now <= deadline


def contest_deadline(
    now: datetime,
    *,
    window: str,
    workdays: Sequence[str],
    holidays: Iterable[date] = (),
    sprint_end: date | None = None,
) -> datetime:
    """Close of the next working day's window, capped at sprint close.

    The team calendar decides, not the target's personal days off: the creator
    is the party who has to act inside the window.
    """
    _start, end = _bounds(window)
    day = _next_working(
        now.date() + timedelta(days=1),
        workdays=workdays,
        holidays=holidays,
        full_offs=(),
    )
    candidate = datetime.combine(day, end, tzinfo=now.tzinfo)
    if sprint_end is not None:
        cap = datetime.combine(
            sprint_end, calendar.DEFAULT_DEADLINE_TIME, tzinfo=now.tzinfo
        )
        if candidate > cap:
            return cap
    return candidate


def mark_contest(request: dict[str, Any], *, by: str, reason: str, at: str) -> None:
    """Reopen the existing escalation as a ``declined``-sourced case."""
    request["state"] = "escalated"
    request["escalation_source"] = "declined"
    request["escalated_at"] = at
    request["contest"] = {
        "by": by,
        "at": at,
        "reason": reason,
        "outcome": "pending",
        "decided_by": None,
        "decided_at": None,
        "note": None,
    }
    request["updated_at"] = at


def mark_contest_decided(
    request: dict[str, Any],
    *,
    outcome: str,
    by: str,
    at: str,
    note: str | None = None,
) -> None:
    """One contest has exactly one outcome; the decline keeps its band."""
    if outcome not in CONTEST_OUTCOMES:
        raise RequestError(
            "INVALID_VALUE",
            language.failure(
                f"نتیجه اعتراض `{outcome}` شناخته‌شده نیست",
                "یکی از نتایج مجاز را بفرستید و دوباره تلاش کنید",
            ),
            details={"outcome": outcome, "accepted": list(CONTEST_OUTCOMES)},
        )
    contest = request.get("contest")
    block = dict(contest) if isinstance(contest, Mapping) else empty_contest()
    block["outcome"] = outcome
    block["decided_by"] = by
    block["decided_at"] = at
    block["note"] = note
    request["contest"] = block
    request["updated_at"] = at


def close_decline_window(request: dict[str, Any], *, at: str) -> None:
    """The one-day window passed with no contest: final and unappealable."""
    decline = request.get("decline")
    if not isinstance(decline, Mapping):
        return
    block = dict(decline)
    block["appealable"] = False
    request["decline"] = block
    request["updated_at"] = at


def declined_entry(
    metadata: Mapping[str, Any] | None, request_id: str
) -> Mapping[str, Any] | None:
    """The target's own decline record for one request, if it has one."""
    if not isinstance(metadata, Mapping):
        return None
    for entry in metadata.get("peer_declines") or []:
        if isinstance(entry, Mapping) and str(entry.get("request_id")) == str(request_id):
            return entry
    return None


def new_request(
    *,
    request_id: str,
    target: str,
    sprint: str,
    sprint_number: int | None,
    at: str,
    title: str | None = None,
    hours_needed: int | float | None = None,
    cause: str | None = None,
    proposed_solution: str | None = None,
    acceptance_criteria: Sequence[str] | None = None,
) -> dict[str, Any]:
    """The canonical request shape: a proposal, not a Task."""
    return {
        "id": request_id,
        "target": target,
        "state": "pending_target",
        "task_id": None,
        "title": title,
        "hours_needed": hours_needed,
        "cause": cause,
        "proposed_solution": proposed_solution,
        "acceptance_criteria": list(acceptance_criteria or []),
        "phase_at_acceptance": None,
        "sprint": sprint,
        "sprint_number": sprint_number,
        "sent_at": None,
        "deadline_at": None,
        "reminder_sent_at": None,
        "escalated_at": None,
        "extended": False,
        "target_responded_at": None,
        "counter": None,
        "override": None,
        "question": None,
        "decline": None,
        "contest": None,
        "escalation_source": None,
        "manager_consent": "not_requested",
        "manager_consent_by": None,
        "manager_consent_at": None,
        "cancellation_reason": None,
        "note": None,
        "dedup_status": "clear",
        "dedup_reason": None,
        "dedup_candidates": [],
        "dedup_resolution": None,
        "dedup_resolution_key": None,
        "dedup_log_ref": None,
        "created_at": at,
        "updated_at": at,
    }


def find_request(metadata: Mapping[str, Any], request_id: str) -> Mapping[str, Any] | None:
    for request in ordered_requests(metadata):
        if str(request.get("id")) == str(request_id):
            return request
    return None


def request_order(request: Mapping[str, Any]) -> tuple[int, str]:
    identifier = str(request.get("id") or "")
    if "-R" in identifier:
        tail = identifier.rsplit("-R", 1)[1]
        if tail.isdigit():
            return int(tail), identifier
    return 2**31, identifier


def ordered_requests(metadata: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    requests = [
        request for request in metadata.get("requests") or [] if isinstance(request, Mapping)
    ]
    requests.sort(key=request_order)
    return requests


def creator_of(request_id: str) -> str:
    """``<creator>-R<n>`` → the creator's username."""
    value = str(request_id or "")
    if "-R" not in value:
        return ""
    return value.rsplit("-R", 1)[0]


def is_open(request: Mapping[str, Any]) -> bool:
    return request.get("state") in OPEN_STATES


def declarations_off(metadata: Mapping[str, Any] | None) -> set[date]:
    """Full days off from one Draft's declarations; partial days still count."""
    days: set[date] = set()
    if not isinstance(metadata, Mapping):
        return days
    for entry in metadata.get("declared_days_off") or []:
        if not isinstance(entry, Mapping):
            continue
        hours = entry.get("hours")
        full = entry.get("kind") == "full"
        if not full:
            if not isinstance(hours, (int, float)) or isinstance(hours, bool):
                continue
            full = float(hours) >= capacity_engine.HOURS_PER_DAY
        if not full:
            continue
        try:
            days.add(date.fromisoformat(str(entry.get("date"))))
        except (TypeError, ValueError):
            continue
    return days


# ── Content ─────────────────────────────────────────────────────────────────


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def missing_content(fields: Mapping[str, Any]) -> list[str]:
    missing: list[str] = []
    title = fields.get("title")
    if not _text(title) or len(str(title).strip()) > model.MAX_TITLE_LENGTH:
        missing.append("title")
    if not _text(fields.get("cause")):
        missing.append("cause")
    if not _text(fields.get("proposed_solution")):
        missing.append("proposed_solution")
    criteria = fields.get("acceptance_criteria")
    if not isinstance(criteria, list) or not any(_text(item) for item in criteria):
        missing.append("acceptance_criteria")
    if not intake.hours_accepted(fields.get("hours_needed")):
        missing.append("hours_needed")
    return missing


def validate_content(fields: Mapping[str, Any]) -> None:
    missing = missing_content(fields)
    if missing:
        raise RequestError(
            "TASK_INCOMPLETE",
            language.failure(
                "درخواست همتا باید همان محتوای یک تسک را داشته باشد",
                "این فیلدها را کامل کنید: "
                + "، ".join(f"`{field}`" for field in missing),
            ),
            details={"missing_fields": missing},
        )


# ── Capacity preview ────────────────────────────────────────────────────────


def _num(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(value, 1)


def projected_capacity(
    metadata: Mapping[str, Any] | None, request_hours: int | float | None
) -> dict[str, Any]:
    """The target's capacity *if* they accepted: planned + this request.

    The preview never implies overload consent; it only shows the gap.
    """
    hours = float(request_hours) if isinstance(request_hours, (int, float)) else 0.0
    planned_now = 0.0
    status = "pending"
    capacity: float | None = None
    if isinstance(metadata, Mapping):
        stored = metadata.get("planned_hours")
        if isinstance(stored, (int, float)) and not isinstance(stored, bool):
            planned_now = float(stored)
        else:
            for task in metadata.get("tasks") or []:
                if not isinstance(task, Mapping) or task.get("state") == "cancelled":
                    continue
                value = task.get("hours_needed")
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    planned_now += float(value)
        status = str(metadata.get("capacity_status") or "pending")
        raw_capacity = metadata.get("capacity_hours")
        if isinstance(raw_capacity, (int, float)) and not isinstance(raw_capacity, bool):
            capacity = float(raw_capacity)
    planned = planned_now + hours
    utilization = round(planned / capacity * 100, 1) if capacity else None
    gap = max(0.0, planned - capacity) if capacity is not None else None
    return {
        "status": status if capacity is not None else "pending",
        "planned_hours": _num(planned),
        "capacity_hours": _num(capacity) if capacity is not None else None,
        "utilization_pct": utilization,
        "gap_hours": _num(gap) if gap is not None else None,
        "overload": bool(capacity is not None and planned > capacity),
        "overload_consent": False,
    }


def render_capacity_preview(preview: Mapping[str, Any] | None) -> str:
    if not isinstance(preview, Mapping) or preview.get("capacity_hours") is None:
        return "ظرفیت پیش‌بینی‌شده‌ات: هنوز محاسبه نشده (ظرفیت در انتظار)"
    utilization = preview.get("utilization_pct")
    utilization_text = "—" if utilization is None else f"{_num(float(utilization))}%"
    return (
        "ظرفیت پیش‌بینی‌شده‌ات: برنامه‌ریزی‌شده "
        f"{_num(float(preview.get('planned_hours') or 0))}h / ظرفیت "
        f"{_num(float(preview.get('capacity_hours')))}h · بهره‌برداری "
        f"{utilization_text} · فاصله {_num(float(preview.get('gap_hours') or 0))}h"
    )


# ── Window, delivery, and deadline ──────────────────────────────────────────


def preferred_window(entry: Mapping[str, Any] | None) -> str:
    return calendar.preferred_window(entry)


def _bounds(window: str) -> tuple[time, time]:
    parsed = calendar.parse_window(window) or calendar.parse_window(calendar.DEFAULT_WINDOW)
    assert parsed is not None
    return parsed


def _working(
    day: date,
    *,
    workdays: Sequence[str],
    holidays: Iterable[date],
    full_offs: Iterable[date],
) -> bool:
    return calendar.is_working_day(day, workdays=workdays, holidays=holidays) and day not in set(
        full_offs
    )


def _next_working(
    start: date,
    *,
    workdays: Sequence[str],
    holidays: Iterable[date],
    full_offs: Iterable[date],
) -> date:
    current = start
    for _ in range(370):
        if _working(current, workdays=workdays, holidays=holidays, full_offs=full_offs):
            return current
        current += timedelta(days=1)
    raise RequestError(
        "INVALID_CALENDAR",
        language.failure(
            "no working day found within a year; check capacity.workdays",
            "مقدار `capacity.workdays` و تعطیلات تقویم را بررسی کنید؛ این خطا را به مدیر سیستم بگویید",
            reader="operator",
        ),
        details={"workdays": list(workdays)},
    )


def delivery_moment(
    now: datetime,
    *,
    window: str,
    workdays: Sequence[str],
    holidays: Iterable[date] = (),
    full_offs: Iterable[date] = (),
) -> datetime:
    """Now inside the window, or the start of the next usable window."""
    start, end = _bounds(window)
    local = now
    day = local.date()
    working = _working(
        day, workdays=workdays, holidays=holidays, full_offs=full_offs
    )
    if working:
        if local.time() < start:
            return datetime.combine(day, start, tzinfo=local.tzinfo)
        if local.time() <= end:
            return local
        start_from = day + timedelta(days=1)
    else:
        start_from = day
    target_day = _next_working(
        start_from, workdays=workdays, holidays=holidays, full_offs=full_offs
    )
    return datetime.combine(target_day, start, tzinfo=local.tzinfo)


def deadline_after(
    delivery: datetime,
    *,
    window: str,
    workdays: Sequence[str],
    holidays: Iterable[date] = (),
    full_offs: Iterable[date] = (),
) -> datetime:
    """Close of the next working day's window after delivery."""
    _start, end = _bounds(window)
    day = _next_working(
        delivery.date() + timedelta(days=1),
        workdays=workdays,
        holidays=holidays,
        full_offs=full_offs,
    )
    return datetime.combine(day, end, tzinfo=delivery.tzinfo)


def response_deadline(
    now: datetime,
    *,
    window: str,
    workdays: Sequence[str],
    holidays: Iterable[date] = (),
    full_offs: Iterable[date] = (),
) -> datetime:
    """Close of the next working day's window: the counter reply deadline."""
    _start, end = _bounds(window)
    day = _next_working(
        now.date() + timedelta(days=1),
        workdays=workdays,
        holidays=holidays,
        full_offs=full_offs,
    )
    return datetime.combine(day, end, tzinfo=now.tzinfo)


def phase_for(now: datetime, *, start_date: date) -> str:
    return "sprint-start" if now.date() <= start_date else "mid-sprint"


# ── Outcomes ────────────────────────────────────────────────────────────────


def counter_fields(
    request: Mapping[str, Any], *, hours: int | float | None, scope_note: str | None
) -> dict[str, Any]:
    """The accepted content after a counter: hours change and/or a scope note."""
    hours_value = hours if hours is not None else request.get("hours_needed")
    if not intake.hours_accepted(hours_value):
        raise RequestError(
            "INVALID_HOURS",
            language.failure(
                "ساعت پیشنهاد متقابل عدد معتبری نیست",
                "یک عدد مثبت با گام 0.5 بفرستید",
            ),
            details={"field": "hours_needed", "value": hours},
        )
    note = str(scope_note or "").strip() or None
    if hours is None and note is None:
        raise RequestError(
            "INVALID_VALUE",
            language.failure(
                "پیشنهاد متقابل بدون تغییر ساعت یا یادداشت دامنه ثبت نمی‌شود",
                "`--hours` و/یا `--scope-note` را بفرستید",
            ),
            details={"accepted": "--hours <n> and/or --scope-note <text>"},
        )
    solution = request.get("proposed_solution")
    if note:
        solution = (
            f"{solution}\n\nدامنه پیشنهاد متقابل: {note}"
            if solution
            else f"دامنه پیشنهاد متقابل: {note}"
        )
    return {
        "hours_needed": hours_value,
        "scope_note": note,
        "proposed_solution": solution,
        "acceptance_criteria": list(request.get("acceptance_criteria") or []),
    }


def accepted_task_fields(
    request: Mapping[str, Any], *, target: str, at: str, phase: str
) -> dict[str, Any]:
    """The material fields an accepted request transfers into the target task."""
    counter = request.get("counter") if isinstance(request.get("counter"), Mapping) else None
    accepted = counter if counter and counter.get("accepted_at") else None
    hours = accepted.get("hours_needed") if accepted else request.get("hours_needed")
    solution = request.get("proposed_solution")
    if accepted and accepted.get("scope_note"):
        note = str(accepted.get("scope_note"))
        solution = (
            f"{solution}\n\nدامنه پیشنهاد متقابل: {note}"
            if solution
            else f"دامنه پیشنهاد متقابل: {note}"
        )
    return {
        "title": request.get("title"),
        "assignee": target,
        "cause": request.get("cause"),
        "proposed_solution": solution,
        "acceptance_criteria": list(request.get("acceptance_criteria") or []),
        "hours_needed": hours,
        "origin": "peer-assigned",
        "phase": phase,
        "state": "ready",
        "peer_request_id": request.get("id"),
        "peer_accepted_by": target,
        "peer_accepted_at": at,
        "at": at,
    }


def dedup_fields(request: Mapping[str, Any]) -> dict[str, Any]:
    """The target task inherits the request's settled dedup state."""
    status = request.get("dedup_status")
    candidates = request.get("dedup_candidates") or []
    resolution = request.get("dedup_resolution")
    if status != "clear" or (candidates and resolution is None):
        raise RequestError(
            "DEDUP_REQUIRED",
            language.failure(
                "تکراری‌زدایی این درخواست همتا هنوز روشن نشده است",
                "نخست تداخل را با مدیر حل کنید، بعد درخواست را بپذیرید",
            ),
            details={"dedup_status": status, "candidates": candidates},
        )
    return {
        "dedup_status": "clear",
        "dedup_reason": request.get("dedup_reason"),
        "dedup_candidates": list(candidates),
        "dedup_resolution": resolution,
        "dedup_resolution_key": None,
        "dedup_override": False,
        "dedup_resolved_by": None,
        "dedup_resolved_at": None,
        "dedup_log_ref": request.get("dedup_log_ref"),
    }


def override_task_fields(
    request: Mapping[str, Any],
    *,
    target: str,
    creator: str,
    at: str,
    phase: str,
    admin: str,
    reason: str,
    after_decline: bool = False,
) -> dict[str, Any]:
    """A manager override: a task with manager consent, never target consent."""
    counter = request.get("counter") if isinstance(request.get("counter"), Mapping) else None
    accepted = counter if counter and counter.get("accepted_at") else None
    hours = accepted.get("hours_needed") if accepted else request.get("hours_needed")
    solution = request.get("proposed_solution")
    if accepted and accepted.get("scope_note"):
        note = str(accepted.get("scope_note"))
        solution = (
            f"{solution}\n\nدامنه پیشنهاد متقابل: {note}"
            if solution
            else f"دامنه پیشنهاد متقابل: {note}"
        )
    return {
        "title": request.get("title"),
        "creator": creator,
        "assignee": target,
        "cause": request.get("cause"),
        "proposed_solution": solution,
        "acceptance_criteria": list(request.get("acceptance_criteria") or []),
        "hours_needed": hours,
        "origin": "peer-assigned",
        "phase": phase,
        "state": "approved",
        "peer_request_id": request.get("id"),
        "peer_accepted_by": None,
        "peer_accepted_at": None,
        "peer_override": True,
        "override_by": admin,
        "override_at": at,
        "override_reason": reason,
        "override_after_decline": bool(after_decline),
        "manager_consent": "approved",
        "manager_consent_by": admin,
        "manager_consent_at": at,
        "consent_source": (
            "peer_override_after_decline" if after_decline else "peer_override"
        ),
        "self_consented": False,
        "assignee_confirmation": {"state": "not_required", "at": None, "note": None},
        "at": at,
    }


def mark_overridden(
    request: dict[str, Any],
    *,
    task_id: str,
    admin: str,
    reason: str,
    at: str,
) -> None:
    """Record the winning manager decision on the request."""
    request["state"] = "overridden"
    request["task_id"] = task_id
    request["override"] = {"by": admin, "at": at, "reason": reason}
    request["manager_consent"] = "approved"
    request["manager_consent_by"] = admin
    request["manager_consent_at"] = at
    if isinstance(request.get("contest"), Mapping):
        mark_contest_decided(request, outcome="overridden", by=admin, at=at, note=reason)
    request["updated_at"] = at


def mark_extended(request: dict[str, Any], *, deadline: datetime, at: str) -> None:
    """Extend once: the request returns to the target with one more working day."""
    request["state"] = "pending_target"
    request["deadline_at"] = _iso(deadline)
    request["extended"] = True
    request["updated_at"] = at


def mark_manager_cancelled(request: dict[str, Any], *, reason: str, at: str) -> None:
    request["state"] = "cancelled"
    request["cancellation_reason"] = "manager_cancelled"
    request["note"] = reason
    request["updated_at"] = at


def mark_self_decided(
    request: dict[str, Any], *, roles: Sequence[str], at: str
) -> None:
    """D3: the deciding admin is the creator or the target; the conflict is marked."""
    request["self_decided"] = True
    request["conflict_roles"] = list(dict.fromkeys(roles))
    request["self_decided_at"] = at
    request["updated_at"] = at


def mark_question(
    request: dict[str, Any], *, target: str, question: str, at: str
) -> None:
    """A question-only reply: relayed, recorded, and it moves no deadline."""
    request["question"] = {"at": at, "by": target, "text": question}
    request["updated_at"] = at



def cancel(request: dict[str, Any], *, reason: str, at: str) -> None:
    request["state"] = "cancelled"
    request["cancellation_reason"] = reason
    request["updated_at"] = at


def is_counter_overdue(request: Mapping[str, Any], now: datetime) -> bool:
    if request.get("state") != "target_countered":
        return False
    counter = request.get("counter")
    if not isinstance(counter, Mapping):
        return False
    deadline = _parse_moment(counter.get("deadline_at"), now)
    return deadline is not None and now >= deadline


def _request_moment(value: Any, now: datetime) -> datetime | None:
    return _parse_moment(value, now)


def target_deadline(request: Mapping[str, Any], now: datetime) -> datetime | None:
    """The moment the target's response window closes."""
    return _request_moment(request.get("deadline_at"), now)


def target_reminder_moment(
    request: Mapping[str, Any], now: datetime
) -> datetime | None:
    """09:00 on the deadline day: the one reminder before it closes."""
    deadline = target_deadline(request, now)
    if deadline is None:
        return None
    return deadline.replace(hour=9, minute=0, second=0, microsecond=0)


def is_target_overdue(request: Mapping[str, Any], now: datetime) -> bool:
    """A pending request whose response window closed without an answer."""
    if request.get("state") != "pending_target":
        return False
    deadline = target_deadline(request, now)
    return deadline is not None and now >= deadline


def creator_deadline(request: Mapping[str, Any], now: datetime) -> datetime | None:
    counter = request.get("counter")
    if not isinstance(counter, Mapping):
        return None
    return _request_moment(counter.get("deadline_at"), now)


def creator_reminder_moment(
    request: Mapping[str, Any], now: datetime
) -> datetime | None:
    """09:00 on the creator's counter deadline day."""
    deadline = creator_deadline(request, now)
    if deadline is None:
        return None
    return deadline.replace(hour=9, minute=0, second=0, microsecond=0)


def mark_escalated(request: dict[str, Any], *, at: str) -> None:
    """A missed target deadline escalates; the request stays open for an admin."""
    request["state"] = "escalated"
    request["escalated_at"] = at
    request["updated_at"] = at


def extend_deadline(
    request: Mapping[str, Any],
    now: datetime,
    *,
    workdays: Sequence[str],
    holidays: Iterable[date] = (),
    full_offs: Iterable[date] = (),
) -> datetime:
    """Move the deadline to the close of the next working day after it."""
    current = target_deadline(request, now)
    if current is None:
        raise RequestError(
            "REQUEST_NOT_OPEN",
            language.failure(
                "این درخواست همتا مهلتی برای تمدید ندارد",
                "وضعیت آن را با `request status` ببینید و در صورت نیاز با مدیر هماهنگ کنید",
            ),
            details={"request_id": request.get("id")},
        )
    day = _next_working(
        current.date() + timedelta(days=1),
        workdays=workdays,
        holidays=holidays,
        full_offs=full_offs,
    )
    return datetime.combine(day, current.time(), tzinfo=current.tzinfo)


def capacity_snapshot(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """The target's current capacity, safe to show an admin and the target."""
    snapshot: dict[str, Any] = {
        "status": "pending",
        "capacity_hours": None,
        "planned_hours": 0,
        "utilization_pct": None,
        "headroom_hours": None,
        "gap_hours": None,
        "overload": False,
        "overload_consent": False,
    }
    if isinstance(metadata, Mapping):
        view = capacity_engine.draft_view(metadata)
        if view is not None:
            snapshot.update(
                {
                    "status": view.get("status"),
                    "capacity_hours": view.get("capacity_hours"),
                    "planned_hours": view.get("planned_hours"),
                    "utilization_pct": view.get("utilization_pct"),
                    "headroom_hours": view.get("headroom_hours"),
                    "gap_hours": view.get("gap_hours"),
                    "overload": view.get("overload", False),
                }
            )
        consent = metadata.get("overload_consent")
        if isinstance(consent, Mapping):
            snapshot["overload_consent"] = bool(consent.get("consented"))
    return snapshot



def _parse_moment(value: Any, now: datetime) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None and now.tzinfo is not None:
        moment = moment.replace(tzinfo=now.tzinfo)
    return moment


def cancellation_reason(
    request: Mapping[str, Any],
    *,
    now: datetime,
    method: str,
    status: str,
    end_date: date | None,
    target_exempt: bool,
    target_mapped: bool,
) -> str | None:
    """Why an open request must be cancelled by the world changing, if at all."""
    if request.get("state") not in OPEN_STATES:
        return None
    # A contested decline expires as ``expired`` at close; it is never
    # cancelled by the sprint ending.
    if request.get("escalation_source") == "declined":
        return None
    if method and method != "scrum":
        return "kanban"
    if status == "completed" or (end_date is not None and now.date() >= end_date):
        return "sprint_closed"
    if not target_mapped:
        return "target_removed"
    if target_exempt:
        return "target_exempt"
    if is_counter_overdue(request, now):
        return "creator_no_response"
    return None


# ── Views ───────────────────────────────────────────────────────────────────


def request_summary(
    request: Mapping[str, Any],
    *,
    capacity_preview: Mapping[str, Any] | None = None,
    reveal_decline: bool = False,
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "id": request.get("id"),
        "target": request.get("target"),
        "state": request.get("state"),
        "task_id": request.get("task_id"),
        "is_task": False,
        "title": request.get("title"),
        "hours_needed": request.get("hours_needed"),
        "cause": request.get("cause"),
        "proposed_solution": request.get("proposed_solution"),
        "acceptance_criteria": list(request.get("acceptance_criteria") or []),
        "sprint": request.get("sprint"),
        "sprint_number": request.get("sprint_number"),
        "created_at": request.get("created_at"),
        "sent_at": request.get("sent_at"),
        "deadline_at": request.get("deadline_at"),
        "target_responded_at": request.get("target_responded_at"),
        "counter": request.get("counter"),
        "override": request.get("override"),
        "question": request.get("question"),
        "manager_consent": request.get("manager_consent"),
        "cancellation_reason": request.get("cancellation_reason"),
        "note": request.get("note"),
        "escalation_source": request.get("escalation_source"),
        "dedup_status": request.get("dedup_status"),
        "dedup_resolution": request.get("dedup_resolution"),
    }
    summary["decline"] = decline_view(request) if reveal_decline else None
    summary["contest"] = contest_view(request) if reveal_decline else None
    if capacity_preview is not None:
        summary["capacity_preview"] = dict(capacity_preview)
    return summary


def render_dm(
    request: Mapping[str, Any],
    *,
    creator_display: str,
    capacity_preview: Mapping[str, Any] | None,
) -> str:
    """The one target DM: content, hours, projected capacity, deadline, commands."""
    request_id = str(request.get("id") or "")
    criteria = [
        str(item) for item in request.get("acceptance_criteria") or [] if str(item).strip()
    ]
    lines = [
        f"درخواست همتا {request_id} از {creator_display}",
        f"از تو خواسته شده مالک این کار باشی: {request.get('title')}",
        "",
        f"ساعت: {_hours(request.get('hours_needed'))}",
        "",
        "علت",
        str(request.get("cause") or "—"),
        "",
        "راه‌حل پیشنهادی",
        str(request.get("proposed_solution") or "—"),
        "",
        "معیارهای پذیرش",
    ]
    lines.extend(f"- {criterion}" for criterion in criteria)
    lines.extend(
        [
            "",
            render_capacity_preview(capacity_preview),
            f"مهلت: {language.format_moment(request.get('deadline_at'))}",
            "این درخواست تسک نیست: تا وقتی نپذیرفته‌ای چیزی به ظرفیتت اضافه نمی‌کند، "
            "و پذیرش به معنای تأیید اضافه‌بار نیست.",
            "",
            f"پذیرش: request accept --request-id {request_id}",
            f'پیشنهاد متقابل: request counter --request-id {request_id} --hours <n> --scope-note "<note>"',
            f'رد: request decline --request-id {request_id} --reason-code <code> [--note "<note>"]',
            "کد دلیل رد الزامی است: capacity | conflict | skills | scope_unclear | other",
            f"ref: nabat-peer/{request_id}",
        ]
    )
    return "\n".join(lines)


def render_counter_dm(request: Mapping[str, Any], *, creator_display: str, target: str) -> str:
    counter = request.get("counter") if isinstance(request.get("counter"), Mapping) else {}
    lines = [
        f"پیشنهاد متقابل روی درخواست همتا {request.get('id')} از {target}",
        f"کار: {request.get('title')}",
        f"درخواست تو: {_hours(request.get('hours_needed'))}",
        f"پیشنهاد متقابل: {_hours(counter.get('hours_needed'))}",
    ]
    if counter.get("scope_note"):
        lines.append(f"یادداشت دامنه: {counter.get('scope_note')}")
    lines.extend(
        [
            f"پاسخ تا: {language.format_moment(counter.get('deadline_at'))}",
            "",
            f"پذیرش پیشنهاد متقابل: request accept-counter --request-id {request.get('id')}",
            f"انصراف: request withdraw --request-id {request.get('id')}",
            f"ref: nabat-peer-counter/{request.get('id')}",
        ]
    )
    return "\n".join(lines)


def render_override_dm(
    request: Mapping[str, Any],
    *,
    admin: str,
    creator_display: str,
    capacity: Mapping[str, Any] | None,
    reason: str,
    gate_reason: str | None = None,
    self_decided: bool = False,
) -> str:
    """The manager override notice: content, capacity impact, and the reason."""
    criteria = [
        str(item) for item in request.get("acceptance_criteria") or [] if str(item).strip()
    ]
    lines = [
        f"تصمیم جایگزین مدیر روی درخواست همتا {request.get('id')} از {creator_display}",
        f"{admin} این کار را پس از گذشتن مهلت درخواست به تو سپرد.",
        f"از تو خواسته شده مالک این کار باشی: {request.get('title')}",
        "",
        f"ساعت: {_hours(request.get('hours_needed'))}",
    ]
    if self_decided:
        lines.append(
            "توجه: تصمیم‌گیرنده یکی از طرف‌های همین درخواست است؛ این تصمیم شخصی است."
        )
    lines.extend(
        [
            "",
            "علت",
            str(request.get("cause") or "—"),
            "",
            "راه‌حل پیشنهادی",
            str(request.get("proposed_solution") or "—"),
            "",
            "معیارهای پذیرش",
        ]
    )
    lines.extend(f"- {criterion}" for criterion in criteria)
    lines.extend(
        [
            "",
            render_capacity_preview(capacity),
        ]
    )
    if gate_reason == "overload_consent_required":
        lines.append(
            "این تخصیص تو را از ظرفیتت فراتر می‌برد. تسک تأیید شده اما تا وقتی "
            "اضافه‌بار را تأیید نکنی یا مدیری آن را کم یا لغو نکند نوشته نمی‌شود."
        )
    lines.extend(
        [
            "",
            f"دلیل: {reason}",
            "",
            "درخواست بسته شد؛ تسک در پیش‌نویس تو تأیید شده است. این تخصیص پذیرش "
            "تو را لازم نداشت و هرگز به معنای تأیید اضافه‌بار نیست.",
            f"ref: nabat-peer-override/{request.get('id')}",
        ]
    )
    return "\n".join(lines)


def render_decline_notice(
    request: Mapping[str, Any],
    *,
    creator_display: str,
    target: str,
    contest_deadline_at: str | None,
) -> str:
    """The creator learns the band and the deadline, never the target's reason."""
    preview = decline_view(request) or {}
    request_id = str(request.get("id") or "")
    lines = [
        f"پاسخ {target} به درخواست همتا {request_id}: رد شد.",
        f"کار: {request.get('title')}",
        f"باند دلیل: {preview.get('reason_band') or INFERRED_BAND}",
        f"مهلت اعتراض: {language.format_moment(contest_deadline_at)}",
    ]
    if preview.get("reason_band") == "wrong_ask":
        lines.append(
            "این باند یعنی کار برای مسئول نامناسب است؛ جایگزینی مدیر روی آن مجاز نیست."
        )
    lines.extend(
        [
            "",
            "اگر رد را ناعادلانه می‌دانید، تا مهلت بالا اعتراض کنید:",
            f'request contest --request-id {request_id} --reason "<why>"',
            f"بازخوانی: request status --request-id {request_id}",
            f"ref: nabat-peer-decline/{request_id}",
        ]
    )
    return "\n".join(lines)


def render_uphold_notice(
    request: Mapping[str, Any], *, admin: str, creator_display: str
) -> str:
    """The manager agreed with the decline; the creator is told plainly."""
    request_id = str(request.get("id") or "")
    return "\n".join(
        [
            f"اعتراض شما روی درخواست همتا {request_id} بررسی شد.",
            f"کار: {request.get('title')}",
            f"تصمیم {admin}: رد مسئول به قوت خود می‌ماند.",
            "هیچ تسکی ساخته نشد. اگر کار را تغییر داده‌اید، درخواست تازه‌ای بسازید.",
            f"ref: nabat-peer-uphold/{request_id}",
        ]
    )


def render_after_decline_override_notice(
    request: Mapping[str, Any], *, admin: str, task_id: str
) -> str:
    """The creator is told the contest ended in a manager-assigned task."""
    request_id = str(request.get("id") or "")
    return "\n".join(
        [
            f"اعتراض شما روی درخواست همتا {request_id} پذیرفته شد.",
            f"کار: {request.get('title')}",
            f"تصمیم {admin}: کار به‌صورت تسک واگذارشده ساخته شد ({task_id}).",
            "مسئول می‌تواند تأیید کند، تغییر بخواهد یا رد کند؛ تأیید اضافه‌بار همچنان "
            "تصمیم خود اوست.",
            f"ref: nabat-peer-decline-override/{request_id}",
        ]
    )


def render_contest_expired_notice(
    request: Mapping[str, Any], *, sprint: str
) -> str:
    """An open contest expires with the sprint; the decline still stands."""
    request_id = str(request.get("id") or "")
    return "\n".join(
        [
            f"اعتراض شما روی درخواست همتا {request_id} با بسته شدن {sprint} منقضی شد.",
            "رد مسئول به قوت خود می‌ماند و هیچ تسکی ساخته نشد.",
            "برای اسپرینت بعد، اگر کار را تغییر داده‌اید، درخواست تازه‌ای بسازید.",
            f"ref: nabat-peer-contest-expired/{request_id}",
        ]
    )


def render_contest_dm(
    request: Mapping[str, Any],
    *,
    creator: str,
    target: str,
    capacity: Mapping[str, Any] | None,
    decline_code: str | None,
    decline_note: str | None,
    contest: Mapping[str, Any] | None,
) -> str:
    """The private admin case for a contested decline, with the exact facts."""
    request_id = str(request.get("id") or "")
    block = dict(contest or {})
    band = reason_band_of(request)
    deadline = (decline_view(request) or {}).get("contest_deadline")
    lines = [
        f"یک درخواست همتا رد شده و اعتراض دارد: {request_id}",
        f"{creator} → {target} · {_hours(request.get('hours_needed'))}",
        f"کار: {request.get('title')}",
        "",
        render_capacity_preview(capacity),
        "",
        f"کد دلیل رد: {decline_code or '—'} · باند: {band}",
        f"یادداشت مسئول: {decline_note or '—'}",
        f"مهلت اعتراض: {language.format_moment(deadline)}",
        f"اعتراض‌کننده: {block.get('by') or '—'}",
        f"دلیل اعتراض: {block.get('reason') or '—'}",
        "",
        "این پیام خصوصی ادمین‌هاست؛ مسئول از اعتراض باخبر نمی‌شود.",
    ]
    if band == "wrong_ask":
        lines.append(
            f"جایگزینی روی این باند مجاز نیست؛ گزینه: request uphold --request-id {request_id} --reason \"<why>\""
        )
    else:
        lines.append(
            f"تصمیم: request override --request-id {request_id} --reason \"<why>\" "
            f"یا request uphold --request-id {request_id} --reason \"<why>\""
        )
    lines.append("تمدید پس از رد ممکن نیست.")
    lines.append(f"ref: nabat-peer-contest/{request_id}")
    return "\n".join(lines)


def render_question_dm(
    request: Mapping[str, Any], *, target: str, question: str
) -> str:
    """A target's question, relayed to the creator; it moves no deadline."""
    return "\n".join(
        [
            f"پرسش روی درخواست همتا {request.get('id')} از {target}",
            f"کار: {request.get('title')}",
            "",
            question.strip(),
            "",
            f"مهلت تغییری نکرده: {language.format_moment(request.get('deadline_at'))}.",
            f"با request status --request-id {request.get('id')} پاسخ بده.",
        ]
    )



def _hours(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "—"
    number = float(value)
    return f"{int(number)}h" if number.is_integer() else f"{number}h"


__all__ = (
    "OPEN_STATES",
    "ACCEPTED_STATES",
    "CONTENT_FIELDS",
    "DEFAULT_CANCELLATION_REASONS",
    "DECLINE_REASONS",
    "DECLINE_BANDS",
    "CONTEST_OUTCOMES",
    "RequestError",
    "empty_counter",
    "empty_decline",
    "empty_contest",
    "decline_band",
    "decline_view",
    "contest_view",
    "reason_band_of",
    "peer_decline_entry",
    "declined_entry",
    "contest_deadline",
    "contest_deadline_moment",
    "is_contestable",
    "mark_contest",
    "mark_contest_decided",
    "close_decline_window",
    "new_request",
    "find_request",
    "request_order",
    "ordered_requests",
    "creator_of",
    "is_open",
    "declarations_off",
    "missing_content",
    "validate_content",
    "projected_capacity",
    "render_capacity_preview",
    "preferred_window",
    "delivery_moment",
    "deadline_after",
    "response_deadline",
    "phase_for",
    "counter_fields",
    "accepted_task_fields",
    "dedup_fields",
    "decline_fields",
    "override_task_fields",
    "mark_overridden",
    "mark_extended",
    "mark_manager_cancelled",
    "mark_question",
    "cancel",
    "is_counter_overdue",
    "target_deadline",
    "target_reminder_moment",
    "is_target_overdue",
    "creator_deadline",
    "creator_reminder_moment",
    "mark_escalated",
    "extend_deadline",
    "capacity_snapshot",
    "cancellation_reason",
    "request_summary",
    "render_dm",
    "render_counter_dm",
    "render_override_dm",
    "render_question_dm",
    "render_decline_notice",
    "render_uphold_notice",
    "render_after_decline_override_notice",
    "render_contest_expired_notice",
    "render_contest_dm",
)
