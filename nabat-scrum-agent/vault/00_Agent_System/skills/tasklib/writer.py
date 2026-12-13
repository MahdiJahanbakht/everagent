"""The one deterministic Jira writer.

An approved task becomes exactly one Jira ``Task`` issue. The writer owns every
rule in D13 that does not need a network client library:

* preflight (state, consent bundle, dedup, sprint, project, identity, content);
* the canonical managed description block and its exact marker;
* action selection (create, adopt, update, attach, verify, cancel);
* idempotency by ``Nabat-Draft-ID`` search before any create;
* attach only to the active sprint, never a move between sprints;
* read-back verification with a one-field correction;
* the task/Draft/audit/overview state after success or partial failure.

The transport is injected. Tests use the fixture transport; production uses the
MCP write transport. The module never prints, never touches the feature switch,
and never decides consent: it recomputes the bundle and refuses on a mismatch.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import yaml

from . import (
    atomic,
    checkpoint,
    dedup as dedup_engine,
    identity,
    language,
    locking,
    model,
    plan as plan_engine,
    review as review_engine,
)
from .errors import TaskError
from .transports.fixture import FixtureWriteTransport
from .transports.jira import JiraUnavailable
from .transports.jira_write import JiraWriteFailure, JiraWriteTransport

SKILL = "task-scheduler"
ACTOR = "task-scheduler"
ROLE = "scheduler"

MARKER_PREFIX = "Nabat-Draft-ID:"
ESTIMATE_PREFIX = "Nabat-Estimate:"
REMAINING_PREFIX = "Nabat-Remaining:"
DESCRIPTION_LIMIT = 30_000
STALE_WRITING_SECONDS = 600
SEARCH_LIMIT = 50
SPRINT_ROOT = "01_Sprints"
OVERVIEW_FILE = "00_Sprint_Overview.md"
AGENT_FAILURES_ROOT = "02_Daily_Reports/agent-failures"

GATE = "gated"
BLOCKED = "blocked"
READY = "ready"

# ── D13 failure taxonomy and retry policy ───────────────────────────────────

PERMISSION = "permission"
TRANSIENT = "transient"
VALIDATION = "validation"
NOT_FOUND = "not_found"
CONFLICT = "conflict"
PARTIAL = "partial"
UNKNOWN = "unknown"

RETRYABLE_CLASSES = (TRANSIENT, UNKNOWN)
STUCK_AFTER = 3
PERMISSION_COOLDOWN_SECONDS = 24 * 60 * 60
CANCEL_COMMENT_PREFIX = "Nabat-Cancel:"
CANCEL_DONE_NAMES = (
    "won't do",
    "wont do",
    "cancelled",
    "canceled",
    "rejected",
    "won't fix",
    "wont fix",
)

_PERMISSION_PATTERN = re.compile(
    r"\b(?:401|403)\b|unauthori[sz]ed|forbidden|not permitted|insufficient "
    r"(?:scope|permission)|permission|access denied",
    re.IGNORECASE,
)
_NOT_FOUND_PATTERN = re.compile(
    r"\b404\b|not found|does not exist|doesn't exist|no such|unknown issue|missing issue",
    re.IGNORECASE,
)
_CONFLICT_PATTERN = re.compile(
    r"\b409\b|conflict|multiple (?:issues|markers)|already linked", re.IGNORECASE
)
_VALIDATION_PATTERN = re.compile(
    r"\b(?:400|422)\b|invalid|required field|cannot be set|not valid|screen|"
    r"field configuration|does not support",
    re.IGNORECASE,
)
_CONTENT_PATTERN = re.compile(
    r"description|summary|acceptance|cause|proposed|solution|content|text",
    re.IGNORECASE,
)
_TRANSIENT_PATTERN = re.compile(
    r"timed? ?out|timeout|\b429\b|rate limit|too many requests|\b50[0-4]\b|"
    r"unavailable|connection|reset|temporar|try again|service unavailable",
    re.IGNORECASE,
)

_TRANSITION_DONE_CATEGORY = frozenset({"done", "complete", "completed"})


def classify_message(message: Any, *, default: str = UNKNOWN) -> tuple[str, str]:
    """Map provider text to ``(error_class, reason)`` without trusting silence."""
    text = str(message or "")
    if _PERMISSION_PATTERN.search(text):
        return PERMISSION, "permission_denied"
    if _NOT_FOUND_PATTERN.search(text):
        return NOT_FOUND, "target_not_found"
    if _CONFLICT_PATTERN.search(text):
        return CONFLICT, "conflict"
    if _VALIDATION_PATTERN.search(text):
        if _CONTENT_PATTERN.search(text):
            return VALIDATION, "validation_content"
        return VALIDATION, "validation_config"
    if _TRANSIENT_PATTERN.search(text):
        return TRANSIENT, "transient"
    return default, default


def as_failure(exc: BaseException) -> JiraWriteFailure:
    """Every transport exception becomes one classified failure."""
    if isinstance(exc, JiraWriteFailure):
        return exc
    error_class, reason = classify_message(exc)
    return JiraWriteFailure(str(exc) or error_class, error_class=error_class, reason=reason)


def failure_from_document(
    document: Any, tool: str, *, expect: str | None = None
) -> JiraWriteFailure | None:
    """Inspect one provider response; return a failure or ``None``.

    Checks every shape D13 names: a non-mapping result, ``isError``,
    ``operations_failed``, an ``error`` key, a failure ``message``, and a
    structured payload that is missing when one was expected.
    """
    if not isinstance(document, Mapping):
        return JiraWriteFailure(
            f"{tool} returned an unstructured result",
            error_class=UNKNOWN,
            reason="unstructured",
            document={"result": document},
        )
    detail = dict(document)
    if document.get("isError"):
        message = _failure_text(document) or f"{tool} reported isError"
        error_class, reason = classify_message(message)
        return JiraWriteFailure(
            message, error_class=error_class, reason=reason, document=detail
        )
    operations_failed = document.get("operations_failed")
    if operations_failed not in (None, [], {}):
        return JiraWriteFailure(
            _failure_text(document) or f"{tool} reported operations_failed",
            error_class=PARTIAL,
            reason="operations_failed",
            document=detail,
        )
    error = document.get("error")
    if error not in (None, "", {}, []):
        message = error if isinstance(error, str) else _failure_text(document)
        return JiraWriteFailure(
            str(message or f"{tool} returned an error"),
            error_class=PARTIAL,
            reason="error_key",
            document=detail,
        )
    message = document.get("message")
    if message and _looks_like_failure(document, message):
        error_class, reason = classify_message(message)
        return JiraWriteFailure(
            str(message), error_class=error_class, reason=reason, document=detail
        )
    if expect and expect not in document:
        # The MCP create_issue tool nests the created issue one level down
        # ({"message": ..., "issue": {"key": ...}}); a nested hit counts.
        nested = document.get("issue")
        if not _text(nested.get(expect) if isinstance(nested, Mapping) else None):
            return JiraWriteFailure(
                f"{tool} returned no {expect}",
                error_class=UNKNOWN,
                reason=f"missing_{expect}",
                document=detail,
            )
    return None


def _failure_text(document: Mapping[str, Any]) -> str:
    for key in ("message", "error", "detail", "reason"):
        value = document.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    errors = document.get("errors")
    if isinstance(errors, list):
        return " ".join(str(item) for item in errors if item)
    return ""


def _looks_like_failure(document: Mapping[str, Any], message: Any) -> bool:
    if document.get("success") is False:
        return True
    status = (
        document.get("status")
        or document.get("status_code")
        or document.get("http_status")
    )
    if isinstance(status, int) and status >= 400:
        return True
    if isinstance(status, str) and status.strip().lower() in (
        "error",
        "failed",
        "failure",
    ):
        return True
    text = str(message or "")
    return bool(
        _PERMISSION_PATTERN.search(text)
        or _NOT_FOUND_PATTERN.search(text)
        or _CONFLICT_PATTERN.search(text)
        or _VALIDATION_PATTERN.search(text)
        or _TRANSIENT_PATTERN.search(text)
    )


# ── Configuration and identity ──────────────────────────────────────────────


@dataclass(frozen=True)
class WriterConfig:
    project_keys: tuple[str, ...] = ()
    service_username: str | None = None
    board_id: str | None = None
    board_name: str | None = None
    board_aliases: str | None = None
    cancel_status: str | None = None
    jira_logins: Mapping[str, str] = field(default_factory=dict)

    @property
    def project(self) -> str | None:
        return self.project_keys[0] if len(self.project_keys) == 1 else None


@dataclass(frozen=True)
class SprintContext:
    name: str
    number: int | None
    status: str | None
    method: str | None
    jira_sprint_id: str | None
    migration_status: str | None


def load_config(vault: Path, config_path: str | Path | None = None) -> WriterConfig:
    """Read ``nabat.jira`` plus the Jira logins; absent means unconfigured."""
    from . import configfile

    effective = configfile.load_effective(Path(vault), config_path)
    keys = tuple(
        key
        for key in (_resolve_env(part) for part in (effective.get("jira.project_keys") or ()))
        if key
    )
    return WriterConfig(
        project_keys=keys,
        service_username=_resolve_env(effective.get("jira.service_username")),
        board_id=_resolve_env(effective.get("jira.board_id")),
        board_name=_resolve_env(effective.get("jira.board_name")),
        board_aliases=_resolve_env(effective.get("jira.board_aliases")),
        cancel_status=_resolve_env(effective.get("jira.cancel_status")),
        jira_logins=_team_logins(Path(vault)),
    )


def _resolve_env(value: Any) -> str | None:
    """Resolve one whole ``${VAR}`` reference; an unresolved one is absent.

    The ``nabat.jira`` block names deployment identity through env references,
    and the schema validates the reference without expanding it. The writer
    must expand it here: a missing value reads as absent so preflight fails
    closed, never as the literal ``${VAR}`` project or board id.
    """
    if not isinstance(value, str):
        return None
    from . import config_schema, configfile

    text = configfile.expand_env(value).strip()
    if not text or config_schema.env_reference(text):
        return None
    return text


def _team_logins(vault: Path) -> dict[str, str]:
    path = Path(vault) / "00_Agent_System/team-mapping.yaml"
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(raw, Mapping) or not isinstance(raw.get("developers"), list):
        return {}
    logins: dict[str, str] = {}
    for entry in raw["developers"]:
        if not isinstance(entry, Mapping):
            continue
        username = identity.mattermost_username(entry)
        login = identity.jira_username(entry)
        if username and login:
            logins[username] = login
    return logins


def transport_for(env: Mapping[str, str] | None = None) -> Any:
    """Select the fixture transport in tests, the MCP write transport otherwise."""
    import os

    source = env if env is not None else os.environ
    fixture = source.get("TASK_JIRA_FIXTURE")
    if fixture:
        return FixtureWriteTransport(fixture)
    return JiraWriteTransport()


def sprint_context(vault: Path, sprint: str) -> SprintContext:
    """Resolve a sprint by folder name or number, refusing a missing registry."""
    from .commands import draft as draft_commands

    wanted = str(sprint or "").strip()
    sprints = draft_commands._registry_sprints(Path(vault))
    if sprints is None:
        raise WriterError(
            language.failure(
                "دفتر رجیستری اسپرینت وجود ندارد؛ نویسنده به اسپرینت ثبت‌شده نیاز دارد",
                "از ادمین بخواهید اسپرینت را ثبت کند و دوباره بزنید",
            ),
            code="UNKNOWN_SPRINT",
            details={"sprint": wanted, "reason": "registry_missing"},
        )
    match: Mapping[str, Any] | None = None
    for entry in sprints:
        if str(entry.get("name") or "") == wanted:
            match = entry
            break
        number = entry.get("number")
        if wanted.isdigit() and isinstance(number, int) and number == int(wanted):
            match = entry
            break
    if match is None:
        raise WriterError(
            language.failure(
                f"اسپرینت `{wanted}` در رجیستری نیست",
                "نام اسپرینت را بررسی کنید یا از ادمین بخواهید آن را ثبت کند",
            ),
            code="UNKNOWN_SPRINT",
            details={
                "sprint": wanted,
                "candidates": [str(entry.get("name")) for entry in sprints if entry.get("name")],
            },
        )

    migration = match.get("jira_migration")
    migration_status = None
    if isinstance(migration, Mapping):
        migration_status = _text(migration.get("status"))
    elif isinstance(migration, str):
        migration_status = migration
    pending = match.get("pending_jira_migration")
    if pending and migration_status is None:
        migration_status = "pending"

    return SprintContext(
        name=str(match.get("name") or wanted),
        number=match.get("number") if isinstance(match.get("number"), int) else None,
        status=_text(match.get("status")),
        method=(_text(match.get("method")) or "").lower() or None,
        jira_sprint_id=_text(match.get("jira_sprint_id")),
        migration_status=migration_status,
    )


class WriterError(TaskError):
    """A handled writer refusal that the command may relay as an envelope."""

    reader = "person"

    def __init__(
        self,
        message: str,
        *,
        code: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = str(message)
        self.code = code
        self.details = dict(details or {})


# ── Canonical description ───────────────────────────────────────────────────


def render_hours(value: Any) -> str:
    """``6`` → ``6h``; ``4.5`` → ``4.5h`` (never ``4.50``)."""
    number = float(value)
    if number.is_integer():
        return f"{int(number)}h"
    return f"{number:.1f}".rstrip("0").rstrip(".") + "h"


def managed_block(task: Mapping[str, Any]) -> str:
    """The fixed order D13 defines; integers and halves only."""
    criteria = [
        str(item).strip()
        for item in task.get("acceptance_criteria") or []
        if isinstance(item, (str, int, float)) and str(item).strip()
    ]
    hours = render_hours(task.get("hours_needed"))
    lines = [
        marker_line(str(task.get("id"))),
        f"{ESTIMATE_PREFIX} {hours}",
        f"{REMAINING_PREFIX} {hours}",
        "",
        "## علت",
        str(task.get("cause") or "").strip(),
        "",
        "## راه‌حل پیشنهادی",
        str(task.get("proposed_solution") or "").strip(),
        "",
        "## معیارهای پذیرش",
    ]
    lines.extend(f"- {criterion}" for criterion in criteria)
    return "\n".join(lines)


def _plain_text(value: Any) -> str:
    """Flatten a Jira description (HTML or plain text) to comparable lines."""
    if value is None:
        return ""
    if isinstance(value, Mapping):
        return _adf_text(value)
    if isinstance(value, (list, tuple)):
        return "\n".join(_plain_text(item) for item in value)
    text = str(value)
    if "<" not in text and "&" not in text:
        return text
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|li|h[1-6])>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "- ", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return text


def _adf_text(node: Mapping[str, Any]) -> str:
    kind = node.get("type")
    if kind == "text":
        return str(node.get("text") or "")
    if kind == "hardBreak":
        return "\n"
    children = node.get("content")
    separator = "\n" if kind in ("paragraph", "heading", "listItem", "doc") else ""
    if isinstance(children, list):
        return separator.join(_adf_text(child) for child in children if isinstance(child, Mapping))
    return ""


def marker_of(description: Any) -> str | None:
    text = _plain_text(description)
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(MARKER_PREFIX):
            value = stripped[len(MARKER_PREFIX) :].strip()
            if value:
                return value
    return None




def block_present(description: Any, task: Mapping[str, Any]) -> bool:
    text = "\n".join(line.rstrip() for line in _plain_text(description).splitlines())
    expected = "\n".join(line.rstrip() for line in managed_block(task).splitlines())
    return expected in text


def compose_description(task: Mapping[str, Any], existing: Any = None) -> str:
    """Whole managed block on create; appended/replaced from the marker on update.

    Human text above an existing marker is preserved; everything from the
    marker to EOF is replaced.
    """
    block = managed_block(task)
    text = _plain_text(existing)
    if not text.strip():
        return block
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.strip().startswith(MARKER_PREFIX):
            above = "\n".join(lines[:index]).rstrip()
            return (above + "\n\n" + block) if above else block
    return text.rstrip() + "\n\n" + block


def description_fits(description: str) -> bool:
    return len(description) <= DESCRIPTION_LIMIT


# ── Carry-over apply (estimate change, no transition, no worklog) ───────────

CARRY_COMMENT_PREFIX = "Nabat-Carry:"
REVIEWED_PREFIX = "Nabat-Reviewed:"


@dataclass
class CarryApplyResult:
    """One carry-over Jira apply outcome."""

    status: str  # applied | skipped | failed
    key: str
    reason: str | None = None
    old_remaining: Any = None
    new_remaining: Any = None
    estimate: str | None = None
    reviewed: str | None = None
    description: str | None = None
    comment: str | None = None
    comment_added: bool = False
    comment_adopted: bool = False
    error_class: str | None = None
    last_error: str | None = None

    def to_data(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "jira_key": self.key,
            "reason": self.reason,
            "old_remaining": self.old_remaining,
            "new_remaining": self.new_remaining,
            "estimate": self.estimate,
            "reviewed": self.reviewed,
            "comment": self.comment,
            "comment_added": self.comment_added,
            "comment_adopted": self.comment_adopted,
            "error_class": self.error_class,
            "last_error": self.last_error,
        }


def _line_value(text: str, prefix: str) -> str | None:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix):
            value = stripped[len(prefix) :].strip()
            if value:
                return value
    return None


def estimate_of(description: Any) -> str | None:
    return _line_value(_plain_text(description), ESTIMATE_PREFIX)


def remaining_of(description: Any) -> str | None:
    return _line_value(_plain_text(description), REMAINING_PREFIX)


def reviewed_of(description: Any) -> str | None:
    return _line_value(_plain_text(description), REVIEWED_PREFIX)


def comment_bodies(issue: Mapping[str, Any]) -> list[str]:
    """Every readable comment body on a Jira issue document."""
    fields = issue.get("fields") if isinstance(issue.get("fields"), Mapping) else {}
    container = fields.get("comment") if isinstance(fields.get("comment"), Mapping) else {}
    values = container.get("comments") if isinstance(container, Mapping) else None
    if values is None:
        values = issue.get("comments")
    bodies: list[str] = []
    for entry in values or []:
        if isinstance(entry, Mapping):
            body = entry.get("body")
            if body is None:
                body = entry.get("comment")
            if body is not None:
                bodies.append(_plain_text(body))
        elif isinstance(entry, str):
            bodies.append(entry)
    return bodies


def carry_comment_present(issue: Mapping[str, Any], proposal_id: str) -> bool:
    prefix = f"{CARRY_COMMENT_PREFIX} {proposal_id}".strip()
    return any(body.strip().startswith(prefix) for body in comment_bodies(issue))


def carry_comment(
    *,
    proposal_id: str,
    task_id: str,
    old_remaining: Any,
    new_remaining: Any,
    approver: str,
    at: str,
) -> str:
    return "\n".join(
        [
            f"{CARRY_COMMENT_PREFIX} {proposal_id}",
            f"{task_id}: ساعت باقی‌مانده {render_hours(old_remaining)} -> "
            f"{render_hours(new_remaining)}؛ تأییدشده توسط {approver} در {at}.",
        ]
    )


def carry_description(
    task: Mapping[str, Any],
    existing: Any,
    *,
    remaining: Any,
    reviewed_by: str,
    reviewed_at: str,
) -> str:
    """Rewrite only the managed estimate lines; preserve everything else."""
    text = _plain_text(existing)
    if not text.strip():
        text = managed_block(task)
    lines = text.splitlines()
    marker_index = None
    for index, line in enumerate(lines):
        if line.strip().startswith(MARKER_PREFIX):
            marker_index = index
            break
    if marker_index is None:
        return text
    estimate = _line_value(text, ESTIMATE_PREFIX)
    if estimate is None:
        fallback = task.get("hours_needed")
        carry = task.get("carry") if isinstance(task.get("carry"), Mapping) else {}
        original = carry.get("original_hours")
        if isinstance(original, (int, float)) and not isinstance(original, bool):
            fallback = original
        estimate = render_hours(fallback)
    header_end = marker_index + 1
    while header_end < len(lines) and lines[header_end].strip().startswith(
        (ESTIMATE_PREFIX, REMAINING_PREFIX, REVIEWED_PREFIX)
    ):
        header_end += 1
    header = [
        lines[marker_index],
        f"{ESTIMATE_PREFIX} {estimate}",
        f"{REMAINING_PREFIX} {render_hours(remaining)}",
        f"{REVIEWED_PREFIX} {reviewed_by} {reviewed_at}",
    ]
    return "\n".join(lines[:marker_index] + header + lines[header_end:])


def apply_carry(
    transport: Any,
    *,
    task: Mapping[str, Any],
    key: str,
    proposal_id: str,
    remaining: Any,
    approver: str,
    at: str,
    allowed_sprint_ids: Sequence[str] | None = None,
    retries: int = 1,
) -> CarryApplyResult:
    """Rewrite the managed estimate block and add one ``Nabat-Carry`` comment.

    The issue is re-read first; a Done, moved, or missing issue is skipped with
    a reason and never recreated. No status transition, sprint movement, or
    worklog is performed.
    """
    result = CarryApplyResult(status="failed", key=str(key))
    issue, failure = _attempt(lambda: _checked(transport.get_issue(key), "jira_get_issue"), retries)
    if failure is not None:
        if failure.error_class == NOT_FOUND:
            result.status = "skipped"
            result.reason = "not_found"
        else:
            result.error_class = failure.error_class
            result.last_error = failure.message
        return result
    assert issue is not None
    if issue_is_done(issue):
        result.status = "skipped"
        result.reason = "closed"
        return result
    if allowed_sprint_ids:
        sprint_id = issue_sprint_id(issue)
        allowed = {str(item) for item in allowed_sprint_ids if str(item).strip()}
        if sprint_id and allowed and str(sprint_id) not in allowed:
            result.status = "skipped"
            result.reason = "moved_sprint"
            return result

    existing = issue_description(issue)
    if marker_of(existing) != str(task.get("id")):
        result.status = "skipped"
        result.reason = "marker_missing"
        return result

    old_remaining_text = remaining_of(existing)
    old_remaining: Any = old_remaining_text
    if old_remaining_text:
        try:
            old_remaining = float(old_remaining_text.rstrip("hH"))
        except ValueError:
            old_remaining = old_remaining_text
    estimate = estimate_of(existing) or render_hours(task.get("hours_needed"))
    reviewed = f"{approver} {at}"
    description = carry_description(
        task,
        existing,
        remaining=remaining,
        reviewed_by=approver,
        reviewed_at=at,
    )
    if not description_fits(description):
        result.error_class = VALIDATION
        result.last_error = "carry description exceeds the 30,000 character limit"
        return result

    _, failure = _attempt(
        lambda: _checked(
            transport.update_issue(str(key), {"description": description}),
            "jira_update_issue",
        ),
        retries,
    )
    if failure is not None:
        result.error_class = failure.error_class
        result.last_error = failure.message
        return result

    read_back, failure = _attempt(
        lambda: _checked(transport.get_issue(key), "jira_get_issue"), retries
    )
    if failure is not None:
        result.error_class = failure.error_class
        result.last_error = failure.message
        return result
    assert read_back is not None
    expected_remaining = render_hours(remaining)
    mismatched: list[str] = []
    if marker_of(issue_description(read_back)) != str(task.get("id")):
        mismatched.append("marker")
    if estimate_of(issue_description(read_back)) != estimate:
        mismatched.append("estimate")
    if remaining_of(issue_description(read_back)) != expected_remaining:
        mismatched.append("remaining")
    if reviewed_of(issue_description(read_back)) != reviewed:
        mismatched.append("reviewed")
    if mismatched:
        result.error_class = PARTIAL
        result.last_error = "read-back mismatch: " + ", ".join(mismatched)
        return result

    result.old_remaining = old_remaining
    result.new_remaining = _number_hours(remaining)
    result.estimate = estimate
    result.reviewed = reviewed
    result.description = description
    result.status = "applied"

    comment = carry_comment(
        proposal_id=proposal_id,
        task_id=str(task.get("id")),
        old_remaining=old_remaining if old_remaining is not None else remaining,
        new_remaining=remaining,
        approver=approver,
        at=at,
    )
    result.comment = comment
    if carry_comment_present(issue, proposal_id) or carry_comment_present(
        read_back, proposal_id
    ):
        result.comment_adopted = True
        return result
    _, failure = _attempt(
        lambda: _checked(transport.add_comment(str(key), comment), "jira_add_comment"),
        retries,
    )
    if failure is not None:
        result.status = "failed"
        result.error_class = failure.error_class
        result.last_error = f"comment failed: {failure.message}"
        return result
    result.comment_added = True
    return result


def _number_hours(value: Any) -> Any:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    return int(number) if number.is_integer() else round(number, 6)


# ── Preflight ───────────────────────────────────────────────────────────────


@dataclass
class Work:
    ok: bool
    status: str
    action: str | None = None
    reason: str | None = None
    project: str | None = None
    summary: str | None = None
    assignee: str | None = None
    reporter: str | None = None
    reporter_source: str | None = None
    key: str | None = None
    description: str | None = None
    attach: bool = False

    @property
    def blocked(self) -> bool:
        return self.status == BLOCKED


def _refusal(status: str, reason: str) -> Work:
    return Work(ok=False, status=status, reason=reason)


def _valid_hours(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    number = float(value)
    if number <= 0:
        return False
    return abs(round(number * 2) - number * 2) <= 1e-9


def marker_line(task_id: str) -> str:
    """The idempotency marker line for one task id."""
    return f"{MARKER_PREFIX} {task_id}"


def _valid_login(login: str | None) -> bool:
    if not login or not str(login).strip():
        return False
    value = str(login).strip()
    return not bool(re.search(r"\s", value)) and "<" not in value and ">" not in value


def _non_review_consent(metadata: Mapping[str, Any], task: Mapping[str, Any], source: str) -> str | None:
    """Verify a consent recorded outside the review flow.

    ``self_consent`` (a manager created or assigned the task), ``peer_override``
    (a manager overrode an escalated peer request), and ``previous_sprint`` (a
    carried task) all bind the writer to the exact material content through the
    per-task hash the recording command stored. The overload gate is separate:
    a non-review consent never implies consent to an over-capacity plan.
    """
    stored = task.get("consent_hash")
    if not isinstance(stored, str) or not stored:
        return "consent_missing"
    if stored != plan_engine.task_hash(task):
        return "consent_stale"
    if source == "self_consent":
        if task.get("self_consented") is not True:
            return "consent_missing"
        if task.get("origin") == "manager-assigned":
            confirmation = task.get("assignee_confirmation")
            if not isinstance(confirmation, Mapping) or confirmation.get("state") != "confirmed":
                return "consent_missing"
    gate = plan_engine.review_gate(metadata)
    overload = {
        plan_engine.GATE_OVERLOAD_UNCONSENTED,
        plan_engine.GATE_CONSENT_STALE,
        plan_engine.GATE_ZERO_CAPACITY,
    }
    if overload & set(gate.reasons):
        return "overload_consent_required"
    return None


def verify_consent(
    metadata: Mapping[str, Any],
    task: Mapping[str, Any],
    record: Mapping[str, Any] | None,
) -> str | None:
    """Recompute the accepted batch bundle; return a refusal code or ``None``."""
    if task.get("manager_consent") != "approved":
        return "consent_missing"
    source = str(task.get("consent_source") or "review")
    if source in ("self_consent", "peer_override", "previous_sprint"):
        return _non_review_consent(metadata, task, source)
    batch = review_engine.batch_for_task(record, str(task.get("id")))
    if batch is None:
        return "consent_missing"
    bundle = review_engine.internal_bundle(batch)
    live_ids = {
        str(item.get("id"))
        for item in batch.get("tasks") or []
        if isinstance(item, Mapping)
        and item.get("decision") not in ("cancelled", "expired")
    }
    tasks = [
        item
        for item in metadata.get("tasks") or []
        if isinstance(item, Mapping)
        and str(item.get("id")) in live_ids
        and item.get("state") != "cancelled"
    ]
    try:
        plan_engine.verify_bundle(metadata, bundle, tasks)
    except plan_engine.PlanError:
        return "consent_stale"
    return None


def preflight(
    *,
    sprint: SprintContext,
    config: WriterConfig,
    metadata: Mapping[str, Any],
    task: Mapping[str, Any],
    record: Mapping[str, Any] | None,
) -> Work:
    """Every rule that can refuse a write before the first Jira call."""
    jira = task.get("jira") if isinstance(task.get("jira"), Mapping) else {}
    key = _text(jira.get("key"))
    status = _text(jira.get("write_status")) or "pending"
    pending_action = _text(jira.get("pending_action"))
    resolution = _text(task.get("dedup_resolution"))

    if len(config.project_keys) != 1 or not config.project:
        return _refusal(BLOCKED, "multi_project")
    project = config.project

    # ── Post-approval cancel and edit (manager decision, same writer) ───────
    if pending_action == "cancel":
        if task.get("state") not in ("cancelled", "approved", "written"):
            return _refusal(BLOCKED, "not_cancellable")
        if not key:
            return Work(
                ok=True,
                status=READY,
                action="cancel_vault",
                project=project,
                attach=False,
            )
        return Work(
            ok=True,
            status=READY,
            action="cancel",
            project=project,
            key=key,
            attach=False,
        )
    if pending_action == "update" and (status == "written" or _text(jira.get("written_at"))):
        if task.get("state") not in ("written", "approved"):
            return _refusal(BLOCKED, "not_approved")
        if task.get("manager_consent") != "approved":
            return _refusal(BLOCKED, "consent_missing")
        if not key:
            return _refusal(BLOCKED, "key_missing")
        title = str(task.get("title") or "").strip()
        if not 1 <= len(title) <= model.MAX_TITLE_LENGTH:
            return _refusal(BLOCKED, "invalid_title")
        if not _valid_hours(task.get("hours_needed")):
            return _refusal(BLOCKED, "invalid_hours")
        assignee_login = config.jira_logins.get(str(task.get("assignee") or "").lower())
        if not _valid_login(assignee_login):
            return _refusal(BLOCKED, "unknown_assignee")
        description = managed_block(task)
        if not description_fits(description):
            return _refusal(BLOCKED, "content")
        return Work(
            ok=True,
            status=READY,
            action="post_update",
            project=project,
            summary=title,
            assignee=assignee_login,
            key=key,
            description=description,
            attach=False,
        )

    if task.get("state") != "approved":
        return _refusal(BLOCKED, "not_approved")

    # ── Sprint preflight ────────────────────────────────────────────────────
    if sprint.number is None:
        return _refusal(GATE, "sprint_unregistered")
    if sprint.method != "scrum":
        return _refusal(GATE, "sprint_not_scrum")
    if sprint.status != "active":
        return _refusal(GATE, "sprint_not_active")
    if sprint.migration_status in ("pending", "failed"):
        return _refusal(GATE, "sprint_migration")
    if not sprint.jira_sprint_id:
        return _refusal(GATE, "sprint_id_missing")

    # ── Consent and dedup ───────────────────────────────────────────────────
    if resolution == "cancel":
        return _refusal(BLOCKED, "dedup_cancel")
    consent = verify_consent(metadata, task, record)
    if consent == "overload_consent_required":
        return _refusal(GATE, consent)
    if consent is not None:
        return _refusal(BLOCKED, consent)
    if not dedup_engine.settled(task):
        return _refusal(BLOCKED, "dedup_unresolved")
    if resolution == "update_existing" and not (
        _text(task.get("dedup_resolution_key")) or key
    ):
        return _refusal(BLOCKED, "needs_clarification")

    # ── Project and action ──────────────────────────────────────────────────
    if status == "written" and pending_action is None:
        return _refusal(BLOCKED, "already_written")
    if status not in ("pending", "failed", "partial", "gated", "blocked", "verification_pending"):
        return _refusal(BLOCKED, "write_status")

    if resolution == "update_existing":
        action = "update"
        target_key = _text(task.get("dedup_resolution_key")) or key
        if not target_key:
            return _refusal(BLOCKED, "needs_clarification")
    elif pending_action == "attach" and key:
        action, target_key = "attach", key
    elif pending_action == "verify" and key:
        action, target_key = "verify", key
    elif key:
        action, target_key = "adopt", key
    else:
        action, target_key = "create", None

    if action == "create" and key:
        return _refusal(BLOCKED, "key_unexpected")
    if action in ("update", "attach", "verify", "adopt") and not target_key:
        return _refusal(BLOCKED, "key_missing")

    # ── Content and identity ────────────────────────────────────────────────
    title = str(task.get("title") or "").strip()
    if not 1 <= len(title) <= model.MAX_TITLE_LENGTH:
        return _refusal(BLOCKED, "invalid_title")
    if not _valid_hours(task.get("hours_needed")):
        return _refusal(BLOCKED, "invalid_hours")

    assignee_login = config.jira_logins.get(str(task.get("assignee") or "").lower())
    if not _valid_login(assignee_login):
        return _refusal(BLOCKED, "unknown_assignee")

    reporter = None
    reporter_source = None
    if action == "create":
        reporter = config.jira_logins.get(str(task.get("creator") or "").lower())
        reporter_source = "creator" if reporter else None
        if not _valid_login(reporter):
            reporter = config.service_username
            reporter_source = "service" if reporter else None
        if not _valid_login(reporter):
            return _refusal(BLOCKED, "reporter_missing")

    description = managed_block(task)
    if not description_fits(description):
        return _refusal(BLOCKED, "content")

    return Work(
        ok=True,
        status=READY,
        action=action,
        project=project,
        summary=title,
        assignee=assignee_login,
        reporter=reporter,
        reporter_source=reporter_source,
        key=target_key,
        description=description,
        attach=action in ("create", "adopt", "attach", "update"),
    )


# ── Jira document helpers ───────────────────────────────────────────────────


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _fields(issue: Mapping[str, Any]) -> Mapping[str, Any]:
    fields = issue.get("fields")
    if isinstance(fields, Mapping):
        return fields
    # The MCP get_issue tool answers with a flat issue object (no "fields").
    return issue


def issue_key(issue: Mapping[str, Any]) -> str | None:
    key = _text(issue.get("key"))
    if key:
        return key
    # The MCP create_issue tool answers with {"message": ..., "issue": {...}};
    # the created issue (and its key) is nested one level down.
    nested = issue.get("issue")
    if isinstance(nested, Mapping):
        return _text(nested.get("key"))
    return None


def issue_summary(issue: Mapping[str, Any]) -> str | None:
    return _text(_fields(issue).get("summary"))


def issue_description(issue: Mapping[str, Any]) -> Any:
    return _fields(issue).get("description")


def issue_project(issue: Mapping[str, Any]) -> str | None:
    project = _fields(issue).get("project")
    if isinstance(project, Mapping):
        return _text(project.get("key"))
    key = issue_key(issue)
    return key.split("-", 1)[0] if key and "-" in key else None


def _login(value: Any) -> str | None:
    if isinstance(value, Mapping):
        for name in ("name", "accountId", "emailAddress", "displayName"):
            found = _text(value.get(name))
            if found:
                return found
        return None
    return _text(value)


def issue_assignee(issue: Mapping[str, Any]) -> str | None:
    return _login(_fields(issue).get("assignee"))


def issue_reporter(issue: Mapping[str, Any]) -> str | None:
    return _login(_fields(issue).get("reporter"))


def issue_sprint_id(issue: Mapping[str, Any]) -> str | None:
    sprint = _fields(issue).get("sprint")
    if isinstance(sprint, Mapping):
        return _text(sprint.get("id"))
    if isinstance(sprint, (list, tuple)) and sprint:
        return issue_sprint_id({"fields": {"sprint": sprint[-1]}})
    return _text(sprint)


def issue_status(issue: Mapping[str, Any]) -> str | None:
    status = _fields(issue).get("status")
    if isinstance(status, Mapping):
        return _text(status.get("name"))
    return _text(status)


def issue_status_category(issue: Mapping[str, Any]) -> str | None:
    status = _fields(issue).get("status")
    if not isinstance(status, Mapping):
        return None
    category = status.get("statusCategory")
    if isinstance(category, Mapping):
        return (_text(category.get("key")) or _text(category.get("name")) or "").lower() or None
    return _text(status.get("status_category")) or _text(status.get("category"))


def issue_is_done(issue: Mapping[str, Any]) -> bool:
    category = issue_status_category(issue)
    if category in _TRANSITION_DONE_CATEGORY:
        return True
    name = (issue_status(issue) or "").strip().lower()
    return name in _TRANSITION_DONE_CATEGORY or name in ("done", "closed", "cancelled", "canceled")


def _transition_name(transition: Mapping[str, Any]) -> str:
    name = _text(transition.get("name"))
    if name:
        return name
    target = transition.get("to")
    if isinstance(target, Mapping):
        return _text(target.get("name")) or ""
    return _text(target) or ""


def _transition_done(transition: Mapping[str, Any]) -> bool:
    target = transition.get("to")
    category = None
    if isinstance(target, Mapping):
        status = target.get("statusCategory")
        if isinstance(status, Mapping):
            category = (_text(status.get("key")) or _text(status.get("name")) or "").lower() or None
        category = category or _text(target.get("category"))
    category = category or _text(transition.get("to_status_category"))
    if category and category.lower() in _TRANSITION_DONE_CATEGORY:
        return True
    return (transition.get("to") if isinstance(transition.get("to"), str) else "").strip().lower() in _TRANSITION_DONE_CATEGORY


def choose_cancel_transition(
    transitions: Sequence[Mapping[str, Any]], cancel_status: str | None
) -> Mapping[str, Any] | None:
    """Prefer the configured status, then a Done-category cancellation."""
    preferred = (cancel_status or "").strip().lower()
    if preferred:
        for transition in transitions:
            if not isinstance(transition, Mapping):
                continue
            if _transition_name(transition).strip().lower() == preferred:
                return transition
    allowed = set(CANCEL_DONE_NAMES)
    for transition in transitions:
        if not isinstance(transition, Mapping):
            continue
        if not _transition_done(transition):
            continue
        name = _transition_name(transition).strip().lower()
        if name in allowed:
            return transition
    return None


def _same_login(actual: str | None, expected: str | None) -> bool:
    if actual is None or expected is None:
        return actual == expected
    left = actual.strip().lower()
    right = expected.strip().lower()
    return left == right or left.split("@")[0] == right.split("@")[0]


def _checked(document: Any, tool: str, *, expect: str | None = None) -> Mapping[str, Any]:
    """Reject a structured-looking result that still carries a failure."""
    failure = failure_from_document(document, tool, expect=expect)
    if failure is not None:
        raise failure
    return document  # type: ignore[return-value]



def marker_jql(project: str, task_id: str) -> str:
    return f'project = {project} AND text ~ "Nabat-Draft-ID: {task_id}"'


def description_jql(project: str, task_id: str) -> str:
    return f'project = {project} AND description ~ "Nabat-Draft-ID: {task_id}"'


def _search_all(transport: Any, jql: str) -> list[Mapping[str, Any]]:
    """One paged, structured search; an incomplete page is not "no match"."""
    page = transport.search(jql, limit=SEARCH_LIMIT)
    page = _checked(page, "jira_search")
    issues = page.get("issues")
    if not isinstance(issues, list) or not all(isinstance(item, Mapping) for item in issues):
        raise JiraUnavailable("jira_search returned an unstructured issue list")
    collected = list(issues)
    total = page.get("total")
    total = int(total) if isinstance(total, int) else len(collected)
    start = int(page.get("start_at") or 0)
    while len(collected) < total:
        if not hasattr(transport, "search_page"):
            raise JiraUnavailable("jira_search returned an incomplete page")
        start = start + len(collected) if start == 0 else start + SEARCH_LIMIT
        more = transport.search_page(jql, SEARCH_LIMIT, start)
        more = _checked(more, "jira_search")
        values = more.get("issues")
        if not isinstance(values, list) or not values:
            raise JiraUnavailable("jira_search paging stalled before the total")
        collected.extend(item for item in values if isinstance(item, Mapping))
    return collected


def find_marker(
    transport: Any, project: str, task_id: str
) -> tuple[Mapping[str, Any] | None, str | None]:
    """Zero/one exact marker; a refusal code on conflict or unavailability."""
    for jql in (marker_jql(project, task_id), description_jql(project, task_id)):
        candidates = _search_all(transport, jql)
        exact: dict[str, Mapping[str, Any]] = {}
        for candidate in candidates:
            key = issue_key(candidate)
            if not key:
                raise JiraUnavailable("jira_search returned an issue without a key")
            full = _checked(transport.get_issue(key), "jira_get_issue")
            if marker_of(issue_description(full)) == task_id:
                exact[str(key)] = full
        if exact:
            if len(exact) > 1:
                return None, "conflict"
            issue = next(iter(exact.values()))
            if issue_project(issue) not in (None, project):
                return None, "conflict"
            return issue, None
        if candidates:
            # The text search saw the project but no exact marker: no fallback
            # is needed, and inventing one would be a second search.
            return None, None
    return None, None


# ── Results and state ───────────────────────────────────────────────────────


@dataclass
class TaskResult:
    task_id: str
    developer: str
    action: str | None
    status: str
    write_status: str | None = None
    gate_reason: str | None = None
    jira_key: str | None = None
    sprint_id: str | None = None
    created: bool = False
    attached: bool = False
    adopted: bool = False
    verified: bool = False
    error_class: str | None = None
    stuck: bool = False
    notifications: list[dict[str, Any]] = field(default_factory=list)
    deliverables: dict[str, str] = field(default_factory=dict)
    planned_calls: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_data(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "developer": self.developer,
            "action": self.action,
            "status": self.status,
            "write_status": self.write_status,
            "gate_reason": self.gate_reason,
            "jira_key": self.jira_key,
            "sprint_id": self.sprint_id,
            "created": self.created,
            "attached": self.attached,
            "adopted": self.adopted,
            "verified": self.verified,
            "error_class": self.error_class,
            "stuck": self.stuck,
            "notifications": list(self.notifications),
            "deliverables": dict(self.deliverables),
            "planned_calls": list(self.planned_calls),
            "warnings": list(self.warnings),
        }


def _jira(task: dict[str, Any]) -> dict[str, Any]:
    jira = task.get("jira")
    if not isinstance(jira, dict):
        jira = {}
        task["jira"] = jira
    return jira


def _audit(
    metadata: dict[str, Any],
    *,
    action: str,
    task_id: str,
    payload: Mapping[str, Any],
) -> None:
    """An enum-only audit detail: no title, description, or provider text."""
    entries = metadata.get("audit")
    if not isinstance(entries, list):
        entries = []
        metadata["audit"] = entries
    detail = " ".join(
        f"{name}={_enum(value)}" for name, value in payload.items() if value is not None
    )
    entries.append(
        {
            "seq": len(entries) + 1,
            "at": model.now_iso(),
            "by": ACTOR,
            "role": ROLE,
            "action": action,
            "task_id": task_id,
            "detail": detail or "none",
        }
    )


def _enum(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _payload(task: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    jira = task.get("jira") if isinstance(task.get("jira"), Mapping) else {}
    base = {
        "task_id": task.get("id"),
        "origin": task.get("origin"),
        "phase": task.get("phase"),
        "write_mode": extra.pop("write_mode", None),
        "jira_key": jira.get("key"),
        "sprint_id": jira.get("sprint_id"),
        "created": extra.pop("created", None),
        "late": extra.pop("late", None),
        "attempt": jira.get("attempts"),
        "error_class": extra.pop("error_class", None),
        "gate_reason": extra.pop("gate_reason", None),
        "latency_ms": extra.pop("latency_ms", None),
        "attached": extra.pop("attached", None),
    }
    base.update(extra)
    return base


def writing_stale(task: Mapping[str, Any], *, now: datetime | None = None) -> bool:
    """A ``writing`` older than ten minutes may be reset and retried."""
    if task.get("state") != "writing":
        return False
    timestamp = _text(task.get("updated_at"))
    if not timestamp:
        return False
    try:
        moment = datetime.fromisoformat(timestamp)
    except ValueError:
        return False
    current = now or datetime.now(moment.tzinfo)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=current.tzinfo)
    return (current - moment).total_seconds() > STALE_WRITING_SECONDS


def reset_stale_writing(task: dict[str, Any], *, now: datetime | None = None) -> bool:
    """A ``writing`` older than ten minutes returns to ``approved``."""
    if not writing_stale(task, now=now):
        return False
    task["state"] = "approved"
    jira = _jira(task)
    if jira.get("write_status") == "writing":
        jira["write_status"] = "pending"
    task["updated_at"] = model.now_iso()
    task["updated_by"] = ACTOR
    return True


def _apply_refusal(task: dict[str, Any], work: Work) -> None:
    jira = _jira(task)
    previous = _text(jira.get("pending_action"))
    jira["write_status"] = work.status
    jira["gate_reason"] = work.reason
    jira["last_error"] = work.reason
    jira["attempts"] = int(jira.get("attempts") or 0) + 1
    if previous is None:
        jira["pending_action"] = None


def _apply_partial_attach(task: dict[str, Any], key: str) -> None:
    jira = _jira(task)
    jira["key"] = key
    jira["write_status"] = "partial"
    jira["pending_action"] = "attach"
    jira["gate_reason"] = None
    jira["last_error"] = "attach_failed"
    jira["attempts"] = int(jira.get("attempts") or 0) + 1
    task["state"] = "approved"
    task["updated_at"] = model.now_iso()
    task["updated_by"] = ACTOR


def _apply_verification_pending(task: dict[str, Any], key: str) -> None:
    jira = _jira(task)
    jira["key"] = key
    jira["write_status"] = "verification_pending"
    jira["pending_action"] = "verify"
    jira["gate_reason"] = None
    jira["last_error"] = "read_back_unavailable"
    jira["attempts"] = int(jira.get("attempts") or 0) + 1
    task["state"] = "approved"
    task["updated_at"] = model.now_iso()
    task["updated_by"] = ACTOR


def _apply_written(
    task: dict[str, Any],
    *,
    key: str,
    sprint_id: str,
    work: Work,
) -> None:
    jira = _jira(task)
    jira["key"] = key
    jira["sprint_id"] = sprint_id
    jira["write_status"] = "written"
    jira["pending_action"] = None
    jira["gate_reason"] = None
    jira["last_error"] = None
    jira["error_class"] = None
    jira["written_at"] = model.now_iso()
    jira["attempts"] = 0
    jira["consecutive_failures"] = 0
    jira["write_stuck"] = False
    jira["notified"] = []
    jira["permission_reported_at"] = None
    jira["last_attempt_at"] = model.now_iso()
    if work.reporter:
        jira["reporter"] = work.reporter
        jira["reporter_source"] = work.reporter_source
    jira.setdefault("overview_sync", "pending")
    jira.setdefault("vault_sync", "pending")
    jira.setdefault("draft_sync", "pending")
    task["state"] = "written"
    task["updated_at"] = model.now_iso()
    task["updated_by"] = ACTOR


# ── Sprint existence and attachment ─────────────────────────────────────────


def _sprint_state(transport: Any, config: WriterConfig, sprint_id: str) -> tuple[str, str | None]:
    """``("present"|"missing"|"closed"|"unverified", reason)``."""
    if not config.board_id:
        return "unverified", "sprint_unverified"
    try:
        sprints = transport.list_sprints(config.board_id)
    except JiraUnavailable:
        return "unverified", "sprint_unverified"
    for sprint in sprints:
        if str(sprint.get("id")) != str(sprint_id):
            continue
        state = str(sprint.get("state") or "").lower()
        if state in ("closed", "completed"):
            return "closed", "sprint_closed"
        return "present", None
    return "missing", "sprint_missing"


def _attach(
    transport: Any,
    *,
    key: str,
    sprint_id: str,
) -> str | None:
    """Attach one issue; return ``"already"``, ``"wrong_sprint"``, or ``None``.

    Any provider failure raises a classified ``JiraWriteFailure`` through
    ``_checked``/the transport so the caller can retry only the attach.
    """
    current = _checked(transport.get_issue(key), "jira_get_issue")
    existing = issue_sprint_id(current)
    if existing == str(sprint_id):
        return "already"
    if existing:
        return "wrong_sprint"
    _checked(transport.add_to_sprint(str(sprint_id), key), "jira_add_issues_to_sprint")
    return None


# ── Read-back ───────────────────────────────────────────────────────────────


def _verify(
    transport: Any,
    *,
    key: str,
    work: Work,
    task: Mapping[str, Any],
    created: bool,
) -> tuple[Mapping[str, Any] | None, list[str], JiraWriteFailure | None]:
    """Return ``(issue, mismatched_fields, failure)`` after one read-back."""
    try:
        issue = _checked(transport.get_issue(key), "jira_get_issue")
    except JiraUnavailable as exc:
        return None, [], as_failure(exc)
    if issue_key(issue) != key:
        return issue, ["key"], JiraWriteFailure(
            f"the read-back returned {issue_key(issue)!r}, not {key!r}",
            error_class=CONFLICT,
            reason="conflict",
        )

    mismatched: list[str] = []
    if issue_summary(issue) != work.summary:
        mismatched.append("summary")
    if not _same_login(issue_assignee(issue), work.assignee):
        mismatched.append("assignee")
    if created and work.reporter and not _same_login(issue_reporter(issue), work.reporter):
        mismatched.append("reporter")
    if marker_of(issue_description(issue)) != str(task.get("id")):
        mismatched.append("marker")
    expected = compose_description(task, issue_description(issue))
    if not block_present(issue_description(issue), task):
        mismatched.append("description")
    elif created and _plain_text(issue_description(issue)).strip() != expected.strip():
        mismatched.append("description")
    return issue, mismatched, None


def _verify_post_update(
    transport: Any,
    *,
    key: str,
    work: Work,
    task: Mapping[str, Any],
) -> tuple[Mapping[str, Any] | None, list[str], JiraWriteFailure | None]:
    """Post-approval read-back: summary and managed block only, never identity."""
    try:
        issue = _checked(transport.get_issue(key), "jira_get_issue")
    except JiraUnavailable as exc:
        return None, [], as_failure(exc)
    if issue_key(issue) != key:
        return issue, ["key"], JiraWriteFailure(
            f"the read-back returned {issue_key(issue)!r}, not {key!r}",
            error_class=CONFLICT,
            reason="conflict",
        )
    mismatched: list[str] = []
    if issue_summary(issue) != work.summary:
        mismatched.append("summary")
    if marker_of(issue_description(issue)) != str(task.get("id")):
        mismatched.append("marker")
    if not block_present(issue_description(issue), task):
        mismatched.append("description")
    return issue, mismatched, None


def _correct(
    transport: Any,
    *,
    key: str,
    fields: Sequence[str],
    work: Work,
    task: Mapping[str, Any],
) -> list[str]:
    """Correct only the named fields; return the fields that stayed wrong."""
    payload: dict[str, Any] = {}
    uncorrectable: list[str] = []
    if "reporter" in fields:
        # Reporter is a create-only field; it is never corrected in place.
        uncorrectable.append("reporter")
    if "summary" in fields:
        payload["summary"] = work.summary
    if "assignee" in fields:
        payload["assignee"] = {"name": work.assignee}
    if "marker" in fields or "description" in fields:
        try:
            existing = _checked(transport.get_issue(key), "jira_get_issue")
        except JiraUnavailable:
            existing = {}
        payload["description"] = compose_description(task, issue_description(existing))
    if not payload:
        return uncorrectable
    try:
        transport.update_issue(key, payload)
    except JiraUnavailable:
        return list(fields)
    return uncorrectable


# ── Overview row ────────────────────────────────────────────────────────────


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def _split_row(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def update_overview(
    vault: Path,
    *,
    sprint_name: str,
    task: Mapping[str, Any],
    key: str,
) -> None:
    """Fill the ``Key`` cell of the matching/carried row, or append an ad-hoc row."""
    path = Path(vault) / SPRINT_ROOT / sprint_name / OVERVIEW_FILE
    title = _cell(task.get("title"))
    assignee = _cell(task.get("assignee"))
    hours = render_hours(task.get("hours_needed"))
    values = {
        "key": key,
        "title": title,
        "assignee": assignee,
        "hours": hours,
        "status": "To Do",
    }

    if not path.is_file():
        atomic.atomic_write_text(
            path,
            "\n".join(
                [
                    f"# {sprint_name}",
                    "",
                    language.HEADINGS["tasks"],
                    "",
                    "| # | کلید | عنوان | مسئول | ساعت | وضعیت |",
                    "|---|-----|-------|----------|-------|--------|",
                    f"| 1 | {key} | {title} | {assignee} | {hours} | To Do |",
                    "",
                ]
            ),
        )
        return

    lines = path.read_text(encoding="utf-8").splitlines()
    header_index = None
    header: list[str] = []
    for index, line in enumerate(lines):
        if not line.strip().startswith("|"):
            continue
        cells = _split_row(line)
        lowered = [language.OVERVIEW_ALIASES.get(cell.lower(), cell.lower()) for cell in cells]
        if "key" in lowered and "status" in lowered:
            header_index = index
            header = cells
            break
    if header_index is None:
        lines.extend(
            [
                "",
                language.HEADINGS["tasks"],
                "",
                "| # | کلید | عنوان | مسئول | ساعت | وضعیت |",
                "|---|-----|-------|----------|-------|--------|",
                f"| 1 | {key} | {title} | {assignee} | {hours} | To Do |",
                "",
            ]
        )
        atomic.atomic_write_text(path, "\n".join(lines))
        return

    lowered = [language.OVERVIEW_ALIASES.get(cell.lower(), cell.lower()) for cell in header]
    index_of = {name: position for position, name in enumerate(lowered)}
    cursor = header_index + 1
    if cursor < len(lines) and re.fullmatch(r"[|\-: ]+", lines[cursor].strip()):
        cursor += 1
    end = cursor
    while end < len(lines) and lines[end].strip().startswith("|"):
        end += 1

    carried = task.get("origin") == "carried" or bool(
        isinstance(task.get("carry"), Mapping) and task["carry"].get("from_sprint")
    )
    replaced = False
    for row_index in range(cursor, end):
        cells = _split_row(lines[row_index])
        key_cell = cells[index_of["key"]] if len(cells) > index_of["key"] else ""
        title_cell = (
            cells[index_of["title"]] if "title" in index_of and len(cells) > index_of["title"] else ""
        )
        same_key = key_cell and key_cell == key
        carried_match = carried and not key_cell and title_cell == title
        if not (same_key or carried_match):
            continue
        width = max(len(cells), len(header))
        cells = cells + [""] * (width - len(cells))
        for name, value in values.items():
            if name in index_of:
                cells[index_of[name]] = value
        lines[row_index] = "| " + " | ".join(cells[: len(header)]) + " |"
        replaced = True
        break

    if not replaced:
        count = sum(
            1
            for row_index in range(cursor, end)
            if _split_row(lines[row_index])
        )
        number = str(count + 1)
        row = [""] * len(header)
        if "#" in index_of:
            row[index_of["#"]] = number
        for name, value in values.items():
            if name in index_of:
                row[index_of[name]] = value
        lines.insert(end, "| " + " | ".join(row) + " |")

    atomic.atomic_write_text(path, "\n".join(lines))


# ── The write ───────────────────────────────────────────────────────────────


def _attempt(fn: Callable[[], Any], retries: int) -> tuple[Any, JiraWriteFailure | None]:
    """Run one idempotent call; retry transient/unknown up to ``retries``."""
    failure: JiraWriteFailure | None = None
    for attempt in range(max(0, int(retries)) + 1):
        try:
            return fn(), None
        except JiraUnavailable as exc:
            failure = as_failure(exc)
            if failure.error_class in RETRYABLE_CLASSES and attempt < int(retries):
                continue
            return None, failure
    return None, failure


def _persist_safe(persist: Callable[[], None] | None) -> bool:
    if persist is None:
        return True
    try:
        persist()
        return True
    except OSError:
        return False


def _parse_moment(value: Any) -> datetime | None:
    text = _text(value)
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _deliverables(
    *,
    jira: str = "pending",
    attach: str | None = None,
    draft: str = "pending",
    overview: str | None = None,
    git: str | None = None,
) -> dict[str, str]:
    return {
        "jira": jira,
        "attach": attach,
        "draft": draft,
        "overview": overview,
        "git": git,
    }


def _notification(
    *,
    recipient: str,
    channel: str,
    kind: str,
    task: Mapping[str, Any],
    deliverables: Mapping[str, Any],
    detail: str,
) -> dict[str, Any]:
    hours = render_hours(task.get("hours_needed")) if _valid_hours(task.get("hours_needed")) else "—"
    return {
        "recipient": recipient,
        "channel": channel,
        "kind": kind,
        "task_id": task.get("id"),
        "jira_key": (task.get("jira") or {}).get("key"),
        "deliverables": {name: value for name, value in deliverables.items() if value},
        "text": (
            f"نوشتن Jira ({kind}) برای {task.get('id')} ({hours}): {detail}. "
            "هرگز به کانال تیم."
        ),
    }


def _permission_cooldown_active(jira: Mapping[str, Any], *, now: datetime | None = None) -> bool:
    reported = _parse_moment(jira.get("permission_reported_at"))
    if reported is None:
        return False
    moment = now or datetime.now(reported.tzinfo)
    if reported.tzinfo is None:
        reported = reported.replace(tzinfo=moment.tzinfo)
    return (moment - reported).total_seconds() < PERMISSION_COOLDOWN_SECONDS


def write_agent_failure_note(
    vault: Path,
    *,
    task: Mapping[str, Any],
    failure: JiraWriteFailure,
    deliverables: Mapping[str, Any],
) -> str | None:
    """Append one permission-failure note for the daily report. Never raise."""
    try:
        moment = datetime.now().astimezone()
        path = Path(vault) / AGENT_FAILURES_ROOT / f"{moment.date().isoformat()}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        line = (
            f"- {moment.replace(microsecond=0).isoformat()} · خطای دسترسی نوشتن Jira "
            f"برای {task.get('id')} ({(task.get('jira') or {}).get('key') or 'بدون کلید'}): "
            f"{failure.reason}. تحویل‌شدنی‌ها: "
            + ", ".join(f"{name}={value}" for name, value in deliverables.items() if value)
            + ".\n"
        )
        header = (
            "# خطاهای عامل\n\n"
            "خطاهای دسترسی یا یکپارچه‌سازی که کاری را ناقص گذاشته‌اند.\n\n"
        )
        with locking.lock_for(path):
            existing = path.read_text(encoding="utf-8") if path.is_file() else header
            atomic.atomic_write_text(path, existing + line)
        return str(path)
    except OSError:
        return None


def _failure_notifications(
    vault: Path,
    *,
    metadata: Mapping[str, Any],
    task: dict[str, Any],
    status: str,
    failure: JiraWriteFailure,
    deliverables: Mapping[str, Any],
    stuck: bool,
) -> list[dict[str, Any]]:
    """Per-deliverable payloads; dedupe a repeated class, cooldown permission."""
    jira = _jira(task)
    error_class = failure.error_class
    key = f"{error_class}:{failure.reason}:{status}"
    if stuck:
        key = f"stuck:{status}"
    if error_class == PERMISSION and _permission_cooldown_active(jira):
        return []
    notified = jira.get("notified")
    if not isinstance(notified, list):
        notified = []
        jira["notified"] = notified
    if key in notified:
        return []
    notified.append(key)

    assignee = str(task.get("assignee") or metadata.get("developer") or "")
    requester = str(task.get("creator") or metadata.get("developer") or assignee)
    detail = failure.reason
    if error_class == PERMISSION:
        recipients = [
            _notification(
                recipient=requester,
                channel="dm",
                kind=f"jira_write_{status}",
                task=task,
                deliverables=deliverables,
                detail=detail,
            ),
            _notification(
                recipient="management",
                channel="management",
                kind=f"jira_write_{status}",
                task=task,
                deliverables=deliverables,
                detail=detail,
            ),
        ]
        jira["permission_reported_at"] = model.now_iso()
        write_agent_failure_note(
            Path(vault), task=task, failure=failure, deliverables=deliverables
        )
        return recipients
    recipients = [
        _notification(
            recipient="management",
            channel="management",
            kind=f"jira_write_{status}",
            task=task,
            deliverables=deliverables,
            detail=detail,
        )
    ]
    if assignee:
        recipients.append(
            _notification(
                recipient=assignee,
                channel="dm",
                kind=f"jira_write_{status}",
                task=task,
                deliverables=deliverables,
                detail=detail,
            )
        )
    return recipients


def _finish_failure(
    vault: Path,
    *,
    metadata: dict[str, Any],
    task: dict[str, Any],
    work: Work,
    failure: JiraWriteFailure,
    key: str | None,
    persist: Callable[[], None] | None,
    late: bool,
    deliverables: Mapping[str, Any],
    created: bool = False,
    adopted: bool = False,
    attached: bool = False,
    pending_action: str | None = None,
) -> TaskResult:
    """Apply one classified failure to the task, audit it, and report."""
    jira = _jira(task)
    error_class = failure.error_class
    document_key = _text(failure.document.get("key")) if isinstance(failure.document, Mapping) else None
    if not key and document_key:
        key = document_key
    if key:
        jira["key"] = key
    jira["error_class"] = error_class
    jira["last_error"] = failure.reason
    jira["last_attempt_at"] = model.now_iso()
    jira["attempts"] = int(jira.get("attempts") or 0) + 1

    was_stuck = bool(jira.get("write_stuck"))
    consecutive = int(jira.get("consecutive_failures") or 0)
    if error_class in RETRYABLE_CLASSES:
        consecutive += 1
    else:
        # Only consecutive retryable failures count toward write_stuck.
        consecutive = 0
    stuck = was_stuck or (error_class in RETRYABLE_CLASSES and consecutive >= STUCK_AFTER)
    jira["consecutive_failures"] = consecutive
    jira["write_stuck"] = stuck

    if error_class == PERMISSION:
        status, gate_reason = GATE, "permission"
    elif error_class in RETRYABLE_CLASSES:
        status, gate_reason = "failed", None
    elif error_class == PARTIAL:
        status, gate_reason = "partial", None
    elif error_class == NOT_FOUND:
        status, gate_reason = BLOCKED, "update_target_missing"
    elif error_class == CONFLICT:
        status, gate_reason = BLOCKED, (failure.reason if failure.reason in ("hard_collision", "wrong_sprint") else "conflict")
    elif error_class == VALIDATION:
        status = BLOCKED
        gate_reason = (
            "update_target_done"
            if failure.reason == "update_target_done"
            else ("validation_content" if failure.reason == "validation_content" else "validation_config")
        )
    else:
        status, gate_reason = "failed", None

    jira["write_status"] = status
    jira["gate_reason"] = gate_reason
    pending = {
        "create": "create",
        "adopt": "update",
        "update": "update",
        "post_update": "update",
        "attach": "attach",
        "verify": "verify",
        "cancel": "cancel",
    }.get(str(work.action or ""))
    jira["pending_action"] = pending_action if pending_action is not None else pending

    if work.action not in ("cancel", "cancel_vault"):
        if error_class == VALIDATION and gate_reason == "validation_content":
            task["state"] = "needs_refinement"
        else:
            task["state"] = "approved"
    task["updated_at"] = model.now_iso()
    task["updated_by"] = ACTOR

    notifications = _failure_notifications(
        vault,
        metadata=metadata,
        task=task,
        status=status,
        failure=failure,
        deliverables=deliverables,
        stuck=stuck,
    )
    action = {
        PERMISSION: "jira.write.gated",
        PARTIAL: "jira.write.partial",
        TRANSIENT: "jira.write.failed",
        UNKNOWN: "jira.write.failed",
    }.get(error_class, "jira.write.blocked")
    _audit(
        metadata,
        action=action,
        task_id=str(task.get("id")),
        payload=_payload(
            task,
            write_mode=work.action,
            jira_key=jira.get("key"),
            created=created,
            attached=attached,
            error_class=error_class,
            gate_reason=gate_reason,
            late=late,
        ),
    )
    if stuck and not was_stuck:
        _audit(
            metadata,
            action="jira.write.stuck",
            task_id=str(task.get("id")),
            payload=_payload(
                task,
                write_mode=work.action,
                jira_key=jira.get("key"),
                error_class=error_class,
                gate_reason="write_stuck",
                late=late,
            ),
        )
    _persist_safe(persist)
    return TaskResult(
        task_id=str(task.get("id")),
        developer=str(metadata.get("developer") or ""),
        action=work.action,
        status=status,
        write_status=status,
        gate_reason=gate_reason,
        jira_key=_text(jira.get("key")),
        created=created,
        adopted=adopted,
        attached=attached,
        error_class=error_class,
        stuck=stuck,
        notifications=notifications,
        deliverables=dict(deliverables),
        warnings=[
            language.failure(
                f"نوشتن `{work.action or 'write'}` در Jira انجام نشد (`{error_class}`)",
                _retry_hint(error_class),
            )
        ],
    )


def _retry_hint(error_class: str) -> str:
    if error_class == PERMISSION:
        return "دسترسی Jira تا رفع مشکل مسدود است؛ اجرای بعدی دوباره بررسی می‌کند"
    if error_class in RETRYABLE_CLASSES:
        return "تسک برای تیک بعدی در وضعیت تأییدشده می‌ماند"
    if error_class == VALIDATION:
        return "محتوا یا پیکربندی Jira را اصلاح کنید؛ خودکار دوباره تلاش نمی‌شود"
    if error_class == NOT_FOUND:
        return "هدف به‌روزرسانی وجود ندارد؛ جایگزینی ساخته نمی‌شود"
    if error_class == CONFLICT:
        return "تضاد را به ادمین بگویید؛ هیچ نوشتنی انجام نشد"
    return "فقط بخش ناموفق را دوباره تلاش کنید"


def _create_with_retry(
    transport: Any,
    *,
    vault: Path,
    sprint_name: str,
    task_id: str,
    task: dict[str, Any],
    work: Work,
    retries: int,
) -> tuple[Mapping[str, Any] | None, JiraWriteFailure | None, bool]:
    """Create once, but search the marker again before any in-run retry."""
    failure: JiraWriteFailure | None = None
    for attempt in range(max(0, int(retries)) + 1):
        try:
            document = _checked(
                transport.create_issue(
                    project_key=str(work.project),
                    summary=work.summary,
                    description=work.description or managed_block(task),
                    assignee=str(work.assignee),
                    reporter=work.reporter,
                ),
                "jira_create_issue",
                expect="key",
            )
            return document, None, False
        except JiraUnavailable as exc:
            failure = as_failure(exc)
            if failure.error_class not in RETRYABLE_CLASSES or attempt >= int(retries):
                return None, failure, False
            # A timed-out create may have succeeded: adopt the marker, never
            # blindly create a second issue.
            try:
                existing, refusal = find_marker(transport, str(work.project), task_id)
            except JiraUnavailable:
                existing, refusal = None, None
            if existing is not None and issue_key(existing):
                key = issue_key(existing)
                if not _key_collision(vault, sprint_name, str(key), task_id):
                    return existing, None, True
                return None, JiraWriteFailure(
                    "the retried create found a hard collision",
                    error_class=CONFLICT,
                    reason="hard_collision",
                ), False
            if refusal is not None:
                return None, JiraWriteFailure(
                    "the marker search refused after a failed create",
                    error_class=CONFLICT,
                    reason=refusal,
                ), False
    return None, failure, False


def _update_target(
    transport: Any, task: dict[str, Any], work: Work, key: str, retries: int
) -> tuple[Mapping[str, Any] | None, JiraWriteFailure | None]:
    def call() -> Mapping[str, Any]:
        issue = _checked(transport.get_issue(key), "jira_get_issue")
        if issue_is_done(issue):
            raise JiraWriteFailure(
                f"{key} is Done; an update target must be open",
                error_class=VALIDATION,
                reason="update_target_done",
            )
        _checked(
            transport.update_issue(
                key,
                {
                    "summary": work.summary,
                    "description": compose_description(task, issue_description(issue)),
                },
            ),
            "jira_update_issue",
        )
        return issue

    return _attempt(call, retries)


def _cancel_success(
    metadata: dict[str, Any],
    task: dict[str, Any],
    *,
    mode: str,
    persist: Callable[[], None] | None,
) -> TaskResult:
    jira = _jira(task)
    jira["write_status"] = "cancelled"
    jira["pending_action"] = None
    jira["gate_reason"] = None
    jira["cancel_mode"] = mode
    jira["last_error"] = None
    jira["error_class"] = None
    jira["attempts"] = 0
    jira["consecutive_failures"] = 0
    jira["write_stuck"] = False
    jira["notified"] = []
    task["state"] = "cancelled"
    task["updated_at"] = model.now_iso()
    task["updated_by"] = ACTOR
    _audit(
        metadata,
        action="jira.write.cancelled",
        task_id=str(task.get("id")),
        payload=_payload(task, write_mode="cancel", gate_reason=mode),
    )
    _persist_safe(persist)
    return TaskResult(
        task_id=str(task.get("id")),
        developer=str(metadata.get("developer") or ""),
        action="cancel",
        status="cancelled",
        write_status="cancelled",
        jira_key=_text(jira.get("key")),
        deliverables=_deliverables(jira="done", attach="skipped", draft="done", overview="done", git="done"),
    )


def _do_cancel(
    vault: Path,
    *,
    sprint: SprintContext,
    config: WriterConfig,
    metadata: dict[str, Any],
    task: dict[str, Any],
    work: Work,
    persist: Callable[[], None] | None,
    late: bool,
    retries: int,
    transport: Any,
) -> TaskResult:
    jira = _jira(task)
    if jira.get("write_status") == "cancelled":
        return _cancel_success(metadata, task, mode=str(jira.get("cancel_mode") or "already"), persist=persist)
    if work.action == "cancel_vault":
        return _cancel_success(metadata, task, mode="vault_only", persist=persist)

    key = str(work.key)
    issue, failure = _attempt(lambda: _checked(transport.get_issue(key), "jira_get_issue"), retries)
    if failure is not None:
        if failure.error_class == NOT_FOUND:
            return _finish_failure(
                vault,
                metadata=metadata,
                task=task,
                work=work,
                failure=JiraWriteFailure(
                    f"{key} is not found", error_class=NOT_FOUND, reason="target_not_found"
                ),
                key=key,
                persist=persist,
                late=late,
                deliverables=_deliverables(jira="failed"),
            )
        return _finish_failure(
            vault,
            metadata=metadata,
            task=task,
            work=work,
            failure=failure,
            key=key,
            persist=persist,
            late=late,
            deliverables=_deliverables(jira="failed"),
        )
    if issue_is_done(issue):
        return _cancel_success(metadata, task, mode="already", persist=persist)

    transitions, failure = _attempt(lambda: transport.get_transitions(key), retries)
    if failure is not None:
        return _finish_failure(
            vault,
            metadata=metadata,
            task=task,
            work=work,
            failure=failure,
            key=key,
            persist=persist,
            late=late,
            deliverables=_deliverables(jira="partial"),
        )
    transition = choose_cancel_transition(transitions or [], config.cancel_status)
    if transition is not None:
        transition_id = _text(transition.get("id"))
        if not transition_id:
            return _finish_failure(
                vault,
                metadata=metadata,
                task=task,
                work=work,
                failure=JiraWriteFailure(
                    "the chosen transition has no id", error_class=UNKNOWN, reason="transition_invalid"
                ),
                key=key,
                persist=persist,
                late=late,
                deliverables=_deliverables(jira="partial"),
            )
        _, failure = _attempt(
            lambda: _checked(
                transport.transition_issue(key, transition_id), "jira_transition_issue"
            ),
            retries,
        )
        if failure is not None:
            return _finish_failure(
                vault,
                metadata=metadata,
                task=task,
                work=work,
                failure=failure,
                key=key,
                persist=persist,
                late=late,
                deliverables=_deliverables(jira="partial"),
            )
        return _cancel_success(metadata, task, mode="transition", persist=persist)

    reason = str(jira.get("cancel_reason") or "cancelled by an admin").strip()
    comment = f"{CANCEL_COMMENT_PREFIX} {reason}"
    _, failure = _attempt(
        lambda: _checked(transport.add_comment(key, comment), "jira_add_comment"), retries
    )
    if failure is not None:
        return _finish_failure(
            vault,
            metadata=metadata,
            task=task,
            work=work,
            failure=failure,
            key=key,
            persist=persist,
            late=late,
            deliverables=_deliverables(jira="partial"),
        )
    return _cancel_success(metadata, task, mode="comment_only", persist=persist)


def _do_post_update(
    vault: Path,
    *,
    config: WriterConfig,
    metadata: dict[str, Any],
    task: dict[str, Any],
    work: Work,
    persist: Callable[[], None] | None,
    late: bool,
    retries: int,
    transport: Any,
) -> TaskResult:
    key = str(work.key)
    issue, failure = _update_target(transport, task, work, key, retries)
    if failure is not None:
        return _finish_failure(
            vault,
            metadata=metadata,
            task=task,
            work=work,
            failure=failure,
            key=key,
            persist=persist,
            late=late,
            deliverables=_deliverables(jira="failed"),
        )

    issue, mismatched, verify_failure = _verify_post_update(
        transport, key=key, work=work, task=task
    )
    if verify_failure is not None:
        return _finish_failure(
            vault,
            metadata=metadata,
            task=task,
            work=work,
            failure=verify_failure,
            key=key,
            persist=persist,
            late=late,
            deliverables=_deliverables(jira="partial"),
        )
    if mismatched:
        remaining = _correct(
            transport, key=key, fields=mismatched, work=work, task=task
        )
        if remaining:
            return _finish_failure(
                vault,
                metadata=metadata,
                task=task,
                work=work,
                failure=JiraWriteFailure(
                    "the post-approval read-back mismatched",
                    error_class=PARTIAL,
                    reason="read_back_mismatch",
                ),
                key=key,
                persist=persist,
                late=late,
                deliverables=_deliverables(jira="partial"),
            )
        _issue, still_wrong, verify_failure = _verify_post_update(
            transport, key=key, work=work, task=task
        )
        if verify_failure is not None or still_wrong:
            return _finish_failure(
                vault,
                metadata=metadata,
                task=task,
                work=work,
                failure=verify_failure
                or JiraWriteFailure(
                    "the corrected post-approval read-back still mismatched",
                    error_class=PARTIAL,
                    reason="read_back_mismatch",
                ),
                key=key,
                persist=persist,
                late=late,
                deliverables=_deliverables(jira="partial"),
            )

    jira = _jira(task)
    jira["write_status"] = "written"
    jira["pending_action"] = None
    jira["gate_reason"] = None
    jira["last_error"] = None
    jira["error_class"] = None
    jira["attempts"] = 0
    jira["consecutive_failures"] = 0
    jira["write_stuck"] = False
    jira["notified"] = []
    task["state"] = "written"
    task["updated_at"] = model.now_iso()
    task["updated_by"] = ACTOR
    _audit(
        metadata,
        action="jira.write.succeeded",
        task_id=str(task.get("id")),
        payload=_payload(task, write_mode="post_approval", jira_key=key, created=False, attached=False),
    )
    _persist_safe(persist)
    return TaskResult(
        task_id=str(task.get("id")),
        developer=str(metadata.get("developer") or ""),
        action="post_update",
        status="written",
        write_status="written",
        jira_key=key,
        verified=True,
        deliverables=_deliverables(jira="done", attach="skipped", draft="done", overview="done", git="done"),
    )


def write_task(
    *,
    vault: Path,
    sprint: SprintContext,
    config: WriterConfig,
    metadata: dict[str, Any],
    task: dict[str, Any],
    record: Mapping[str, Any] | None,
    transport: Any,
    dry_run: bool,
    late: bool = False,
    retries: int = 1,
    persist: Callable[[], None] | None = None,
    checkpoint_commit: bool = True,
) -> TaskResult:
    """Write one task exactly once, or explain why not."""
    task_id = str(task.get("id"))
    developer = str(metadata.get("developer") or "")

    if reset_stale_writing(task):
        _audit(
            metadata,
            action="jira.write.recovered",
            task_id=task_id,
            payload=_payload(task, write_mode="recover", gate_reason="stale_writing"),
        )
        _persist_safe(persist)

    work = preflight(
        sprint=sprint,
        config=config,
        metadata=metadata,
        task=task,
        record=record,
    )
    if not work.ok:
        result = TaskResult(
            task_id=task_id,
            developer=developer,
            action=None,
            status=work.status,
            gate_reason=work.reason,
        )
        if not dry_run:
            _apply_refusal(task, work)
            _audit(
                metadata,
                action="jira.write.gated" if work.status == GATE else "jira.write.blocked",
                task_id=task_id,
                payload=_payload(
                    task,
                    write_mode="write",
                    gate_reason=work.reason,
                    late=late,
                ),
            )
            _persist_safe(persist)
        return result

    if dry_run:
        return _dry_run(
            transport=transport,
            config=config,
            sprint=sprint,
            task=task,
            work=work,
            developer=developer,
            late=late,
        )

    if work.action in ("update", "adopt", "attach", "verify", "post_update") and work.key:
        if _key_collision(vault, sprint.name, str(work.key), task_id):
            return _finish_gate(
                metadata, task, work, "hard_collision", str(work.key), persist, late
            )

    _audit(
        metadata,
        action="jira.write.started",
        task_id=task_id,
        payload=_payload(
            task,
            write_mode=work.action,
            created=work.action == "create",
            late=late,
        ),
    )
    _persist_safe(persist)

    created = False
    adopted = False
    key = work.key

    if work.action == "cancel":
        return _do_cancel(
            vault,
            sprint=sprint,
            config=config,
            metadata=metadata,
            task=task,
            work=work,
            persist=persist,
            late=late,
            retries=retries,
            transport=transport,
        )
    if work.action == "cancel_vault":
        return _do_cancel(
            vault,
            sprint=sprint,
            config=config,
            metadata=metadata,
            task=task,
            work=work,
            persist=persist,
            late=late,
            retries=retries,
            transport=transport,
        )
    if work.action == "post_update":
        return _do_post_update(
            vault,
            config=config,
            metadata=metadata,
            task=task,
            work=work,
            persist=persist,
            late=late,
            retries=retries,
            transport=transport,
        )

    # 0. The target Jira sprint must exist before the first write. An orphan
    #    issue is worse than a gated task, so this check precedes the create.
    if work.attach:
        state, reason = _sprint_state(transport, config, str(sprint.jira_sprint_id))
        if state != "present":
            return _finish_gate(
                metadata, task, work, reason or "sprint_unverified", "-", persist, late
            )

    # 1. Resolve the key: marker search before a create, never a blind retry.
    if work.action in ("create", "adopt"):
        try:
            existing, refusal = find_marker(transport, str(work.project), task_id)
        except JiraUnavailable as exc:
            failure = as_failure(exc)
            if failure.error_class in (PERMISSION, VALIDATION):
                return _finish_failure(
                    vault,
                    metadata=metadata,
                    task=task,
                    work=work,
                    failure=failure,
                    key=None,
                    persist=persist,
                    late=late,
                    deliverables=_deliverables(),
                )
            return _finish_gate(
                metadata, task, work, "search_unavailable", "-", persist, late
            )
        if refusal is not None:
            return _finish_gate(metadata, task, work, refusal, "-", persist, late)
        if existing is not None:
            key = issue_key(existing)
            adopted = True
            if not key:
                return _finish_gate(
                    metadata, task, work, "conflict", "-", persist, late
                )
            collision = _key_collision(vault, sprint.name, key, task_id)
            if collision:
                return _finish_gate(
                    metadata, task, work, "hard_collision", "-", persist, late
                )
            jira = _jira(task)
            jira["key"] = key
            jira["write_status"] = "writing"
            task["state"] = "writing"
            _persist_safe(persist)
            _, failure = _attempt(
                lambda: _checked(
                    transport.update_issue(
                        key,
                        {
                            "summary": work.summary,
                            "description": compose_description(
                                task, issue_description(existing)
                            ),
                        },
                    ),
                    "jira_update_issue",
                ),
                retries,
            )
            if failure is not None:
                return _finish_failure(
                    vault,
                    metadata=metadata,
                    task=task,
                    work=work,
                    failure=failure,
                    key=key,
                    persist=persist,
                    late=late,
                    deliverables=_deliverables(jira="failed"),
                    adopted=True,
                )
        elif work.action == "adopt":
            # A key without a marker is an update target, never a new issue.
            collision = _key_collision(vault, sprint.name, str(key), task_id)
            if collision:
                return _finish_gate(
                    metadata, task, work, "hard_collision", "-", persist, late
                )
            issue, failure = _update_target(transport, task, work, str(key), retries)
            if failure is not None:
                return _finish_failure(
                    vault,
                    metadata=metadata,
                    task=task,
                    work=work,
                    failure=failure,
                    key=str(key),
                    persist=persist,
                    late=late,
                    deliverables=_deliverables(jira="failed"),
                )
        else:
            created = True
            document, failure, adopted_by_marker = _create_with_retry(
                transport,
                vault=vault,
                sprint_name=sprint.name,
                task_id=task_id,
                task=task,
                work=work,
                retries=retries,
            )
            if failure is not None:
                return _finish_failure(
                    vault,
                    metadata=metadata,
                    task=task,
                    work=work,
                    failure=failure,
                    key=key,
                    persist=persist,
                    late=late,
                    deliverables=_deliverables(jira="failed"),
                    created=True,
                )
            if document is None:
                return _finish_failure(
                    vault,
                    metadata=metadata,
                    task=task,
                    work=work,
                    failure=JiraWriteFailure(
                        "the create returned no issue",
                        error_class=UNKNOWN,
                        reason="missing_key",
                    ),
                    key=key,
                    persist=persist,
                    late=late,
                    deliverables=_deliverables(jira="failed"),
                    created=True,
                )
            key = issue_key(document)
            adopted = adopted_by_marker
            created = not adopted
            if not key:
                return _finish_failure(
                    vault,
                    metadata=metadata,
                    task=task,
                    work=work,
                    failure=JiraWriteFailure(
                        "the create returned no issue key",
                        error_class=UNKNOWN,
                        reason="missing_key",
                    ),
                    key=key,
                    persist=persist,
                    late=late,
                    deliverables=_deliverables(jira="failed"),
                    created=created,
                    adopted=adopted,
                )
            jira = _jira(task)
            jira["key"] = key
            jira["write_status"] = "writing"
            task["state"] = "writing"
            # The key is recorded before the attach call so a crash cannot
            # produce a second issue.
            _persist_safe(persist)

    if work.action == "update":
        issue, failure = _update_target(transport, task, work, str(key), retries)
        if failure is not None:
            return _finish_failure(
                vault,
                metadata=metadata,
                task=task,
                work=work,
                failure=failure,
                key=key,
                persist=persist,
                late=late,
                deliverables=_deliverables(jira="failed"),
            )

    # 2. Attach only to the target sprint; the sprint already exists.
    attached = False
    if work.attach:
        outcome, failure = _attempt(
            lambda: _attach(transport, key=str(key), sprint_id=str(sprint.jira_sprint_id)),
            retries,
        )
        if failure is not None:
            # An attach failure is a partial write: the issue exists, only the
            # sprint attachment is missing. Permission still stops the endpoint.
            if failure.error_class != PERMISSION:
                failure = JiraWriteFailure(
                    str(failure.message),
                    error_class=PARTIAL,
                    reason="attach_failed",
                )
            if created or adopted:
                _apply_partial_attach(task, str(key))
            return _finish_failure(
                vault,
                metadata=metadata,
                task=task,
                work=work,
                failure=failure,
                key=str(key),
                persist=persist,
                late=late,
                deliverables=_deliverables(jira="done", attach="failed", draft="done"),
                created=created,
                adopted=adopted,
                attached=False,
                pending_action="attach",
            )
        if outcome == "wrong_sprint":
            if created or adopted:
                _apply_partial_attach(task, str(key))
            try:
                current = _checked(transport.get_issue(str(key)), "jira_get_issue")
                _jira(task)["sprint_id"] = issue_sprint_id(current)
            except JiraUnavailable:
                pass
            return _finish_gate(
                metadata, task, work, "wrong_sprint", str(key), persist, late
            )
        attached = outcome is None

    # 3. Read back and correct only a mismatched field.
    issue, mismatched, verify_failure = _verify(
        transport, key=str(key), work=work, task=task, created=created
    )
    if verify_failure is not None:
        if verify_failure.error_class == CONFLICT:
            return _finish_gate(metadata, task, work, "conflict", str(key), persist, late)
        if verify_failure.error_class == PERMISSION:
            return _finish_failure(
                vault,
                metadata=metadata,
                task=task,
                work=work,
                failure=verify_failure,
                key=str(key),
                persist=persist,
                late=late,
                deliverables=_deliverables(jira="partial", attach="done" if attached else None, draft="done"),
                created=created,
                adopted=adopted,
                attached=attached,
            )
        _apply_verification_pending(task, str(key))
        _audit(
            metadata,
            action="jira.write.partial",
            task_id=task_id,
            payload=_payload(
                task,
                write_mode="verify",
                jira_key=key,
                created=created,
                attached=attached,
                error_class=TRANSIENT,
                late=late,
            ),
        )
        _persist_safe(persist)
        deliverables = _deliverables(
            jira="done",
            attach="done" if attached else ("skipped" if not work.attach else "pending"),
            draft="done",
        )
        notifications = _failure_notifications(
            vault,
            metadata=metadata,
            task=task,
            status="partial",
            failure=JiraWriteFailure(
                "the read-back was unavailable",
                error_class=TRANSIENT,
                reason="read_back_unavailable",
            ),
            deliverables=deliverables,
            stuck=False,
        )
        return TaskResult(
            task_id=task_id,
            developer=developer,
            action=work.action,
            status="verification_pending",
            write_status="verification_pending",
            jira_key=str(key),
            created=created,
            adopted=adopted,
            attached=attached,
            error_class=TRANSIENT,
            notifications=notifications,
            deliverables=deliverables,
            warnings=["خواندن دوباره Jira ممکن نشد؛ بررسی در اجرای بعدی انجام می‌شود"],
        )

    if mismatched:
        remaining = _correct(
            transport, key=str(key), fields=mismatched, work=work, task=task
        )
        if remaining:
            jira = _jira(task)
            jira["key"] = str(key)
            jira["write_status"] = "partial"
            jira["pending_action"] = "verify"
            jira["last_error"] = "read_back_mismatch"
            jira["error_class"] = PARTIAL
            jira["attempts"] = int(jira.get("attempts") or 0) + 1
            task["state"] = "approved"
            _audit(
                metadata,
                action="jira.write.partial",
                task_id=task_id,
                payload=_payload(
                    task,
                    write_mode="verify",
                    jira_key=key,
                    created=created,
                    attached=attached,
                    error_class=PARTIAL,
                    late=late,
                ),
            )
            _persist_safe(persist)
            deliverables = _deliverables(
                jira="done",
                attach="done" if attached else ("skipped" if not work.attach else "pending"),
                draft="done",
            )
            return TaskResult(
                task_id=task_id,
                developer=developer,
                action=work.action,
                status="partial",
                write_status="partial",
                jira_key=str(key),
                created=created,
                adopted=adopted,
                attached=attached,
                error_class=PARTIAL,
                notifications=_failure_notifications(
                    vault,
                    metadata=metadata,
                    task=task,
                    status="partial",
                    failure=JiraWriteFailure(
                        "the read-back mismatched and could not be corrected",
                        error_class=PARTIAL,
                        reason="read_back_mismatch",
                    ),
                    deliverables=deliverables,
                    stuck=False,
                ),
                deliverables=deliverables,
                warnings=[
                    "خواندن دوباره Jira با مقدار نوشته‌شده نمی‌خواند و اصلاح نشد: "
                    + ", ".join(remaining)
                ],
            )
        # A corrected field still needs one confirming read.
        issue, mismatched, verify_failure = _verify(
            transport, key=str(key), work=work, task=task, created=created
        )
        if verify_failure is not None or mismatched:
            _apply_verification_pending(task, str(key))
            _persist_safe(persist)
            deliverables = _deliverables(
                jira="done",
                attach="done" if attached else ("skipped" if not work.attach else "pending"),
                draft="done",
            )
            return TaskResult(
                task_id=task_id,
                developer=developer,
                action=work.action,
                status="verification_pending",
                write_status="verification_pending",
                jira_key=str(key),
                created=created,
                adopted=adopted,
                attached=attached,
                error_class=TRANSIENT,
                deliverables=deliverables,
            )

    # 4. Success. Jira is the source of truth; the vault follows.
    previous_error = _text(_jira(task).get("error_class"))
    _apply_written(
        task, key=str(key), sprint_id=str(sprint.jira_sprint_id), work=work
    )
    jira = _jira(task)
    jira["overview_sync"] = "done"
    jira["vault_sync"] = "done"
    jira["draft_sync"] = "done"
    _audit(
        metadata,
        action="jira.write.succeeded",
        task_id=task_id,
        payload=_payload(
            task,
            write_mode=work.action,
            jira_key=key,
            sprint_id=sprint.jira_sprint_id,
            created=created,
            attached=attached,
            late=late,
        ),
    )
    warnings: list[str] = []
    draft_saved = _persist_safe(persist)
    deliverables = _deliverables(
        jira="done",
        attach="done" if attached else ("skipped" if not work.attach else "pending"),
        draft="done" if draft_saved else "failed",
        overview="done",
        git="done",
    )
    if previous_error:
        _audit(
            metadata,
            action="jira.write.recovered",
            task_id=task_id,
            payload=_payload(task, write_mode=work.action, jira_key=key, error_class=previous_error),
        )
        jira["notified"] = []
        notifications = [
            _notification(
                recipient="management",
                channel="management",
                kind="jira_write_recovered",
                task=task,
                deliverables=deliverables,
                detail="خطای قبلی برطرف شد",
            )
        ]
    else:
        notifications = []
    if not draft_saved:
        jira["draft_sync"] = "failed"
        warnings.append(
            "نوشتن در Jira انجام شد اما پیش‌نویس ذخیره نشد؛ اجرای بعدی با نشانگر بازیابی می‌کند"
        )

    try:
        update_overview(vault, sprint_name=sprint.name, task=task, key=str(key))
    except OSError:
        jira["overview_sync"] = "pending"
        deliverables["overview"] = "pending"
        warnings.append("نوشتن در Jira انجام شد اما به‌روزرسانی نمای کلی اسپرینت انجام نشد")
        _persist_safe(persist)
        notifications.extend(
            _failure_notifications(
                vault,
                metadata=metadata,
                task=task,
                status="partial",
                failure=JiraWriteFailure(
                    "the overview update failed",
                    error_class=PARTIAL,
                    reason="overview_failed",
                ),
                deliverables=deliverables,
                stuck=False,
            )
        )

    commit_warnings = (
        checkpoint.checkpoint(
            vault,
            developer=developer,
            sprint=sprint.name,
            event="task written",
        )
        if checkpoint_commit
        else []
    )
    if any(
        marker in warning
        for warning in commit_warnings
        for marker in ("failed", "timed out")
    ):
        jira["vault_sync"] = "pending"
        deliverables["git"] = "pending"
        warnings.extend(commit_warnings)
        _persist_safe(persist)
        notifications.extend(
            _failure_notifications(
                vault,
                metadata=metadata,
                task=task,
                status="partial",
                failure=JiraWriteFailure(
                    "the git checkpoint failed",
                    error_class=PARTIAL,
                    reason="git_failed",
                ),
                deliverables=deliverables,
                stuck=False,
            )
        )

    return TaskResult(
        task_id=task_id,
        developer=developer,
        action=work.action,
        status="partial" if not draft_saved else "written",
        write_status="partial" if not draft_saved else "written",
        jira_key=str(key),
        sprint_id=str(sprint.jira_sprint_id),
        created=created,
        adopted=adopted,
        attached=attached or not work.attach,
        verified=True,
        notifications=notifications,
        deliverables=deliverables,
        warnings=warnings,
    )


def _key_collision(vault: Path, sprint_name: str, key: str, task_id: str) -> bool:
    try:
        references = dedup_engine.key_references(Path(vault), sprint_name)
    except Exception:
        return False
    for reference in references.get(key) or []:
        if str(reference.get("task_id")) != task_id:
            return True
    return False


def _finish_gate(
    metadata: dict[str, Any],
    task: dict[str, Any],
    work: Work,
    reason: str,
    key: str,
    persist: Callable[[], None] | None,
    late: bool,
) -> TaskResult:
    jira = _jira(task)
    if key and key != "-":
        jira["key"] = key
    status = GATE if reason in (
        "search_unavailable",
        "sprint_missing",
        "sprint_closed",
        "sprint_unverified",
        "wrong_sprint",
        "attach_failed",
    ) else BLOCKED
    jira["write_status"] = status
    jira["gate_reason"] = reason
    jira["last_error"] = reason
    jira["attempts"] = int(jira.get("attempts") or 0) + 1
    _audit(
        metadata,
        action="jira.write.gated" if status == GATE else "jira.write.blocked",
        task_id=str(task.get("id")),
        payload=_payload(
            task,
            write_mode=work.action,
            jira_key=jira.get("key"),
            created=False,
            attached=False,
            gate_reason=reason,
            late=late,
        ),
    )
    if persist is not None:
        persist()
    return TaskResult(
        task_id=str(task.get("id")),
        developer=str(metadata.get("developer") or ""),
        action=work.action,
        status=status,
        write_status=status,
        gate_reason=reason,
        jira_key=_text(jira.get("key")),
    )


def _dry_run(
    *,
    transport: Any,
    config: WriterConfig,
    sprint: SprintContext,
    task: Mapping[str, Any],
    work: Work,
    developer: str,
    late: bool,
) -> TaskResult:
    """Reads, preflight, marker search, and the planned calls; writes nothing."""
    calls: list[dict[str, Any]] = []
    result = TaskResult(
        task_id=str(task.get("id")),
        developer=developer,
        action=work.action,
        status="dry_run",
        write_status=None,
        gate_reason=None,
        jira_key=work.key,
    )
    if work.action in ("create", "adopt"):
        try:
            existing, refusal = find_marker(transport, str(work.project), str(task.get("id")))
        except JiraUnavailable:
            result.status = GATE
            result.gate_reason = "search_unavailable"
            return result
        if refusal is not None:
            result.status = BLOCKED if refusal != "search_unavailable" else GATE
            result.gate_reason = refusal
            return result
        if existing is not None:
            result.adopted = True
            result.jira_key = issue_key(existing)
            calls.append({"call": "jira_update_issue", "issue_key": result.jira_key})
        elif work.action == "adopt":
            calls.append({"call": "jira_update_issue", "issue_key": work.key})
        else:
            calls.append(
                {
                    "call": "jira_create_issue",
                    "project_key": work.project,
                    "issue_type": "Task",
                    "summary": work.summary,
                    "assignee": work.assignee,
                    "reporter": work.reporter,
                    "reporter_source": work.reporter_source,
                    "description_chars": len(work.description or ""),
                }
            )
    elif work.action == "update":
        calls.append({"call": "jira_update_issue", "issue_key": work.key})
    elif work.action == "post_update":
        calls.append(
            {
                "call": "jira_update_issue",
                "issue_key": work.key,
                "fields": ["summary", "description"],
            }
        )
    elif work.action in ("cancel", "cancel_vault"):
        if work.key:
            calls.append({"call": "jira_get_transitions", "issue_key": work.key})
            calls.append(
                {"call": "jira_transition_issue_or_comment", "issue_key": work.key}
            )
        else:
            calls.append({"call": "vault_cancel", "task_id": task.get("id")})

    if work.attach:
        state, reason = _sprint_state(transport, config, str(sprint.jira_sprint_id))
        if state != "present":
            result.status = GATE
            result.gate_reason = reason or "sprint_unverified"
            return result
        calls.append(
            {
                "call": "jira_add_issues_to_sprint",
                "sprint_id": sprint.jira_sprint_id,
                "issue_keys": [result.jira_key or "created-key"],
            }
        )
    calls.append({"call": "jira_get_issue", "issue_key": result.jira_key or "created-key"})
    result.planned_calls = calls
    result.verified = True
    return result


__all__ = (
    "ACTOR",
    "BLOCKED",
    "DESCRIPTION_LIMIT",
    "FixtureWriteTransport",
    "GATE",
    "MARKER_PREFIX",
    "READY",
    "marker_line",
    "SprintContext",
    "TaskResult",
    "Work",
    "WriterConfig",
    "WriterError",
    "block_present",
    "compose_description",
    "description_fits",
    "find_marker",
    "load_config",
    "managed_block",
    "marker_jql",
    "marker_of",
    "preflight",
    "render_hours",
    "reset_stale_writing",
    "sprint_context",
    "transport_for",
    "update_overview",
    "verify_consent",
    "write_task",
    "writing_stale",
)
