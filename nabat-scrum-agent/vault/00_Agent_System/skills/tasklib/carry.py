"""Carry-over review: schedule, candidates, proposals, and the record.

The review opens on the second-to-last working day of the closing sprint, asks
every developer one clarification DM listing their unfinished written tasks,
and records what they reply. It never decides and never writes Jira: the admin
decision, the Jira apply, and the successor import belong to the next ticket.

The live artifact is ``01_Sprints/<Sprint>/planning/carry-over-review.md``; its
YAML frontmatter is canonical and its Markdown body is generated. This module is
pure except for the record shape: the commands module owns I/O.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Iterable, Mapping, Sequence

from . import intake, language
from . import scheduler as calendar
from .model import digest_text

SCHEMA_VERSION = 1
TEMPLATE_VERSION = 1
TEMPLATE_RELATIVE = "99_Templates/carry-over-review-template.md"
REVIEW_RELATIVE = "01_Sprints/{sprint}/planning/carry-over-review.md"
LOCK_RELATIVE = "01_Sprints/{sprint}/planning/.locks/carry-over-review.lock"

OPEN_TIME = time(9, 0)
REPLY_DEADLINE_TIME = time(17, 0)
DECISION_OPEN_TIME = time(9, 0)
CLOSE_TICK_TIME = time(0, 5)

KINDS = ("valid", "reduced", "extend", "blocked", "scope_changed")
DECIDABLE_KINDS = ("valid", "reduced", "extend")
REPORT_ONLY_KINDS = ("blocked", "scope_changed")
SOURCES = ("developer", "admin")
DECISIONS = ("none", "approved", "modified", "rejected", "cancelled", "not_approved")
DECISION_COMMANDS = ("approve", "modify", "reject", "cancel")
DECISION_FOR_COMMAND = {
    "approve": "approved",
    "modify": "modified",
    "reject": "rejected",
    "cancel": "cancelled",
}
APPLY_STATUSES = ("none", "pending", "applied", "failed", "skipped")
GRACE_WORKING_DAYS = 2
UNMATCHED_REASONS = ("needs_vault_link", "needs_assignee", "closed", "moved_sprint")

REPLY_FORM = "remain <hours> <valid|reduced|extend> [; done <note>] [; blocked <reason>] [; scope <note>]"

_EPSILON = 1e-9
_HOURS_CLAUSE = re.compile(
    r"^remain\s+(?P<hours>.+?)\s+(?P<kind>valid|reduced|extend)$",
    re.IGNORECASE,
)
_KIND_HOURS_CLAUSE = re.compile(
    r"^(?P<kind>reduced|extend)\s+(?:to\s+)?(?P<hours>.+)$",
    re.IGNORECASE,
)
_VALID_CLAUSE = re.compile(r"^valid$", re.IGNORECASE)
_DONE_CLAUSE = re.compile(r"^done\s+(?P<note>.+)$", re.IGNORECASE)
_BLOCKED_CLAUSE = re.compile(r"^blocked(?:\s+(?:on|by))?\s+(?P<reason>.+)$", re.IGNORECASE)
_SCOPE_CLAUSE = re.compile(r"^scope(?:\s+changed)?\s*[:\-]?\s*(?P<note>.+)$", re.IGNORECASE)
_DIRECTIVE_START = re.compile(
    r"^(?:remain|valid|reduced|extend|done|blocked|scope)\b", re.IGNORECASE
)
_TASK_TOKEN = re.compile(r"^(?:[A-Za-z0-9._-]+-T\d+|[A-Za-z][A-Za-z0-9_]+-\d+)$")


# ── Enumerations and shapes ─────────────────────────────────────────────────


@dataclass(frozen=True)
class Schedule:
    """Where the review sits inside the closing sprint."""

    working_days: tuple[date, ...]
    open_at: datetime | None
    reply_deadline: datetime | None
    decision_open_at: datetime | None
    close_tick: datetime
    status: str  # ok | zero_workdays

    def to_data(self) -> dict[str, Any]:
        return {
            "working_days": [day.isoformat() for day in self.working_days],
            "open_at": isoformat(self.open_at),
            "reply_deadline": isoformat(self.reply_deadline),
            "decision_open_at": isoformat(self.decision_open_at),
            "close_tick": isoformat(self.close_tick),
            "status": self.status,
        }


@dataclass
class ParsedReply:
    task_id: str
    jira_key: str | None
    kind: str
    proposed_remaining: float | int
    last_known_remaining: float | int
    progress_note: str | None = None
    blocked_reason: str | None = None
    scope_note: str | None = None
    verbatim_reply: str = ""

    def to_data(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "jira_key": self.jira_key,
            "kind": self.kind,
            "proposed_remaining": self.proposed_remaining,
            "last_known_remaining": self.last_known_remaining,
            "progress_note": self.progress_note,
            "blocked_reason": self.blocked_reason,
            "scope_note": self.scope_note,
            "verbatim_reply": self.verbatim_reply,
        }


@dataclass
class ParseResult:
    entries: list[ParsedReply] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    unknown_tasks: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and not self.unknown_tasks

    def to_data(self) -> dict[str, Any]:
        return {
            "parsed": [entry.to_data() for entry in self.entries],
            "errors": list(self.errors),
            "unknown_tasks": list(self.unknown_tasks),
        }


# ── Small shared helpers ────────────────────────────────────────────────────


def isoformat(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(microsecond=0).isoformat()


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number.is_integer():
        return int(number)
    return round(number, 6)


def hours(value: Any) -> str:
    number = _number(value)
    return f"{number}h" if number is not None else "—"


def _is_half_step(value: float) -> bool:
    return abs(round(value * 2) - value * 2) <= _EPSILON


def _text(value: Any, fallback: str = "—") -> str:
    if value is None or value == "":
        return fallback
    return str(value)


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    lines = [
        "| " + " | ".join(_cell(header) for header in headers) + " |",
        "|" + "|".join("---" for _ in headers) + "|",
    ]
    if rows:
        lines.extend("| " + " | ".join(_cell(cell) for cell in row) + " |" for row in rows)
    else:
        lines.append("—")
    return lines


def review_path(vault: Any, sprint: str) -> Any:
    from pathlib import Path

    return Path(vault) / REVIEW_RELATIVE.format(sprint=sprint)


def lock_path(vault: Any, sprint: str) -> Any:
    from pathlib import Path

    return Path(vault) / LOCK_RELATIVE.format(sprint=sprint)


# ── Scheduling (D4 + D11) ───────────────────────────────────────────────────


def working_days_in_window(
    start: date,
    end: date,
    *,
    workdays: Sequence[str],
    holidays: Iterable[date] = (),
) -> list[date]:
    """The working days in ``[start, end]``; a team holiday is not one."""
    days: list[date] = []
    current = start
    while current <= end:
        if calendar.is_working_day(current, workdays=workdays, holidays=holidays):
            days.append(current)
        current += timedelta(days=1)
    return days


def sprint_schedule(
    *,
    start_date: date,
    end_date: date,
    workdays: Sequence[str],
    holidays: Iterable[date] = (),
    timezone: Any,
) -> Schedule:
    """Open on the second-to-last working day; reply by 17:00 on the last.

    One working day is both the open day and the reply day; zero working days
    records ``zero_workdays`` and opens nothing.
    """
    days = tuple(
        working_days_in_window(
            start_date, end_date, workdays=workdays, holidays=holidays
        )
    )
    # The sprint owns the whole end date; it closes at 00:05 the next morning.
    close_tick = datetime.combine(
        end_date + timedelta(days=1), CLOSE_TICK_TIME, tzinfo=timezone
    )
    if not days:
        return Schedule(
            working_days=(),
            open_at=None,
            reply_deadline=None,
            decision_open_at=None,
            close_tick=close_tick,
            status="zero_workdays",
        )
    last = days[-1]
    open_day = days[-2] if len(days) >= 2 else last
    return Schedule(
        working_days=days,
        open_at=datetime.combine(open_day, OPEN_TIME, tzinfo=timezone),
        reply_deadline=datetime.combine(last, REPLY_DEADLINE_TIME, tzinfo=timezone),
        decision_open_at=datetime.combine(last, DECISION_OPEN_TIME, tzinfo=timezone),
        close_tick=close_tick,
        status="ok",
    )


def schedule_from_context(context: Mapping[str, Any]) -> Schedule:
    return sprint_schedule(
        start_date=context["start_date"],
        end_date=context["end_date"],
        workdays=context["workdays"],
        holidays=context["holidays"],
        timezone=context["timezone"],
    )


# ── Jira search and issue parsing ───────────────────────────────────────────


def search_limit() -> int:
    return 50


def sprint_clause(sprint: str, sprint_id: Any = None) -> str:
    """``sprint = <id>`` when known, else the exact sprint name."""
    if sprint_id is not None and str(sprint_id).strip():
        return f"sprint = {str(sprint_id).strip()}"
    name = str(sprint).replace('"', r"\"")
    return f'sprint = "{name}"'


def candidate_jql(sprint: str, sprint_id: Any = None) -> str:
    return f"{sprint_clause(sprint, sprint_id)} AND statusCategory != Done"


def status_category(issue: Mapping[str, Any]) -> str:
    """The readable category name, with the category key as the fallback."""
    fields = issue.get("fields") if isinstance(issue.get("fields"), Mapping) else {}
    status = fields.get("status") if isinstance(fields.get("status"), Mapping) else {}
    category = (
        status.get("statusCategory")
        if isinstance(status.get("statusCategory"), Mapping)
        else {}
    )
    name = str(category.get("name") or "").strip()
    if name:
        return name
    key = str(category.get("key") or "").strip().lower()
    return {"new": "To Do", "indeterminate": "In Progress", "done": "Done"}.get(
        key, key or "unknown"
    )


def status_name(issue: Mapping[str, Any]) -> str:
    fields = issue.get("fields") if isinstance(issue.get("fields"), Mapping) else {}
    status = fields.get("status") if isinstance(fields.get("status"), Mapping) else {}
    return str(status.get("name") or "").strip() or status_category(issue)


def is_done(issue: Mapping[str, Any]) -> bool:
    return status_category(issue).strip().lower() == "done"


def issue_key(issue: Mapping[str, Any]) -> str:
    return str(issue.get("key") or "").strip()


def issue_summary(issue: Mapping[str, Any]) -> str:
    fields = issue.get("fields") if isinstance(issue.get("fields"), Mapping) else {}
    return str(fields.get("summary") or "").strip()


def search_issues(transport: Any, jql: str, *, page_size: int | None = None) -> list[Mapping[str, Any]]:
    """One paged ``jira_search``; an incomplete page is never "no match"."""
    limit = page_size or search_limit()
    page = transport.search(jql, limit=limit)
    issues = page.get("issues")
    if not isinstance(issues, list) or not all(
        isinstance(item, Mapping) for item in issues
    ):
        raise ValueError("jira_search returned an unstructured issue list")
    collected = list(issues)
    total = page.get("total")
    total = int(total) if isinstance(total, (int, float)) else len(collected)
    offset = int(page.get("start_at") or 0) + len(collected)
    while len(collected) < total:
        if not hasattr(transport, "search_page"):
            raise ValueError("jira_search returned an incomplete page and cannot page")
        more = transport.search_page(jql, limit, offset)
        values = more.get("issues")
        if not isinstance(values, list) or not values:
            raise ValueError("jira_search paging stalled before the total")
        collected.extend(item for item in values if isinstance(item, Mapping))
        offset += len(values)
    return collected


# ── Candidate detection ─────────────────────────────────────────────────────


def written_tasks_by_key(
    drafts: Mapping[str, Mapping[str, Any]],
) -> dict[str, tuple[str, Mapping[str, Any]]]:
    """Join key -> (developer, task), only for written, non-cancelled tasks."""
    index: dict[str, tuple[str, Mapping[str, Any]]] = {}
    for developer in sorted(drafts):
        metadata = drafts[developer]
        for task in metadata.get("tasks") or []:
            if not isinstance(task, Mapping):
                continue
            if task.get("state") != "written":
                continue
            jira = task.get("jira") if isinstance(task.get("jira"), Mapping) else {}
            key = str(jira.get("key") or "").strip().upper()
            if not key:
                continue
            index.setdefault(key, (developer, task))
    return index


def tasks_by_key(
    drafts: Mapping[str, Mapping[str, Any]],
) -> dict[str, tuple[str, Mapping[str, Any]]]:
    """Every keyed task, whatever its state: the exclusion set for candidates."""
    index: dict[str, tuple[str, Mapping[str, Any]]] = {}
    for developer in sorted(drafts):
        metadata = drafts[developer]
        for task in metadata.get("tasks") or []:
            if not isinstance(task, Mapping):
                continue
            jira = task.get("jira") if isinstance(task.get("jira"), Mapping) else {}
            key = str(jira.get("key") or "").strip().upper()
            if not key:
                continue
            index.setdefault(key, (developer, task))
    return index


def original_hours(task: Mapping[str, Any]) -> float | int | None:
    carry = task.get("carry") if isinstance(task.get("carry"), Mapping) else {}
    value = carry.get("original_hours")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _number(value)
    return _number(task.get("hours_needed"))


def last_known_remaining(task: Mapping[str, Any]) -> float | int | None:
    """``carry.last_known_remaining``, else original, else ``hours_needed``.

    The field is the contract's ``last_known_remaining``; a task's
    ``carry.original_hours`` preserves the previous sprint's estimate. Jira is
    never consulted: only the vault knows what the developer last reported.
    """
    carry = task.get("carry") if isinstance(task.get("carry"), Mapping) else {}
    for value in (
        carry.get("remaining_hours"),
        carry.get("last_known_remaining"),
        carry.get("original_hours"),
        task.get("hours_needed"),
    ):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return _number(value)
    return None


def build_candidates(
    issues: Sequence[Mapping[str, Any]],
    drafts: Mapping[str, Mapping[str, Any]],
    mapping: Mapping[str, Mapping[str, Any]],
    *,
    sprint: str,
    now: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Return ``(candidates, unmatched, warnings)`` for one Jira page set."""
    index = written_tasks_by_key(drafts)
    known = tasks_by_key(drafts)
    candidates: list[dict[str, Any]] = []
    unmatched: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen: set[str] = set()

    for issue in issues:
        key = issue_key(issue)
        if not key:
            warnings.append(
                language.failure(
                    "یکی از نتیجه‌های جست‌وجوی Jira کلید نداشت و نادیده گرفته شد",
                    "جست‌وجوی Jira را بررسی کنید یا با مدیر سیستم هماهنگ کنید",
                )
            )
            continue
        if is_done(issue):
            unmatched.append(
                {
                    "jira_key": key,
                    "summary": issue_summary(issue),
                    "reason": "closed",
                    "flagged_at": now,
                }
            )
            continue
        joined = index.get(key.upper())
        if joined is None:
            if key.upper() in known:
                # The vault task exists but is never written or is cancelled:
                # excluded by D11, not a missing link.
                continue
            unmatched.append(
                {
                    "jira_key": key,
                    "summary": issue_summary(issue),
                    "reason": "needs_vault_link",
                    "flagged_at": now,
                }
            )
            continue
        developer, task = joined
        if developer not in mapping:
            if key.upper() not in seen:
                seen.add(key.upper())
                unmatched.append(
                    {
                        "jira_key": key,
                        "summary": issue_summary(issue),
                        "reason": "needs_assignee",
                        "flagged_at": now,
                    }
                )
            continue
        if key.upper() in seen:
            warnings.append(
                language.failure(
                    f"کلید `{key}` بیش از یک بار در صفحه‌های Jira آمد",
                    "جست‌وجوی Jira را بررسی کنید یا با مدیر سیستم هماهنگ کنید",
                )
            )
            continue
        seen.add(key.upper())
        candidates.append(
            {
                "task_id": str(task.get("id")),
                "jira_key": key,
                "assignee": developer,
                "title": str(task.get("title") or "").strip(),
                "original_hours": original_hours(task),
                "last_known_remaining": last_known_remaining(task),
                "jira_status_category": status_category(issue),
                "jira_status": status_name(issue),
                "flags": [],
                "source_sprint": sprint,
            }
        )

    candidates.sort(key=lambda item: str(item["task_id"]))
    unmatched.sort(key=lambda item: str(item["jira_key"]))
    return candidates, unmatched, warnings


