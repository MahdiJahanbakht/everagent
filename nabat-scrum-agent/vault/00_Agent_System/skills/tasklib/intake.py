"""The intake state machine: questions, proposals, attempts, and expiry.

A Draft holds at most one ``pending`` question. This module owns the question
order, the accepted form of every answer, the missing-field computation, the
parked-task bookkeeping, and the one re-ask after a question expires. It is
pure: it reads and mutates a Draft mapping but never touches a file, a lock, or
the clock of its own accord (callers pass ``now``).

The command layer owns identity, locking, persistence, audit, and checkpoints.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Mapping

from . import model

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
    "title": "What is the task title? Send one line of 1–255 characters.",
    "assignee": "Who owns this task? Send a mapped Mattermost username, or `me`.",
    "cause": "Why does this work matter? Send one or two sentences.",
    "proposed_solution": "How should this be solved? Send one or two sentences.",
    "acceptance_criteria": (
        "What must be true when this is done? Send one or more criteria, "
        "one per line or separated by `;`."
    ),
    "hours_needed": (
        "How many hours will this take? Send a positive number in steps of 0.5, "
        "for example 4 or 4.5."
    ),
}

ACCEPTED = {
    "title": "one line of 1–255 characters",
    "assignee": "a mapped Mattermost username",
    "cause": "one or more non-empty sentences",
    "proposed_solution": "one or more non-empty sentences",
    "acceptance_criteria": "one or more non-empty criteria",
    "hours_needed": "a positive number in steps of 0.5",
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
        self.accepted = accepted or ACCEPTED.get(field, "a corrected value")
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


def parse_field(field: str, raw: Any) -> Any:
    """Parse and validate one answer, raising :class:`FieldValueError`."""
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
        if isinstance(raw, bool) or isinstance(raw, (int, float)):
            number = float(raw)
            text = str(raw)
        else:
            text = str(raw or "").strip().lower()
            if text.endswith("hours"):
                text = text[: -len("hours")].strip()
            elif text.endswith("h"):
                text = text[:-1].strip()
            try:
                number = float(text)
            except (TypeError, ValueError):
                raise FieldValueError(
                    "INVALID_HOURS",
                    field,
                    f"hours_needed must be a number; {raw!r} is not",
                    value=raw,
                ) from None
        if number <= 0:
            raise FieldValueError(
                "INVALID_HOURS", field, "hours_needed must be positive", value=raw
            )
        if abs(round(number * 2) - number * 2) > 1e-9:
            raise FieldValueError(
                "INVALID_HOURS",
                field,
                "hours_needed must be a multiple of 0.5",
                value=raw,
            )
        return int(number) if number.is_integer() else number
    raise FieldValueError(
        "INVALID_VALUE", field, f"{field!r} is not an intake field", value=raw
    )


def proposal_value(field: str, value: Any) -> Any:
    """The unconfirmed form stored in ``pending.proposal``."""
    if field == "acceptance_criteria":
        return _split_criteria(value)
    try:
        return parse_field(field, value)
    except FieldValueError:
        return value


def proposal_text(field: str, value: Any) -> str:
    """Render a stored proposal back into the text a sender would confirm."""
    if isinstance(value, list):
        return "\n".join(str(item) for item in value)
    return "" if value is None else str(value)


def failure_message(error: FieldValueError, *, task_id: str | None) -> str:
    next_action = (
        f"send the answer again, or `task edit --task-id {task_id} --field {error.field} "
        "--value <value>`"
        if task_id
        else "send the answer again"
    )
    return f"{error.what_failed}; accepted: {error.accepted}; next: {next_action}"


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
        return f"send `task edit --task-id {task_id} --field {field} --value <value>` when ready"
    if action == "intake_question":
        return "answer this question with `pending answer --value <value> --confirm`"
    if action:
        return f"answer the {action} question"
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
    "FIELD_ORDER",
    "EDITABLE_FIELDS",
    "QUESTION",
    "ACCEPTED",
    "EXPIRY_HOURS",
    "MAX_ATTEMPTS",
    "FieldValueError",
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