def developers_of(candidates: Sequence[Mapping[str, Any]]) -> list[str]:
    return sorted({str(item["assignee"]) for item in candidates})


def candidates_for(candidates: Sequence[Mapping[str, Any]], developer: str) -> list[Mapping[str, Any]]:
    return sorted(
        (
            item
            for item in candidates
            if str(item.get("assignee")) == developer
        ),
        key=lambda item: str(item.get("task_id")),
    )


# ── Reply parsing ───────────────────────────────────────────────────────────


def _hours_value(text: str, *, hours_per_day: float | None = None) -> float | None:
    """Hours named by one reply clause; a day phrase is converted at the boundary.

    The conversion never touches the original estimate: the caller stores only
    the proposed remaining hours.
    """
    try:
        estimate = intake.parse_estimate(
            text,
            hours_per_day=(
                intake.DEFAULT_ESTIMATE_HOURS_PER_DAY
                if hours_per_day is None
                else hours_per_day
            ),
        )
    except intake.EstimateError:
        return None
    return estimate.hours


def _candidate_lookup(
    candidates: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    lookup: dict[str, Mapping[str, Any]] = {}
    for candidate in candidates:
        lookup[str(candidate["task_id"]).lower()] = candidate
        if candidate.get("jira_key"):
            lookup[str(candidate["jira_key"]).lower()] = candidate
    return lookup


def _split_target(
    line: str, candidates: Sequence[Mapping[str, Any]]
) -> tuple[Mapping[str, Any] | None, str]:
    """Split ``<task-id>: <body>`` or ``<task-id> <body>``; never guess an id."""
    lookup = _candidate_lookup(candidates)

    head, separator, body = line.partition(":")
    if separator and head.strip().lower() in lookup:
        return lookup[head.strip().lower()], body.strip()
    parts = line.split(None, 1)
    if parts:
        token = parts[0].rstrip(":").lower()
        if token in lookup:
            return lookup[token], parts[1].strip() if len(parts) > 1 else ""
    return None, line.strip()


def _parse_body(
    body: str,
    candidate: Mapping[str, Any],
    verbatim: str,
    *,
    hours_per_day: float | None = None,
) -> tuple[ParsedReply | None, str | None]:
    last_known = _number(candidate.get("last_known_remaining"))
    if last_known is None:
        return None, language.failure(
            f"برای `{candidate.get('task_id')}` ساعت باقی‌مانده‌ای ثبت نشده است",
            "با مدیر هماهنگ کنید تا مقدار تسک در Jira اصلاح شود",
        )

    clauses = [clause.strip() for clause in body.split(";") if clause.strip()]
    if not clauses:
        return None, language.failure(
            f"پاسخ برای `{candidate.get('task_id')}` خالی است",
            f"دست‌کم یک بند به شکل `{REPLY_FORM}` بفرستید",
        )

    requested: float | None = None
    kind: str | None = None
    progress: str | None = None
    blocked: str | None = None
    scope: str | None = None
    for clause in clauses:
        match = _HOURS_CLAUSE.match(clause)
        if match:
            if kind is not None or requested is not None:
                return None, language.failure(
                    f"برای `{candidate.get('task_id')}` بیش از یک بند ساعت آمده است",
                    f"فقط یک بند ساعت با شکل `{REPLY_FORM}` بفرستید",
                )
            requested = _hours_value(match.group("hours"), hours_per_day=hours_per_day)
            kind = match.group("kind").lower()
            if requested is None:
                return None, language.failure(
                    f"ساعت در پاسخ `{candidate.get('task_id')}` عدد معتبری نیست",
                    "یک عدد مثبت با گام 0.5 بفرستید؛ مقادیر مجاز: "
                    f"{intake.ACCEPTED_HOURS}",
                )
            continue
        match = _KIND_HOURS_CLAUSE.match(clause)
        if match:
            if kind is not None or requested is not None:
                return None, language.failure(
                    f"برای `{candidate.get('task_id')}` بیش از یک بند ساعت آمده است",
                    f"فقط یک بند ساعت با شکل `{REPLY_FORM}` بفرستید",
                )
            requested = _hours_value(match.group("hours"), hours_per_day=hours_per_day)
            kind = match.group("kind").lower()
            if requested is None:
                return None, language.failure(
                    f"ساعت در پاسخ `{candidate.get('task_id')}` عدد معتبری نیست",
                    "یک عدد مثبت با گام 0.5 بفرستید؛ مقادیر مجاز: "
                    f"{intake.ACCEPTED_HOURS}",
                )
            continue
        if _VALID_CLAUSE.match(clause):
            if kind is not None:
                return None, language.failure(
                    f"برای `{candidate.get('task_id')}` بیش از یک بند ساعت آمده است",
                    f"فقط یک بند ساعت با شکل `{REPLY_FORM}` بفرستید",
                )
            kind = "valid"
            continue
        match = _DONE_CLAUSE.match(clause)
        if match:
            progress = match.group("note").strip()
            continue
        match = _BLOCKED_CLAUSE.match(clause)
        if match:
            blocked = match.group("reason").strip()
            continue
        match = _SCOPE_CLAUSE.match(clause)
        if match:
            scope = match.group("note").strip()
            continue
        return None, language.failure(
            f"بند «{clause}» در پاسخ `{candidate.get('task_id')}` شناخته نشد",
            f"از شکل `{REPLY_FORM}` استفاده کنید",
        )

    if kind is None:
        if blocked and scope:
            return None, language.failure(
                f"در پاسخ `{candidate.get('task_id')}` هم مسدودی و هم تغییر دامنه آمده است",
                "فقط یکی از `blocked` یا `scope` را بفرستید",
            )
        if blocked:
            kind = "blocked"
        elif scope:
            kind = "scope_changed"
        else:
            return None, language.failure(
                f"نوع پاسخ `{candidate.get('task_id')}` روشن نیست",
                f"هر بند را با یکی از شکل‌های `{REPLY_FORM}` شروع کنید",
            )

    if kind == "valid":
        if requested is not None and abs(float(requested) - float(last_known)) > _EPSILON:
            return None, language.failure(
                f"`valid` برای `{candidate.get('task_id')}` ساعت را تغییر نمی‌دهد",
                "برای تغییر، `reduced` یا `extend` را با ساعت تازه بفرستید؛ "
                f"آخرین مقدار {hours(last_known)} است",
            )
        proposed = last_known
    elif kind == "reduced":
        assert requested is not None
        if requested >= float(last_known):
            return None, language.failure(
                f"`reduced` باید کمتر از آخرین مقدار `{candidate.get('task_id')}` باشد "
                f"({hours(last_known)})",
                "`valid` یا `extend` را بفرستید",
            )
        proposed = _number(requested)
    elif kind == "extend":
        assert requested is not None
        if requested <= float(last_known):
            return None, language.failure(
                f"`extend` باید بیشتر از آخرین مقدار `{candidate.get('task_id')}` باشد "
                f"({hours(last_known)})",
                "`valid` یا `reduced` را بفرستید",
            )
        proposed = _number(requested)
    elif kind == "blocked":
        proposed = last_known
        if not blocked:
            return None, language.failure(
                f"پیشنهاد مسدود برای `{candidate.get('task_id')}` دلیل ندارد",
                "دلیل مسدودی را به شکل `blocked <reason>` بفرستید",
            )
    elif kind == "scope_changed":
        proposed = last_known
        if not scope:
            return None, language.failure(
                f"تغییر دامنه برای `{candidate.get('task_id')}` یادداشت ندارد",
                "دامنه تازه را به شکل `scope <note>` بفرستید",
            )
    else:  # pragma: no cover - the parser only produces known kinds
        return None, language.failure(
            f"نوع پاسخ `{kind}` برای `{candidate.get('task_id')}` شناخته نشد",
            f"پاسخ را با شکل `{REPLY_FORM}` دوباره بفرستید",
        )

    return (
        ParsedReply(
            task_id=str(candidate.get("task_id")),
            jira_key=str(candidate.get("jira_key") or "") or None,
            kind=kind,
            proposed_remaining=proposed,
            last_known_remaining=last_known,
            progress_note=progress,
            blocked_reason=blocked,
            scope_note=scope,
            verbatim_reply=verbatim,
        ),
        None,
    )


def parse_reply(
    reply: str,
    candidates: Sequence[Mapping[str, Any]],
    *,
    hours_per_day: float | None = None,
) -> ParseResult:
    """Parse the documented reply form; free text only when unambiguous.

    ``hours_per_day`` converts a day phrase in a remain clause at the boundary;
    the original estimate is never recomputed.
    """
    result = ParseResult()
    text = str(reply or "").strip()
    if not text:
        result.errors.append(
            language.failure(
                "پاسخ خالی است",
                f"با شکل `{REPLY_FORM}` پاسخ بدهید",
            )
        )
        return result
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    seen: set[str] = set()
    lookup = _candidate_lookup(candidates)
    for line in lines:
        parts = line.split(None, 1)
        first = parts[0].rstrip(":").strip() if parts else ""
        if _TASK_TOKEN.match(first) and first.lower() not in lookup:
            result.unknown_tasks.append(first)
            continue
        target, body = _split_target(line, candidates)
        if target is None:
            if len(candidates) == 1 and _DIRECTIVE_START.match(line):
                target = candidates[0]
                body = line
            else:
                result.errors.append(
                    language.failure(
                        "نمی‌توانم تشخیص دهم این پاسخ به کدام تسک مربوط است",
                        "هر خط را با شناسه تسک یا کلید Jira شروع کنید",
                    )
                )
                continue
        parsed, error = _parse_body(
            body, target, line, hours_per_day=hours_per_day
        )
        if error:
            result.errors.append(error)
            continue
        assert parsed is not None
        if parsed.task_id in seen:
            result.errors.append(
                language.failure(
                    f"در پاسخ، تسک `{parsed.task_id}` دو بار آمده است",
                    "برای هر تسک فقط یک بند بفرستید",
                )
            )
            continue
        seen.add(parsed.task_id)
        result.entries.append(parsed)
    return result


def proposal_version(proposal: Mapping[str, Any], ordinal: int) -> str:
    """A stable proposal identity; a correction gets a new ordinal and hash."""
    payload = {
        "task_id": proposal.get("task_id"),
        "jira_key": proposal.get("jira_key"),
        "last_known_remaining": proposal.get("last_known_remaining"),
        "kind": proposal.get("kind"),
        "proposed_remaining": proposal.get("proposed_remaining"),
        "source": proposal.get("source"),
        "revision": int(ordinal),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return digest_text(encoded)


def make_proposal(
    parsed: ParsedReply,
    candidate: Mapping[str, Any],
    *,
    at: str,
    source: str,
    supplied_by: str | None,
    ordinal: int,
    verbatim: str | None = None,
) -> dict[str, Any]:
    proposal = {
        "task_id": parsed.task_id,
        "kind": parsed.kind,
        "original_hours": _number(candidate.get("original_hours")),
        "last_known_remaining": _number(candidate.get("last_known_remaining")),
        "proposed_remaining": parsed.proposed_remaining,
        "progress_note": parsed.progress_note,
        "blocked_reason": parsed.blocked_reason,
        "scope_note": parsed.scope_note,
        "source": source,
        "supplied_by": supplied_by,
        "verbatim_reply": verbatim if verbatim is not None else parsed.verbatim_reply,
        "replied_at": at,
        "proposal_version": "",
        "decision": "none",
        "decided_by": None,
        "decided_at": None,
        "apply_status": "skipped" if parsed.kind in REPORT_ONLY_KINDS else "none",
        "applied_at": None,
        "late": False,
        "last_error": None,
    }
    proposal["proposal_version"] = proposal_version(proposal, ordinal)
    return proposal


def next_ordinal(record: Mapping[str, Any], task_id: str) -> int:
    """One more than every earlier proposal event for the task (corrections bump)."""
    count = 0
    for entry in record.get("audit") or []:
        if not isinstance(entry, Mapping):
            continue
        if str(entry.get("task_id")) != task_id:
            continue
        if entry.get("action") in (
            "carry.clarification_received",
            "carry.proposal_supplied",
        ):
            count += 1
    return count + 1


def upsert_proposal(
    record: dict[str, Any], proposal: Mapping[str, Any]
) -> dict[str, Any]:
    """Replace a task's undecided proposal in place; append a new one otherwise."""
    proposals = record.setdefault("proposals", [])
    for index, existing in enumerate(proposals):
        if not isinstance(existing, Mapping):
            continue
        if str(existing.get("task_id")) != str(proposal.get("task_id")):
            continue
        if str(existing.get("decision") or "none") != "none":
            raise ValueError(
                language.failure(
                    f"`{proposal.get('task_id')}` پیش‌تر تصمیم گرفته شده و اصلاح نمی‌شود",
                    "تصمیم تازه‌ای ثبت کنید یا با مدیر هماهنگ کنید",
                )
            )
        proposals[index] = dict(proposal)
        return dict(proposal)
    proposals.append(dict(proposal))
    return dict(proposal)


# ── Unclarified ─────────────────────────────────────────────────────────────


def proposed_task_ids(record: Mapping[str, Any], developer: str | None = None) -> set[str]:
    ids: set[str] = set()
    for proposal in record.get("proposals") or []:
        if not isinstance(proposal, Mapping):
            continue
        ids.add(str(proposal.get("task_id")))
    if developer is None:
        return ids
    allowed = {
        str(candidate.get("task_id"))
        for candidate in record.get("candidates") or []
        if isinstance(candidate, Mapping)
        and str(candidate.get("assignee")) == developer
    }
    return ids & allowed


def unclarified_task_ids(
    record: Mapping[str, Any], *, now: datetime, reply_deadline: datetime | None
) -> list[str]:
    """Candidates still without a proposal after the reply deadline."""
    if reply_deadline is None or now <= reply_deadline:
        return []
    if record.get("closed_at"):
        return []
    proposed = proposed_task_ids(record)
    return sorted(
        str(candidate.get("task_id"))
        for candidate in record.get("candidates") or []
        if isinstance(candidate, Mapping)
        and str(candidate.get("task_id")) not in proposed
    )


def already_audited(record: Mapping[str, Any], task_id: str) -> bool:
    for entry in record.get("audit") or []:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("action") == "carry.unclarified" and str(
            entry.get("task_id")
        ) == task_id:
            return True
    return False


# ── Copy ────────────────────────────────────────────────────────────────────


def render_dm(
    developer: str,
    candidates: Sequence[Mapping[str, Any]],
    *,
    sprint: str,
    reply_deadline: datetime | None,
) -> str:
    lines = [
        f"{language.HEADINGS['carry_review']} {sprint}",
        "",
        f"{developer}، دو روز کاری تا بستن اسپرینت مانده. برای هر تسک پاسخ بده:",
        f"`{REPLY_FORM}`",
        "",
    ]
    for candidate in sorted(candidates, key=lambda item: str(item.get("task_id"))):
        lines.extend(
            [
                f"- {candidate.get('task_id')} · {candidate.get('jira_key')} · "
                f"{candidate.get('title')}",
                f"  اصلی {hours(candidate.get('original_hours'))} · "
                f"آخرین مقدار {hours(candidate.get('last_known_remaining'))} · "
                f"{candidate.get('jira_status_category')}",
            ]
        )
    lines.extend(
        [
            "",
            f"تا {language.format_moment(reply_deadline) if reply_deadline else 'مهلت'} پاسخ بده.",
            "انتقال در Jira خودکار است؛ تخمین کاهش‌یافته یا افزایش‌یافته تأیید مدیر می‌خواهد.",
        ]
    )
    return "\n".join(lines)


def render_report(
    *,
    sprint: str,
    candidates: Sequence[Mapping[str, Any]],
    unmatched: Sequence[Mapping[str, Any]],
    reply_deadline: datetime | None,
    close_tick: datetime,
) -> str:
    developers = developers_of(candidates)
    lines = [
        f"{language.HEADINGS['carry_review']} {sprint}",
        "",
        f"اسپرینت: {sprint} · تیک بستن {isoformat(close_tick)} · "
        f"کاندیدها {len(candidates)} · توسعه‌دهندگان {len(developers)}",
        f"بی‌تطبیق: {len(unmatched)}",
        "",
    ]
    rows = [
        (
            str(candidate.get("assignee")),
            f"{candidate.get('task_id')} {candidate.get('title')}",
            str(candidate.get("jira_key")),
            hours(candidate.get("original_hours")),
            hours(candidate.get("last_known_remaining")),
            str(candidate.get("jira_status_category")),
        )
        for candidate in candidates
    ]
    lines.extend(_table(("مسئول", "تسک", "Jira", "اصلی", "آخرین مقدار", "وضعیت"), rows))
    lines.append("")
    lines.append(
        "از هر توسعه‌دهنده دربارهٔ پیشرفت، ساعت باقی‌مانده و اعتبار پرسیده شده است."
    )
    if reply_deadline is not None:
        lines.append(f"مهلت پاسخ: {language.format_moment(reply_deadline)}.")
    if unmatched:
        described = ", ".join(
            f"{item.get('jira_key')} ({_unmatched_phrase(str(item.get('reason')))})"
            for item in unmatched
        )
        lines.append(f"بی‌تطبیق: {described}.")
    else:
        lines.append("بی‌تطبیق: موردی نیست.")
    lines.extend(
        [
            "",
            "انتقال در Jira خودکار است. فقط تخمین کاهش‌یافته یا افزایش‌یافته تأیید می‌خواهد.",
        ]
    )
    return "\n".join(lines)


def _unmatched_phrase(reason: str) -> str:
    return {
        "needs_vault_link": "نیاز به پیوند با vault دارد",
        "needs_assignee": "نیاز به مسئول نگاشت‌شده دارد",
        "closed": "پیش از باز شدن بسته شد",
        "moved_sprint": "به اسپرینت دیگری منتقل شد",
    }.get(reason, reason)


# ── Record skeleton and body ────────────────────────────────────────────────


def new_record(
    *,
    sprint: str,
    sprint_number: int | None,
    timezone: str,
    opened_at: str,
    close_tick: str,
    decision_open_at: str | None,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "template_version": TEMPLATE_VERSION,
        "sprint": sprint,
        "sprint_number": sprint_number,
        "timezone": timezone,
        "opened_at": opened_at,
        "closed_at": None,
        "close_tick": close_tick,
        "report": {
            "message_id": None,
            "permalink": None,
            "channel_id": None,
            "opened_sha256": None,
            "decision_open_at": decision_open_at,
            "decision_open_message_id": None,
        },
        "candidates": [],
        "proposals": [],
        "unmatched": [],
        "imports": [],
        "report_log": [],
        "audit": [],
        "created_at": opened_at,
        "updated_at": opened_at,
    }


def audit_entry(
    record: Mapping[str, Any],
    *,
    at: str,
    by: str,
    role: str,
    action: str,
    task_id: str | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    return {
        "seq": len(record.get("audit") or []) + 1,
        "at": at,
        "by": by,
        "role": role,
        "action": action,
        "task_id": task_id,
        "detail": detail,
    }


def report_log_entry(*, at: str, kind: str, text: str) -> dict[str, Any]:
    return {"at": at, "kind": kind, "sha256": digest_text(text), "text": text}


def render_body(record: Mapping[str, Any]) -> str:
    candidates = [item for item in record.get("candidates") or [] if isinstance(item, Mapping)]
    proposals = [item for item in record.get("proposals") or [] if isinstance(item, Mapping)]
    unmatched = [item for item in record.get("unmatched") or [] if isinstance(item, Mapping)]
    imports = [item for item in record.get("imports") or [] if isinstance(item, Mapping)]
    report_log = [item for item in record.get("report_log") or [] if isinstance(item, Mapping)]
    audit = [item for item in record.get("audit") or [] if isinstance(item, Mapping)]
    by_task = {str(item.get("task_id")): item for item in proposals}
    unproposed = [
        item for item in candidates if str(item.get("task_id")) not in by_task
    ]
    approved = sum(
        1
        for item in proposals
        if str(item.get("decision")) in ("approved", "modified")
    )

    lines = [
        f"{language.HEADINGS['carry_review']} {_text(record.get('sprint'))}",
        "",
        f"> اسپرینت در حال بسته‌شدن {_text(record.get('sprint'))} ({_text(record.get('sprint_number'))}). "
        f"باز شده {_text(record.get('opened_at'))}؛ تیک بستن {_text(record.get('close_tick'))}.",
        "> فقط برای ادمین؛ هرگز در کانال تیم منتشر نمی‌شود.",
        "",
        language.HEADINGS["summary"],
        "",
        language.FIELD_VALUE_HEADER,
        language.TABLE_SEPARATOR,
        f"| کاندیدها | {len(candidates)} |",
        f"| در انتظار شفاف‌سازی | {len(unproposed)} |",
        f"| پیشنهادهای قابل تصمیم | {len(proposals)} |",
        f"| تغییرهای تأییدشده | {approved} |",
        f"| بی‌تطبیق | {len(unmatched)} |",
        f"| واردشده به | {_text(record.get('imported_into'))} |",
        "",
        language.HEADINGS["candidates"],
        "",
    ]
    lines.extend(
        _table(
            ("تسک", "Jira", "مسئول", "اصلی", "آخرین مقدار", "وضعیت", "نشانه‌ها"),
            [
                (
                    f"{item.get('task_id')} {item.get('title')}",
                    str(item.get("jira_key")),
                    str(item.get("assignee")),
                    hours(item.get("original_hours")),
                    hours(item.get("last_known_remaining")),
                    str(item.get("jira_status_category")),
                    ", ".join(str(flag) for flag in item.get("flags") or []) or "—",
                )
                for item in candidates
            ],
        )
    )
    lines.extend(["", language.HEADINGS["proposals"], ""])
    lines.extend(
        _table(
            (
                "تسک",
                "نوع",
                "اصلی",
                "آخرین مقدار",
                "پیشنهادی",
                "منبع",
                "پاسخ",
                "تصمیم",
                "اعمال",
            ),
            [
                (
                    str(item.get("task_id")),
                    str(item.get("kind")),
                    hours(item.get("original_hours")),
                    hours(item.get("last_known_remaining")),
                    hours(item.get("proposed_remaining")),
                    str(item.get("source")),
                    str(item.get("replied_at")),
                    str(item.get("decision")),
                    str(item.get("apply_status")),
                )
                for item in proposals
            ],
        )
    )
    lines.extend(["", language.HEADINGS["progress_notes"], ""])
    if not proposals:
        lines.append("—")
    for item in proposals:
        lines.extend(
            [
                f"**{item.get('task_id')}** — {_text(item.get('progress_note'), '_یادداشتی ثبت نشده است._')}  ",
                f"مسدود: {_text(item.get('blocked_reason'))} · "
                f"دامنه: {_text(item.get('scope_note'))}",
                "",
            ]
        )
    lines.extend(["", language.HEADINGS["unmatched"], ""])
    lines.extend(
        _table(
            ("Jira", "خلاصه", "دلیل", "علامت‌خورده"),
            [
                (
                    str(item.get("jira_key")),
                    str(item.get("summary")),
                    str(item.get("reason")),
                    str(item.get("flagged_at")),
                )
                for item in unmatched
            ],
        )
    )
    lines.extend(["", language.HEADINGS["imports"], ""])
    import_rows: list[tuple[str, str, str, str, str, str]] = []
    for entry in imports:
        for task in entry.get("tasks") or []:
            if isinstance(task, Mapping):
                import_rows.append(
                    (
                        str(entry.get("sprint")),
                        str(entry.get("imported_at")),
                        str(task.get("old_task_id")),
                        str(task.get("task_id")),
                        str(task.get("jira_key")),
                        str(task.get("status")),
                    )
                )
    lines.extend(
        _table(
            ("اسپرینت بعدی", "زمان ورود", "تسک قدیمی", "تسک جدید", "Jira", "وضعیت"),
            import_rows,
        )
    )
    lines.extend(["", language.HEADINGS["report_log"], ""])
    if not report_log:
        lines.append("—")
    for entry in report_log:
        lines.extend(
            [
                f"### {entry.get('kind')} — {entry.get('at')}",
                "",
                "```text",
                str(entry.get("text") or "").rstrip("\n"),
                "```",
                "",
            ]
        )
    lines.extend(["", language.HEADINGS["audit"], ""])
    lines.extend(
        _table(
            ("ردیف", "زمان", "توسط", "نقش", "اقدام", "تسک", "جزئیات"),
            [
                (
                    str(item.get("seq")),
                    str(item.get("at")),
                    str(item.get("by")),
                    str(item.get("role")),
                    str(item.get("action")),
                    _text(item.get("task_id")),
                    _text(item.get("detail")),
                )
                for item in audit
            ],
        )
    )
    lines.extend(
        [
            "",
            language.HEADINGS["metrics_captured"],
            "",
            "- خانواده‌های ثبت‌شده در این سند: `carry.*`، `task.carried_in`، `task.carried_out`،",
            "  `jira.write.*`، `notify.*`.",
            "- این سند متریک ذخیره نمی‌کند؛ دفتر متریک در هر گذار توسط helper به‌روز می‌شود.",
            "",
        ]
    )
    return "\n".join(lines)


def render_document(record: Mapping[str, Any]) -> str:
    import yaml

    front = yaml.safe_dump(
        dict(record), sort_keys=False, allow_unicode=True, default_flow_style=False
    )
    return f"---\n{front}---\n\n{render_body(record)}"


# ── Row helpers used by the commands module ─────────────────────────────────


def mark_unclarified(
    record: dict[str, Any],
    *,
    now: datetime,
    reply_deadline: datetime | None,
    at: str,
    by: str,
    role: str,
) -> list[str]:
    """Append one audit row per still-unproposed candidate; idempotent."""
    task_ids = unclarified_task_ids(record, now=now, reply_deadline=reply_deadline)
    for task_id in task_ids:
        if already_audited(record, task_id):
            continue
        candidate = next(
            (
                item
                for item in record.get("candidates") or []
                if isinstance(item, Mapping) and str(item.get("task_id")) == task_id
            ),
            {},
        )
        record.setdefault("audit", []).append(
            audit_entry(
                record,
                at=at,
                by=by,
                role=role,
                action="carry.unclarified",
                task_id=task_id,
                detail=f"last_known={hours(candidate.get('last_known_remaining'))}",
            )
        )
    return task_ids


def proposal_rows(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "task_id": item.get("task_id"),
            "kind": item.get("kind"),
            "proposed_remaining": item.get("proposed_remaining"),
            "source": item.get("source"),
            "replied_at": item.get("replied_at"),
            "proposal_version": item.get("proposal_version"),
            "decision": item.get("decision"),
            "decided_by": item.get("decided_by"),
            "decided_at": item.get("decided_at"),
            "apply_status": item.get("apply_status"),
            "applied_at": item.get("applied_at"),
            "late": bool(item.get("late")),
            "last_error": item.get("last_error"),
        }
        for item in record.get("proposals") or []
        if isinstance(item, Mapping)
    ]


def candidate_for(
    record: Mapping[str, Any], task_id: str
) -> Mapping[str, Any] | None:
    for item in record.get("candidates") or []:
        if isinstance(item, Mapping) and str(item.get("task_id")) == str(task_id):
            return item
    return None


def proposal_for(
    record: Mapping[str, Any], task_id: str
) -> Mapping[str, Any] | None:
    for item in record.get("proposals") or []:
        if isinstance(item, Mapping) and str(item.get("task_id")) == str(task_id):
            return item
    return None


def effective_remaining(proposal: Mapping[str, Any] | None) -> float | int | None:
    """The approved remaining, else the last known remaining."""
    if not isinstance(proposal, Mapping):
        return None
    decision = str(proposal.get("decision") or "none")
    value = proposal.get("proposed_remaining")
    if decision in ("approved", "modified"):
        return _number(value)
    return _number(proposal.get("last_known_remaining"))


def close_tick_moment(record: Mapping[str, Any]) -> datetime | None:
    raw = str(record.get("close_tick") or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def is_late(record: Mapping[str, Any], when: datetime) -> bool:
    tick = close_tick_moment(record)
    return tick is not None and when >= tick


def grace_deadline(
    *,
    start_date: date,
    end_date: date,
    workdays: Sequence[str],
    holidays: Iterable[date],
    timezone: Any,
) -> datetime | None:
    """End of the second working day after the successor sprint starts."""
    days = working_days_in_window(
        start_date, end_date, workdays=workdays, holidays=holidays
    )
    if not days:
        return None
    index = min(GRACE_WORKING_DAYS - 1, len(days) - 1)
    return datetime.combine(days[index], time(23, 59, 59), tzinfo=timezone)



def summary(record: Mapping[str, Any], *, now: datetime, reply_deadline: datetime | None) -> dict[str, Any]:
    candidates = [item for item in record.get("candidates") or [] if isinstance(item, Mapping)]
    proposals = proposal_rows(record)
    unmatched = [item for item in record.get("unmatched") or [] if isinstance(item, Mapping)]
    unclarified = unclarified_task_ids(record, now=now, reply_deadline=reply_deadline)
    return {
        "candidate_count": len(candidates),
        "developer_count": len(developers_of(candidates)),
        "proposal_count": len(proposals),
        "unmatched_count": len(unmatched),
        "unclarified_count": len(unclarified),
        "unclarified": unclarified,
        "proposals": proposals,
    }
