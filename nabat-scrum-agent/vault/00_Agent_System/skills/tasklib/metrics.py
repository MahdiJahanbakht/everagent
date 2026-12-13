"""The private per-developer metrics log, its self-view, and sync.

One canonical YAML file per Mattermost username lives at
``02_Daily_Reports/team-metrics/<username>.yaml``. It is semantically
append-only: the helper rewrites the file atomically under
``02_Daily_Reports/team-metrics/.locks/<username>.lock`` and a duplicate
``event_id`` is a silent no-op.

Every event has exactly the D14 envelope:

``schema_version, event_id, event, at, sprint, sprint_number, subject, actor,
actor_role, task_id, pair_id, payload``.

``at`` is the time the workflow transition happened, never the append time.
``event_id`` is ``<sprint>:<subject-or-team>:<event>:<occurrence-key>``.

No free text ever enters the log: no titles, notes, blocker reasons, detail
strings, or raw error messages. Payloads are enums, integers, booleans, ISO
timestamps, or lists of ids.

A metrics append never rolls back a transition. The Draft (or carry record or
notification ledger) is already committed and its audit is the replay source;
``metrics sync`` re-derives the same deterministic event and appends it once.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

import frontmatter
import yaml

from . import atomic, config_schema, configfile, identity, language, locking, rbac
from .errors import TaskError
from .transports import gitlab as gitlab_transport

SCHEMA_VERSION = 1
TEMPLATE_VERSION = 1
TEMPLATE_RELATIVE = "99_Templates/team-metrics-template.md"

ROOT_RELATIVE = "02_Daily_Reports/team-metrics"
LOCK_RELATIVE = "02_Daily_Reports/team-metrics/.locks"
QUEUE_RELATIVE = "02_Daily_Reports/team-metrics/.sync-queue"
SPRINT_ROOT = "01_Sprints"
TEAM_SENTINEL = "team"
SNAPSHOT_FILENAME = "metrics-snapshot.yaml"
AGENT_NAME = "nabat-scrum-agent"
DAILY_WINDOW_HOURS = 48

LOG_FIELDS = (
    "schema_version",
    "template_version",
    "developer",
    "display_name",
    "aliases",
    "created_at",
    "updated_at",
    "events",
    # The append-only per-person series, one point per closed sprint. Optional
    # on read: a log written before the deploy has no section and gains it on
    # the next write. `prune` never filters it, so the ladder's data outlives
    # the 12-sprint event retention.
    "series",
)

# Fields a log written before the deploy does not carry yet. The strict
# verifier accepts an absent section; the next write adds it. This is the
# slice contract's "new fields are optional on read", not a template bump.
OPTIONAL_LOG_FIELDS = ("series",)

# One series point: enum-only counts and sums, no ratio. The id is
# deterministic (``<sprint>:<developer>:<sprint_number>``), so a re-run is a
# silent no-op.
SERIES_FIELDS = (
    "point_id",
    "sprint",
    "sprint_number",
    "closed_at",
    "tasks_planned",
    "tasks_done",
    "committed_hours",
    "delivered_hours",
    "merged_mrs",
    "self_decisions",
    "refusals",
)
SERIES_NULLABLE = ("tasks_done", "delivered_hours", "merged_mrs")
_RATIO_KEY = re.compile(r"(pct|percent|ratio|average|avg|utilization|rate|trend)$")
EVENT_FIELDS = (
    "schema_version",
    "event_id",
    "event",
    "at",
    "sprint",
    "sprint_number",
    "subject",
    "actor",
    "actor_role",
    "task_id",
    "pair_id",
    "payload",
)
ACTOR_ROLES = ("developer", "peer", "manager", "agent", "scheduler", "system")

# ── Event catalogue (D14 families) ──────────────────────────────────────────

SPRINT_EVENTS = (
    "sprint.started",
    "sprint.closed",
    "sprint.planned",
    "sprint.capacity_computed",
    "sprint.capacity_stale",
)
INTAKE_EVENTS = (
    "intake.started",
    "intake.submitted",
    "intake.answered",
    "intake.reasked",
    "intake.proposal_saved",
    "intake.parked",
    "intake.attempt_failed",
    "intake.resumed",
    "intake.capacity_computed",
    "intake.capacity_declared",
    "intake.capacity_undeclared",
    "intake.overload_consented",
    "intake.reminder",
)
REVIEW_EVENTS = (
    "review.opened",
    "review.adhoc_opened",
    "review.accepted",
    "review.sent_back",
    "review.edited",
    "review.expired",
    "review.exempted",
    "review.overload_required",
)
TASK_EVENTS = (
    "task.added",
    "task.approved",
    "task.declined",
    "task.ready",
    "task.edited",
    "task.cancelled",
    "task.change_requested",
    "task.assignee_confirmed",
    "task.deferred",
    "task.gated",
    "task.carried_in",
    "task.seeded",
    "task.post_approval_edit",
    "task.post_approval_cancel",
    "task.dedup_searched",
    "task.dedup_resolved",
    "task.dedup_escalated",
    "task.dedup_decided",
    "task.done",
)
PEER_EVENTS = (
    "peer.created",
    "peer.accepted",
    "peer.countered",
    "peer.declined",
    "peer.cancelled",
    "peer.withdrawn",
    "peer.question",
    "peer.extended",
    "peer.send_failed",
    "peer.escalated",
    "peer.overridden",
    "peer.expired",
)
ADHOC_EVENTS = (
    "adhoc.created",
    "adhoc.approved",
    "adhoc.sent_back",
    "adhoc.cancelled",
)
CARRY_EVENTS = (
    "carry.review_opened",
    "carry.review_skipped",
    "carry.review_missed",
    "carry.proposal_supplied",
    "carry.clarification_received",
    "carry.decided",
    "carry.late_edit",
    "carry.import_deferred",
    "carry.applied",
    "carry.imported",
    "carry.dm_sent",
)
JIRA_EVENTS = (
    "jira.write.started",
    "jira.write.succeeded",
    "jira.write.failed",
    "jira.write.partial",
    "jira.write.stuck",
    "jira.write.gated",
    "jira.write.blocked",
    "jira.write.cancelled",
    "jira.write.recovered",
    "jira.write.permission_denied",
)
NOTIFY_EVENTS = (
    "notify.pending",
    "notify.sent",
    "notify.failed",
    "notify.skipped",
)
FAULT_EVENTS = (
    # #40 owns detection, proposal, consent, and emission. #38 only knows the
    # recorded/corrected/retracted names so the self-view can render them.
    "fault.recorded",
    "fault.corrected",
    "fault.retracted",
)
SYSTEM_EVENTS = (
    "system.metrics_append_failed",
    "system.metrics_sync_failed",
    "system.metrics_sync_recovered",
    "system.feature_mode",
)
METRICS_EVENTS = (
    "metrics.synced",
    "metrics.pruned",
    "metrics.snapshot_written",
)

CATALOGUE = frozenset(
    SPRINT_EVENTS
    + INTAKE_EVENTS
    + REVIEW_EVENTS
    + TASK_EVENTS
    + PEER_EVENTS
    + ADHOC_EVENTS
    + CARRY_EVENTS
    + JIRA_EVENTS
    + NOTIFY_EVENTS
    + FAULT_EVENTS
    + SYSTEM_EVENTS
    + METRICS_EVENTS
)

# Audit action -> catalogue event. The audit is the replay source; an action
# that is not a workflow transition (template plumbing) is deliberately absent
# so it never reaches a private log.
AUDIT_EVENTS: dict[str, str] = {
    "intake.started": "intake.started",
    "intake.submitted": "intake.submitted",
    "intake.answered": "intake.answered",
    "intake.reasked": "intake.reasked",
    "intake.proposal_saved": "intake.proposal_saved",
    "intake.parked": "intake.parked",
    "intake.attempt_failed": "intake.attempt_failed",
    "intake.resumed": "intake.resumed",
    "capacity.computed": "intake.capacity_computed",
    "capacity.declared": "intake.capacity_declared",
    "capacity.undeclared": "intake.capacity_undeclared",
    "capacity.overload_consented": "intake.overload_consented",
    "intake_reminder": "intake.reminder",
    "review.batch_opened": "review.opened",
    "review.opened": "review.opened",
    "review.adhoc_opened": "review.adhoc_opened",
    "review.accepted": "review.accepted",
    "review.accepted_all": "review.accepted",
    "review.sent_back": "review.sent_back",
    "review.edited": "review.edited",
    "review.expired": "review.expired",
    "review.exempted": "review.exempted",
    "task.added": "task.added",
    "task.approved": "task.approved",
    "task.declined": "task.declined",
    "task.ready": "task.ready",
    "task.edited": "task.edited",
    "task.cancelled": "task.cancelled",
    "task.change_requested": "task.change_requested",
    "task.assignee_confirmed": "task.assignee_confirmed",
    "task.deferred": "task.deferred",
    "task.gated": "task.gated",
    "task.carried_in": "task.carried_in",
    "task.seeded": "task.seeded",
    "task.post_approval_edit": "task.post_approval_edit",
    "task.post_approval_cancel": "task.post_approval_cancel",
    "dedup.searched": "task.dedup_searched",
    "dedup.resolved": "task.dedup_resolved",
    "dedup.escalated": "task.dedup_escalated",
    "dedup.decided": "task.dedup_decided",
    "request.created": "peer.created",
    "request.accepted": "peer.accepted",
    "request.counter_accepted": "peer.accepted",
    "request.countered": "peer.countered",
    "request.declined": "peer.declined",
    "request.withdrawn": "peer.withdrawn",
    "request.cancelled": "peer.cancelled",
    "request.escalated": "peer.escalated",
    "request.overridden": "peer.overridden",
    "request.extended": "peer.extended",
    "request.question": "peer.question",
    "request.send_failed": "peer.send_failed",
    "peer.accepted": "peer.accepted",
    "peer.overridden": "peer.overridden",
    "adhoc.requested": "adhoc.created",
    "carry.review_opened": "carry.review_opened",
    "carry.review_skipped": "carry.review_skipped",
    "carry.review_missed": "carry.review_missed",
    "carry.proposal_supplied": "carry.proposal_supplied",
    "carry.clarification_received": "carry.clarification_received",
    "carry.decided": "carry.decided",
    "carry.late_edit": "carry.late_edit",
    "carry.import_deferred": "carry.import_deferred",
    "carry.dm_sent": "carry.dm_sent",
    "jira.write.started": "jira.write.started",
    "jira.write.succeeded": "jira.write.succeeded",
    "jira.write.failed": "jira.write.failed",
    "jira.write.partial": "jira.write.partial",
    "jira.write.stuck": "jira.write.stuck",
    "jira.write.gated": "jira.write.gated",
    "jira.write.blocked": "jira.write.blocked",
    "jira.write.cancelled": "jira.write.cancelled",
    "jira.write.recovered": "jira.write.recovered",
    "jira.write.permission_denied": "jira.write.permission_denied",
    "feature.mode": "system.feature_mode",
    "metrics.append_failed": "system.metrics_append_failed",
}

FORBIDDEN_PAYLOAD_KEYS = frozenset(
    {
        "detail",
        "title",
        "note",
        "notes",
        "text",
        "message",
        "error",
        "last_error",
        "reason",
        "blocked_reason",
        "scope_note",
        "progress_note",
        "summary",
        "verbatim",
        "verbatim_reply",
        "body",
        "question",
    }
)

_ID_OR_ENUM = re.compile(r"^[A-Za-z0-9_.:/+@-]{1,120}$")
_TASK_ID = re.compile(r"^[A-Za-z0-9_.-]+-T\d+$")
_REQUEST_ID = re.compile(r"([A-Za-z0-9_.-]+-R\d+)")
_REVIEW_ID = re.compile(r"([A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+:R\d+)")
_SPRINT_NUMBER = re.compile(r"(\d+)\s*$")


class MetricsError(TaskError):
    """A handled metrics failure carrying a manifest code."""

    code = "METRICS_LOG_INVALID"
    reader = "operator"


def _operator(problem: str) -> str:
    """Frame an exact English operator diagnostic for the person who saw it."""
    return language.failure(
        problem,
        "این خطا را به مدیر سیستم بگویید تا داده‌های متریک را بررسی و اصلاح کند",
        reader="operator",
    )


# ── Paths and identity ──────────────────────────────────────────────────────


def normalize_user(value: Any) -> str:
    return rbac.normalize(None if value is None else str(value))


def _safe_user(value: Any) -> str:
    candidate = normalize_user(value)
    if (
        not candidate
        or candidate in (".", "..")
        or "/" in candidate
        or "\\" in candidate
        or candidate.startswith(".")
    ):
        raise MetricsError(
            _operator("a metrics subject must be one Mattermost username"),
            code="METRICS_INVALID",
            details={"subject": candidate or None},
        )
    return candidate


def root_path(vault: Path) -> Path:
    return Path(vault) / ROOT_RELATIVE


def log_path(vault: Path, username: str) -> Path:
    return root_path(vault) / f"{_safe_user(username)}.yaml"


def lock_path(vault: Path, username: str) -> Path:
    return Path(vault) / LOCK_RELATIVE / f"{_safe_user(username)}.lock"


def queue_path(vault: Path, username: str) -> Path:
    return Path(vault) / QUEUE_RELATIVE / f"{_safe_user(username)}.json"


def _now() -> str:
    from . import model

    return model.now_iso()


# ── Validation ──────────────────────────────────────────────────────────────


def _valid_value(value: Any) -> bool:
    if value is None or isinstance(value, (bool, int, float)):
        return not isinstance(value, float) or value == value  # reject NaN
    if isinstance(value, str):
        return bool(_ID_OR_ENUM.fullmatch(value))
    if isinstance(value, (list, tuple)):
        return all(_valid_value(item) for item in value)
    return False


def validate_payload(payload: Any) -> dict[str, Any]:
    if payload is None:
        return {}
    if not isinstance(payload, Mapping):
        raise MetricsError(
            _operator("a metrics payload must be a mapping of enums, numbers, booleans, "
            "timestamps, or id lists"),
            code="METRICS_INVALID",
        )
    result: dict[str, Any] = {}
    for key, value in payload.items():
        name = str(key)
        if name in FORBIDDEN_PAYLOAD_KEYS:
            raise MetricsError(
                _operator(f"the metrics payload field {name!r} would carry free text"),
                code="METRICS_INVALID",
                details={"field": name},
            )
        if not _valid_value(value):
            raise MetricsError(
                _operator(
                    f"the metrics payload value for {name!r} is not an enum, number, "
                    "boolean, timestamp, or list of ids"
                ),
                code="METRICS_INVALID",
                details={"field": name},
            )
        result[name] = value
    return result


def validate_event(event: Mapping[str, Any]) -> dict[str, Any]:
    if list(event) != list(EVENT_FIELDS):
        raise MetricsError(
            _operator("a metrics event must carry exactly the D14 envelope fields"),
            code="METRICS_INVALID",
            details={"fields": list(event), "expected": list(EVENT_FIELDS)},
        )
    name = str(event.get("event") or "")
    if name not in CATALOGUE:
        raise MetricsError(
            _operator(f"{name!r} is not in the metrics event catalogue"),
            code="METRICS_INVALID",
            details={"event": name},
        )
    role = str(event.get("actor_role") or "")
    if role not in ACTOR_ROLES:
        raise MetricsError(
            _operator(f"{role!r} is not a metrics actor role"),
            code="METRICS_INVALID",
            details={"actor_role": role},
        )
    for field in ("sprint", "subject", "actor", "event_id", "at"):
        value = event.get(field)
        if not isinstance(value, str) or not value.strip():
            raise MetricsError(
                _operator(f"a metrics event needs a non-empty {field}"),
                code="METRICS_INVALID",
                details={"field": field},
            )
    if not isinstance(event.get("sprint_number"), int) or isinstance(
        event.get("sprint_number"), bool
    ):
        raise MetricsError(
            _operator("a metrics event needs an integer sprint_number"),
            code="METRICS_INVALID",
            details={"sprint_number": event.get("sprint_number")},
        )
    try:
        datetime.fromisoformat(str(event["at"]).replace("Z", "+00:00"))
    except ValueError as exc:
        raise MetricsError(
            _operator("a metrics event needs an ISO timestamp in at"),
            code="METRICS_INVALID",
            details={"at": event.get("at")},
        ) from exc
    for field in ("task_id", "pair_id"):
        value = event.get(field)
        if value is not None and (not isinstance(value, str) or not _valid_value(value)):
            raise MetricsError(
                _operator(f"a metrics event needs an id or null in {field}"),
                code="METRICS_INVALID",
                details={"field": field},
            )
    prefix = f"{event['sprint']}:{event['subject']}:{name}:"
    if not str(event["event_id"]).startswith(prefix) or str(event["event_id"]) == prefix:
        raise MetricsError(
            _operator("event_id must be <sprint>:<subject>:<event>:<occurrence-key>"),
            code="METRICS_INVALID",
            details={"event_id": event.get("event_id"), "prefix": prefix},
        )
    validate_payload(event.get("payload"))
    return dict(event)


def make_event(
    *,
    event: str,
    at: str,
    sprint: str,
    sprint_number: int,
    subject: str,
    actor: str,
    actor_role: str,
    occurrence_key: str,
    task_id: str | None = None,
    pair_id: str | None = None,
    payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    subject_name = _safe_user(subject)
    actor_name = normalize_user(actor) or subject_name
    key = str(occurrence_key or "").strip()
    if not key or any(character.isspace() for character in key):
        raise MetricsError(
            _operator("a metrics event needs a non-empty occurrence key without whitespace"),
            code="METRICS_INVALID",
            details={"occurrence_key": key or None},
        )
    event_id = f"{sprint}:{subject_name}:{event}:{key}"
    return {
        "schema_version": SCHEMA_VERSION,
        "event_id": event_id,
        "event": event,
        "at": at,
        "sprint": sprint,
        "sprint_number": int(sprint_number),
        "subject": subject_name,
        "actor": actor_name,
        "actor_role": actor_role,
        "task_id": task_id,
        "pair_id": pair_id,
        "payload": validate_payload(payload),
    }


# ── Store ───────────────────────────────────────────────────────────────────


def _empty_log(username: str, display_name: str | None, at: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "template_version": TEMPLATE_VERSION,
        "developer": username,
        "display_name": display_name or username,
        "aliases": [],
        "created_at": at,
        "updated_at": at,
        "events": [],
        "series": [],
    }


def load_log(path: Path, *, developer: str | None = None) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise MetricsError(
            _operator(f"cannot read the metrics log {path}: {type(exc).__name__}"),
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        ) from exc
    except yaml.YAMLError as exc:
        raise MetricsError(
            _operator(f"the metrics log {path} is not valid YAML"),
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        ) from exc
    if not isinstance(raw, Mapping):
        raise MetricsError(
            _operator(f"the metrics log {path} must be a mapping"),
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        )
    document = dict(raw)
    expected = _empty_log(
        str(document.get("developer") or developer or ""),
        document.get("display_name"),
        str(document.get("created_at") or _now()),
    )
    for field in LOG_FIELDS:
        document.setdefault(field, expected[field])
    events = document.get("events")
    if not isinstance(events, list) or any(
        not isinstance(item, Mapping) for item in events
    ):
        raise MetricsError(
            _operator(f"the metrics log {path} has a malformed events list"),
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        )
    document["events"] = [dict(item) for item in events]
    series = document.get("series")
    if series is None:
        document["series"] = []
    elif not isinstance(series, list) or any(
        not isinstance(item, Mapping) for item in series
    ):
        raise MetricsError(
            _operator(f"the metrics log {path} has a malformed series list"),
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        )
    else:
        document["series"] = [dict(item) for item in series]
    return document


def _save_log(vault: Path, username: str, document: Mapping[str, Any]) -> None:
    path = log_path(vault, username)
    text = yaml.safe_dump(
        dict(document), sort_keys=False, allow_unicode=True, default_flow_style=False
    )
    atomic.atomic_write_text(path, text)


def _append_locked(
    vault: Path, username: str, events: Sequence[Mapping[str, Any]], *, display_name: str | None = None
) -> list[str]:
    """Append the missing events for one subject under its one record lock."""
    subject = _safe_user(username)
    path = log_path(vault, subject)
    with locking.FileLock(path, path=lock_path(vault, subject)):
        if path.is_file():
            document = load_log(path, developer=subject)
        else:
            document = _empty_log(subject, display_name, _now())
        known = {str(item.get("event_id")) for item in document["events"]}
        appended: list[str] = []
        for raw in events:
            event = validate_event(raw)
            if event["subject"] != subject:
                raise MetricsError(
                    _operator("an event cannot be filed under another developer's subject"),
                    code="METRICS_INVALID",
                    details={"subject": event["subject"], "file_subject": subject},
                )
            if event["event_id"] in known:
                continue
            document["events"].append(event)
            known.add(event["event_id"])
            appended.append(event["event_id"])
        if not appended:
            return []
        document["updated_at"] = _now()
        if display_name and document.get("display_name") in (None, "", subject):
            document["display_name"] = display_name
        _save_log(vault, subject, document)
        return appended


def append_events(
    vault: Path,
    events: Iterable[Mapping[str, Any]],
    *,
    display_names: Mapping[str, str] | None = None,
) -> list[str]:
    """Append events grouped by subject; duplicates are silent no-ops."""
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for event in events:
        grouped[_safe_user(event["subject"])].append(event)
    appended: list[str] = []
    for subject, group in sorted(grouped.items()):
        name = (display_names or {}).get(subject)
        appended.extend(_append_locked(vault, subject, group, display_name=name))
    return appended


def append_event(vault: Path, event: Mapping[str, Any], *, display_name: str | None = None) -> bool:
    return bool(append_events(vault, [event], display_names={event["subject"]: display_name} if display_name else None))


def existing_event_ids(vault: Path, username: str) -> set[str]:
    path = log_path(vault, username)
    if not path.is_file():
        return set()
    if path.is_dir():
        raise MetricsError(
            _operator(f"the metrics log path {path} is not a file"),
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        )
    return {str(item.get("event_id")) for item in load_log(path, developer=username)["events"]}


# ── The per-person series that outlives retention (D5, second half) ─────────


def series_point_id(sprint: str, developer: str, sprint_number: int) -> str:
    """The deterministic id; a re-run reuses it and a duplicate is a no-op."""
    return f"{sprint}:{_safe_user(developer)}:{int(sprint_number)}"


def validate_series_point(point: Mapping[str, Any]) -> dict[str, Any]:
    """Enum-only counts and sums; a ratio or a free-text value is refused."""
    if not isinstance(point, Mapping):
        raise MetricsError(
            _operator("a series point must be a mapping"),
            code="METRICS_INVALID",
        )
    keys = tuple(point)
    missing = [field for field in SERIES_FIELDS if field not in keys]
    extra = [field for field in keys if field not in SERIES_FIELDS]
    if missing or extra:
        raise MetricsError(
            _operator("a series point must carry exactly the series fields"),
            code="METRICS_INVALID",
            details={"missing": missing, "extra": extra},
        )
    if any(_RATIO_KEY.search(str(field)) for field in keys):
        raise MetricsError(
            _operator("a series point never stores a ratio"),
            code="METRICS_INVALID",
            details={"fields": list(keys)},
        )
    sprint = str(point.get("sprint") or "")
    parts = str(point.get("point_id") or "").split(":")
    if len(parts) != 3 or not parts[1]:
        raise MetricsError(
            _operator("a series point id is not the deterministic sprint:developer:number"),
            code="METRICS_INVALID",
            details={"point_id": point.get("point_id")},
        )
    developer = _safe_user(parts[1])
    number = point.get("sprint_number")
    if not isinstance(number, int) or isinstance(number, bool):
        raise MetricsError(
            _operator("a series point needs an integer sprint_number"),
            code="METRICS_INVALID",
            details={"sprint_number": number},
        )
    expected = series_point_id(sprint, developer, number)
    if str(point.get("point_id") or "") != expected:
        raise MetricsError(
            _operator("a series point id is not the deterministic sprint:developer:number"),
            code="METRICS_INVALID",
            details={"point_id": point.get("point_id"), "expected": expected},
        )
    closed_at = str(point.get("closed_at") or "")
    try:
        datetime.fromisoformat(closed_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise MetricsError(
            _operator("a series point needs an ISO closed_at"),
            code="METRICS_INVALID",
            details={"closed_at": closed_at},
        ) from exc
    result: dict[str, Any] = {
        "point_id": expected,
        "sprint": sprint,
        "sprint_number": number,
        "closed_at": closed_at,
    }
    for field in SERIES_FIELDS[4:]:
        value = point.get(field)
        if value is None:
            if field not in SERIES_NULLABLE:
                raise MetricsError(
                    _operator(f"a series point needs a count for {field}"),
                    code="METRICS_INVALID",
                    details={"field": field},
                )
            result[field] = None
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise MetricsError(
                _operator(f"a series point stores only counts and sums ({field})"),
                code="METRICS_INVALID",
                details={"field": field, "value": value},
            )
        if float(value) < 0:
            raise MetricsError(
                _operator(f"a series point cannot store a negative {field}"),
                code="METRICS_INVALID",
                details={"field": field, "value": value},
            )
        result[field] = _clean_number(value)
    return result


def series_point(
    row: Mapping[str, Any],
    *,
    sprint: str,
    sprint_number: int,
    at: str,
) -> dict[str, Any]:
    """One point from one snapshot row: planned/done, hours, merged MRs, counts."""
    developer = normalize_user(row.get("developer"))
    if not developer:
        raise MetricsError(
            _operator("a series point needs a developer"),
            code="METRICS_INVALID",
        )
    return validate_series_point(
        {
            "point_id": series_point_id(sprint, developer, sprint_number),
            "sprint": sprint,
            "sprint_number": int(sprint_number),
            "closed_at": at,
            "tasks_planned": _as_int(row.get("tasks_planned")),
            "tasks_done": row.get("tasks_done_from_jira"),
            "committed_hours": _clean_number(row.get("planned_hours")) or 0,
            "delivered_hours": row.get("delivered_hours"),
            "merged_mrs": row.get("merged_mrs"),
            "self_decisions": _as_int(row.get("self_decisions")),
            "refusals": _as_int(row.get("peer_declined")),
        }
    )


def _append_series_locked(
    vault: Path, username: str, points: Sequence[Mapping[str, Any]]
) -> list[str]:
    subject = _safe_user(username)
    path = log_path(vault, subject)
    with locking.FileLock(path, path=lock_path(vault, subject)):
        if path.is_file():
            document = load_log(path, developer=subject)
        else:
            document = _empty_log(subject, None, _now())
        known = {str(item.get("point_id")) for item in document["series"]}
        appended: list[str] = []
        for raw in points:
            point = validate_series_point(raw)
            if str(point["point_id"]) in known:
                continue
            document["series"].append(point)
            known.add(str(point["point_id"]))
            appended.append(str(point["point_id"]))
        if not appended:
            return []
        document["updated_at"] = _now()
        _save_log(vault, subject, document)
        return appended


def write_series(vault: Path, snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Append one point per developer row from a close snapshot; idempotent."""
    sprint = str(snapshot.get("sprint") or "")
    number = snapshot.get("sprint_number")
    at = str(snapshot.get("generated_at") or _now())
    if not sprint or not isinstance(number, int) or isinstance(number, bool):
        raise MetricsError(
            _operator("a series write needs the snapshot's sprint and number"),
            code="METRICS_INVALID",
        )
    appended: dict[str, list[str]] = {}
    for row in snapshot.get("developers") or []:
        if not isinstance(row, Mapping):
            continue
        developer = normalize_user(row.get("developer"))
        if not developer:
            continue
        try:
            points = [
                series_point(
                    row, sprint=sprint, sprint_number=int(number), at=at
                )
            ]
            added = _append_series_locked(vault, developer, points)
        except MetricsError:
            # A series failure never blocks the close or the snapshot.
            continue
        if added:
            appended[developer] = added
    return {"sprint": sprint, "appended": appended}


def series_points(vault: Path, sprint: str | None = None) -> list[dict[str, Any]]:
    """Every stored point, ordered by sprint number then developer."""
    points: list[dict[str, Any]] = []
    root = root_path(vault)
    if not root.is_dir():
        return points
    for path in sorted(root.glob("*.yaml")):
        if path.name.startswith(".") or path.name == "fault-proposals.yaml":
            continue
        try:
            document = load_log(path)
        except MetricsError:
            continue
        for point in document.get("series") or []:
            if not isinstance(point, Mapping):
                continue
            if sprint is not None and str(point.get("sprint")) != sprint:
                continue
            points.append(dict(point))
    points.sort(
        key=lambda item: (
            int(item.get("sprint_number") or 0),
            str(item.get("point_id") or ""),
        )
    )
    return points


def series_for_sprint(
    vault: Path, sprint: str | None
) -> dict[str, dict[str, Any]]:
    """Points keyed by developer for one sprint; empty when none are written."""
    if not sprint:
        return {}
    found: dict[str, dict[str, Any]] = {}
    for point in series_points(vault, sprint):
        parts = str(point.get("point_id") or "").split(":")
        if len(parts) == 3 and parts[1]:
            found[parts[1]] = point
    return found


# ── Failure queue ───────────────────────────────────────────────────────────


def _read_queue(vault: Path, username: str) -> dict[str, Any] | None:
    path = queue_path(vault, username)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def record_append_failure(vault: Path, subject: str, event: Mapping[str, Any]) -> None:
    """Remember a failed append so the next sync can replay and report it."""
    username = _safe_user(subject)
    path = queue_path(vault, username)
    try:
        with locking.lock_for(path):
            queue = _read_queue(vault, username) or {
                "subject": username,
                "sprint": event.get("sprint"),
                "sprint_number": event.get("sprint_number"),
                "event_ids": [],
                "first_at": event.get("at") or _now(),
            }
            ids = queue.setdefault("event_ids", [])
            event_id = str(event.get("event_id") or "")
            if event_id and event_id not in ids:
                ids.append(event_id)
            atomic.atomic_write_text(path, json.dumps(queue, sort_keys=True) + "\n")
    except (OSError, TaskError):
        # The queue is best effort; the audit is still the replay source.
        pass


def clear_queue(vault: Path, username: str) -> None:
    try:
        queue_path(vault, username).unlink()
    except FileNotFoundError:
        pass


# ── Event derivation from audits and records ────────────────────────────────


def _task_id(value: Any) -> str | None:
    text = str(value or "")
    return text if _TASK_ID.fullmatch(text) else None


def _request_id(entry: Mapping[str, Any]) -> str | None:
    candidate = str(entry.get("task_id") or "")
    match = _REQUEST_ID.fullmatch(candidate)
    if match:
        return match.group(1)
    match = _REQUEST_ID.search(str(entry.get("detail") or ""))
    return match.group(1) if match else None


def _review_id(entry: Mapping[str, Any]) -> str | None:
    match = _REVIEW_ID.search(str(entry.get("detail") or ""))
    return match.group(1) if match else None


def _round(entry: Mapping[str, Any]) -> int | None:
    match = re.search(r"(?:for round|round)\s+(\d+)", str(entry.get("detail") or ""))
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _payload_for(event: str, entry: Mapping[str, Any], action: str) -> dict[str, Any]:
    detail = str(entry.get("detail") or "")
    payload: dict[str, Any] = {}
    if event == "intake.submitted":
        payload["ready"] = detail.startswith("ready")
    elif event in ("review.accepted", "review.opened", "review.adhoc_opened"):
        round_number = _round(entry)
        if round_number is not None:
            payload["round"] = round_number
        if event == "review.accepted":
            payload["late"] = "(late)" in detail
            payload["decision"] = "accepted"
    elif event == "review.sent_back":
        round_number = _round(entry)
        if round_number is not None:
            payload["round"] = round_number
        payload["escalated"] = "refinement cap escalated" in detail
        payload["decision"] = "sent_back"
    elif event == "review.expired":
        payload["decision"] = "expired"
    elif event == "review.edited":
        field = detail.split(":", 1)[0].strip()
        if field in {
            "title",
            "cause",
            "proposed_solution",
            "acceptance_criteria",
            "hours_needed",
        }:
            payload["field"] = field
    elif event == "peer.accepted":
        payload["countered"] = action == "request.counter_accepted"
    elif event == "peer.countered":
        match = re.search(r"counter\s+([0-9.]+)", detail)
        if match:
            try:
                payload["hours"] = float(match.group(1))
            except ValueError:
                pass
    elif event == "carry.decided":
        match = re.search(r"decision=([a-z_]+)", detail)
        if match:
            payload["decision"] = match.group(1)
    elif event == "carry.proposal_supplied":
        match = re.search(r"kind=([a-z_]+)", detail)
        if match:
            payload["kind"] = match.group(1)
    elif event == "carry.clarification_received":
        match = re.search(r"kind=([a-z_]+)", detail)
        if match:
            payload["kind"] = match.group(1)
    elif event.startswith("jira.write."):
        status = event.rsplit(".", 1)[-1]
        if status:
            payload["status"] = status
    return payload


def event_from_audit(
    entry: Mapping[str, Any],
    *,
    sprint: str,
    sprint_number: int,
    subject: str,
    display_name: str | None = None,
) -> dict[str, Any] | None:
    """Derive the one catalogue event for an audit entry, or ``None``."""
    action = str(entry.get("action") or "")
    event = AUDIT_EVENTS.get(action)
    if event is None and action in CATALOGUE:
        # A parallel flow (#34 and later) may use a catalogue name directly;
        # replay it rather than guessing a new event family.
        event = action
    if event is None:
        return None
    actor = normalize_user(entry.get("by")) or "system"
    role = str(entry.get("role") or "system")
    if role not in ACTOR_ROLES:
        role = "system"
    at = entry.get("at")
    if not isinstance(at, str) or not at:
        at = _now()

    review_id = _review_id(entry)
    occurrence = str(entry.get("seq") or "").strip()
    if event in (
        "review.opened",
        "review.accepted",
        "review.expired",
        "review.adhoc_opened",
    ) and review_id:
        occurrence = review_id
    elif event == "review.sent_back" and review_id:
        refinement = re.search(r"refinement\s+(\d+)", str(entry.get("detail") or ""))
        suffix = refinement.group(1) if refinement else occurrence
        occurrence = f"{review_id}:{suffix}"

    pair_id = None
    request_id = None
    if event.startswith("peer."):
        request_id = _request_id(entry)
        pair_id = f"{sprint}:{request_id}" if request_id else None

    task_id = _task_id(entry.get("task_id"))
    if event.startswith("peer.") and request_id and not task_id:
        task_id = None

    return make_event(
        event=event,
        at=at,
        sprint=sprint,
        sprint_number=sprint_number,
        subject=subject,
        actor=actor,
        actor_role=role,
        occurrence_key=occurrence or "1",
        task_id=task_id,
        pair_id=pair_id,
        payload=_payload_for(event, entry, action),
    )


def derive_draft_events(
    metadata: Mapping[str, Any],
    *,
    from_seq: int = 0,
    display_name: str | None = None,
) -> list[dict[str, Any]]:
    subject = normalize_user(metadata.get("developer"))
    sprint = str(metadata.get("sprint") or "")
    number = metadata.get("sprint_number")
    if not subject or not sprint or not isinstance(number, int):
        return []
    resolved_name = display_name or metadata.get("display_name")
    events: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in metadata.get("audit") or []:
        if not isinstance(entry, Mapping):
            continue
        seq = entry.get("seq")
        if isinstance(seq, int) and seq < int(from_seq or 0):
            continue
        event = event_from_audit(
            entry,
            sprint=sprint,
            sprint_number=number,
            subject=subject,
            display_name=resolved_name,
        )
        if event is None:
            continue
        if event["event_id"] in seen:
            continue
        seen.add(event["event_id"])
        events.append(event)
    return events


def _carry_subject(record: Mapping[str, Any], task_id: str | None) -> str | None:
    if task_id:
        for candidate in record.get("candidates") or []:
            if isinstance(candidate, Mapping) and str(candidate.get("task_id")) == task_id:
                return normalize_user(candidate.get("assignee"))
    return None


def derive_carry_events(
    record: Mapping[str, Any], *, from_seq: int = 0
) -> list[dict[str, Any]]:
    sprint = str(record.get("sprint") or "")
    number = record.get("sprint_number")
    if not sprint or not isinstance(number, int):
        return []
    events: list[dict[str, Any]] = []
    for entry in record.get("audit") or []:
        if not isinstance(entry, Mapping):
            continue
        seq = entry.get("seq")
        if isinstance(seq, int) and seq < int(from_seq or 0):
            continue
        task_id = _task_id(entry.get("task_id"))
        subject = _carry_subject(record, task_id)
        if not subject:
            # Sprint-level carry events have no per-developer subject, so they
            # never enter a private log.
            continue
        event = event_from_audit(
            entry,
            sprint=sprint,
            sprint_number=number,
            subject=subject,
        )
        if event is not None:
            events.append(event)
    return events


def event_from_notify(
    entry: Mapping[str, Any],
    *,
    sprint: str,
    sprint_number: int,
) -> dict[str, Any] | None:
    state = str(entry.get("state") or "")
    if state not in ("sent", "failed", "skipped"):
        return None
    name = f"notify.{state}"
    if name not in NOTIFY_EVENTS:
        return None
    subject = normalize_user(entry.get("recipient"))
    if not subject:
        return None
    at = (
        entry.get("sent_at")
        or entry.get("last_attempt_at")
        or entry.get("first_attempt_at")
        or entry.get("due_at")
        or _now()
    )
    key = str(entry.get("key") or "")
    parts = key.split(":")
    if len(parts) >= 5:
        occurrence = ":".join(parts[2:])
    else:
        occurrence = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    payload: dict[str, Any] = {}
    for field in ("kind", "flow"):
        value = entry.get(field)
        if isinstance(value, str) and _valid_value(value):
            payload[field] = value
    return make_event(
        event=name,
        at=str(at),
        sprint=sprint,
        sprint_number=sprint_number,
        subject=subject,
        actor="scheduler",
        actor_role="scheduler",
        occurrence_key=occurrence,
        payload=payload,
    )


def derive_review_events(
    record: Mapping[str, Any], *, sprint: str, sprint_number: int
) -> list[dict[str, Any]]:
    """Batches whose decision is recorded but whose audit event may be missing.

    The Draft audit is the primary source; this only lets ``metrics sync``
    replay from the review record as the ticket requires. Event ids use the
    review id so they collide harmlessly with the audit-derived event.
    """
    events: list[dict[str, Any]] = []
    for batch in record.get("batches") or []:
        if not isinstance(batch, Mapping):
            continue
        developer = normalize_user(batch.get("developer"))
        review_id = str(batch.get("review_id") or "")
        if not developer or not review_id:
            continue
        sent_at = (batch.get("report") or {}).get("sent_at") if isinstance(batch.get("report"), Mapping) else None
        round_number = batch.get("round")
        if sent_at:
            events.append(
                make_event(
                    event="review.opened",
                    at=str(sent_at),
                    sprint=sprint,
                    sprint_number=sprint_number,
                    subject=developer,
                    actor=normalize_user(record.get("opened_by")) or "scheduler",
                    actor_role="manager",
                    occurrence_key=review_id,
                    payload={"round": int(round_number)} if isinstance(round_number, int) else {},
                )
            )
        decision = str(batch.get("decision") or "")
        decided_at = batch.get("decided_at")
        decided_by = normalize_user(batch.get("decided_by"))
        if decision and decided_by and decided_at:
            if decision == "accepted":
                events.append(
                    make_event(
                        event="review.accepted",
                        at=str(decided_at),
                        sprint=sprint,
                        sprint_number=sprint_number,
                        subject=developer,
                        actor=decided_by,
                        actor_role="manager",
                        occurrence_key=review_id,
                        payload={
                            "decision": "accepted",
                            "late": bool(batch.get("late")),
                        },
                    )
                )
            elif decision in ("expired",):
                events.append(
                    make_event(
                        event="review.expired",
                        at=str(decided_at),
                        sprint=sprint,
                        sprint_number=sprint_number,
                        subject=developer,
                        actor=decided_by,
                        actor_role="manager",
                        occurrence_key=review_id,
                        payload={"decision": "expired"},
                    )
                )
    return events


# ── Direct hooks (best effort; the audit always replays) ────────────────────


def emit_for_draft(vault: Path, metadata: Mapping[str, Any], *, from_seq: int = 0) -> list[str]:
    try:
        events = derive_draft_events(metadata, from_seq=from_seq)
        if not events:
            return []
        names = {event["subject"]: str(metadata.get("display_name") or event["subject"]) for event in events}
        return append_events(vault, events, display_names=names)
    except Exception as exc:  # noqa: BLE001 - a metrics failure never rolls back
        subject = normalize_user(metadata.get("developer")) or TEAM_SENTINEL
        event = _failed_marker(metadata, exc)
        record_append_failure(vault, subject, event)
        return []


def emit_for_carry(vault: Path, record: Mapping[str, Any], *, from_seq: int = 0) -> list[str]:
    try:
        events = derive_carry_events(record, from_seq=from_seq)
        return append_events(vault, events) if events else []
    except Exception:  # noqa: BLE001 - the carry record is the replay source
        return []


def emit_for_notify(vault: Path, entry: Mapping[str, Any], *, sprint: str, sprint_number: int) -> list[str]:
    try:
        event = event_from_notify(entry, sprint=sprint, sprint_number=sprint_number)
        return append_events(vault, [event]) if event else []
    except Exception as exc:  # noqa: BLE001
        subject = normalize_user(entry.get("recipient")) or TEAM_SENTINEL
        record_append_failure(
            vault,
            subject,
            {
                "event_id": f"{sprint}:{subject}:system.metrics_append_failed:notify:{type(exc).__name__}",
                "at": _now(),
                "sprint": sprint,
                "sprint_number": sprint_number,
            },
        )
        return []


def _failed_marker(metadata: Mapping[str, Any], exc: BaseException) -> dict[str, Any]:
    sprint = str(metadata.get("sprint") or "")
    number = metadata.get("sprint_number")
    subject = normalize_user(metadata.get("developer")) or TEAM_SENTINEL
    audit = metadata.get("audit") or []
    last = audit[-1] if audit and isinstance(audit[-1], Mapping) else {}
    action = str(last.get("action") or "unknown").replace(".", "_")
    return {
        "event_id": f"{sprint}:{subject}:system.metrics_append_failed:{action}:{type(exc).__name__}",
        "at": str(last.get("at") or _now()),
        "sprint": sprint,
        "sprint_number": number if isinstance(number, int) else 0,
    }


# ── Sync ────────────────────────────────────────────────────────────────────


def _registry_sprints(vault: Path) -> list[dict[str, Any]]:
    path = Path(vault) / SPRINT_ROOT / "sprint-registry.yaml"
    if not path.is_file():
        return []
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    sprints = raw.get("sprints") if isinstance(raw, Mapping) else None
    if not isinstance(sprints, list):
        return []
    return [dict(item) for item in sprints if isinstance(item, Mapping)]


def _sprint_number(vault: Path, sprint: str) -> int:
    for item in _registry_sprints(vault):
        if str(item.get("name") or "") == sprint and isinstance(item.get("number"), int):
            return int(item["number"])
    match = _SPRINT_NUMBER.search(sprint)
    return int(match.group(1)) if match else 0


def sprint_number(vault: Path, sprint: str) -> int:
    """The registry number for a sprint name, falling back to its suffix."""
    return _sprint_number(vault, sprint)


def resolve_sprint(vault: Path, value: str) -> str:
    """Accept a registry name or number and return the canonical name."""
    candidate = str(value or "").strip()
    if not candidate:
        return candidate
    for item in _registry_sprints(vault):
        name = str(item.get("name") or "")
        number = item.get("number")
        if name == candidate or (number is not None and str(number) == candidate):
            return name or candidate
    return candidate


def _drafts(vault: Path, sprint: str | None) -> list[tuple[Path, dict[str, Any]]]:
    root = Path(vault) / SPRINT_ROOT
    if not root.is_dir():
        return []
    folders = sorted(path for path in root.iterdir() if path.is_dir())
    result: list[tuple[Path, dict[str, Any]]] = []
    for folder in folders:
        if sprint is not None and folder.name != sprint:
            continue
        drafts = folder / "drafts"
        if not drafts.is_dir():
            continue
        for path in sorted(drafts.glob("*.md")):
            if path.name.startswith("."):
                continue
            try:
                document = frontmatter.loads(path.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError):
                continue
            metadata = document.metadata if isinstance(document.metadata, dict) else {}
            if metadata:
                result.append((path, dict(metadata)))
    return result


def _record(vault: Path, folder: Path, name: str) -> dict[str, Any] | None:
    path = folder / "planning" / name
    if not path.is_file():
        return None
    try:
        document = frontmatter.loads(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    metadata = document.metadata if isinstance(document.metadata, dict) else {}
    return dict(metadata) if metadata else None


def _notifications(vault: Path, folder: Path) -> list[dict[str, Any]]:
    path = folder / "planning" / "notifications.yaml"
    if not path.is_file():
        return []
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    entries = raw.get("entries") if isinstance(raw, Mapping) else None
    return [dict(item) for item in entries or [] if isinstance(item, Mapping)]


def collect_events(vault: Path, sprint: str | None = None) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for _path, metadata in _drafts(vault, sprint):
        events.extend(derive_draft_events(metadata))
    root = Path(vault) / SPRINT_ROOT
    if root.is_dir():
        for folder in sorted(path for path in root.iterdir() if path.is_dir()):
            if sprint is not None and folder.name != sprint:
                continue
            number = _sprint_number(vault, folder.name)
            carry = _record(vault, folder, "carry-over-review.md")
            if carry is not None:
                carry.setdefault("sprint", folder.name)
                carry.setdefault("sprint_number", number)
                events.extend(derive_carry_events(carry))
            review = _record(vault, folder, "manager-review.md")
            if review is not None:
                events.extend(
                    derive_review_events(review, sprint=folder.name, sprint_number=number)
                )
            for entry in _notifications(vault, folder):
                event = event_from_notify(
                    entry, sprint=folder.name, sprint_number=number
                )
                if event is not None:
                    events.append(event)
    # De-duplicate by the deterministic id before any write.
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for event in events:
        event_id = event["event_id"]
        if event_id in seen:
            continue
        seen.add(event_id)
        unique.append(event)
    return unique


def _system_event(
    *,
    name: str,
    queue: Mapping[str, Any],
    payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    first = str((queue.get("event_ids") or ["none"])[0])
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", first)[:100] or "none"
    return make_event(
        event=name,
        at=_now(),
        sprint=str(queue.get("sprint") or "unknown"),
        sprint_number=int(queue.get("sprint_number") or 0),
        subject=str(queue.get("subject") or TEAM_SENTINEL),
        actor="scheduler",
        actor_role="scheduler",
        occurrence_key=f"{slug}:{name.rsplit('.', 1)[-1]}",
        payload=payload,
    )


def sync(
    vault: Path,
    *,
    sprint: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Replay missing events from audits, reviews, carry, and notifications."""
    events = collect_events(vault, sprint)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        grouped[event["subject"]].append(event)

    planned: dict[str, int] = {}
    appended: dict[str, int] = {}
    failures: list[dict[str, Any]] = []
    recovered: dict[str, int] = {}

    subjects = sorted(set(grouped) | set(_queued_subjects(vault)))
    for subject in subjects:
        group = grouped.get(subject, [])
        queue = _read_queue(vault, subject)
        if dry_run:
            try:
                known = existing_event_ids(vault, subject)
            except MetricsError:
                known = set()
            missing = [event for event in group if event["event_id"] not in known]
            planned[subject] = len(missing)
            if queue and missing is not None:
                planned[subject] = planned[subject] + (2 if queue else 0)
            continue
        try:
            ids = _append_locked(vault, subject, group)
            appended[subject] = len(ids)
        except Exception as exc:  # noqa: BLE001 - one user never blocks the rest
            failures.append({"subject": subject, "error_class": type(exc).__name__})
            marker = {
                "event_id": f"{group[0]['sprint'] if group else 'unknown'}:{subject}:"
                f"system.metrics_sync_failed:{type(exc).__name__}",
                "at": _now(),
                "sprint": group[0]["sprint"] if group else "unknown",
                "sprint_number": group[0]["sprint_number"] if group else 0,
            }
            record_append_failure(vault, subject, marker)
            queue = _read_queue(vault, subject) or {
                "subject": subject,
                "sprint": marker["sprint"],
                "sprint_number": marker["sprint_number"],
                "event_ids": [marker["event_id"]],
            }
            try:
                _append_locked(
                    vault,
                    subject,
                    [
                        _system_event(
                            name="system.metrics_sync_failed",
                            queue=queue,
                            payload={"failed_events": len(queue.get("event_ids") or []) or 1},
                        )
                    ],
                )
            except Exception:  # noqa: BLE001 - the queue survives for the next run
                pass
            continue
        if queue:
            recovered[subject] = len(queue.get("event_ids") or [])
            try:
                _append_locked(
                    vault,
                    subject,
                    [
                        _system_event(
                            name="system.metrics_sync_failed",
                            queue=queue,
                            payload={"failed_events": recovered[subject]},
                        ),
                        _system_event(
                            name="system.metrics_sync_recovered",
                            queue=queue,
                            payload={"replayed_events": recovered[subject]},
                        ),
                    ],
                )
            except Exception:  # noqa: BLE001 - the queue survives for the next run
                continue
            clear_queue(vault, subject)

    return {
        "events_seen": len(events),
        "planned": planned,
        "appended": appended,
        "recovered": recovered,
        "failures": failures,
        "dry_run": dry_run,
    }


def _queued_subjects(vault: Path) -> set[str]:
    root = Path(vault) / QUEUE_RELATIVE
    if not root.is_dir():
        return set()
    return {path.stem for path in root.glob("*.json")}


# ── Retention ───────────────────────────────────────────────────────────────
#
# ``metrics prune`` keeps the current sprint plus the last N closed sprints of
# events in each per-user log. It never touches a sprint snapshot or the fault
# ledger, and it never backfills history. A fault ages out of the rolling log
# but remains in the snapshots and the ledger.

DEFAULT_RETENTION_SPRINTS = config_schema.DEFAULT_RETENTION_SPRINTS
DEFAULT_DIGEST_HOUR = config_schema.DEFAULT_DIGEST_HOUR


def _metrics_config(vault: Path) -> dict[str, Any]:
    from . import configfile

    return configfile.load_effective(Path(vault)).subtree("metrics")


def digest_hour(vault: Path) -> int:
    """The local hour at or after which today's team digest may fire."""
    configured = _metrics_config(vault).get("digest_hour")
    if isinstance(configured, bool) or not isinstance(configured, int):
        return DEFAULT_DIGEST_HOUR
    return int(configured)


def retention_sprints(vault: Path) -> int:
    configured = _metrics_config(vault).get("retention_sprints")
    if isinstance(configured, bool) or not isinstance(configured, (int, float)):
        return DEFAULT_RETENTION_SPRINTS
    value = int(configured)
    if value < 0:
        raise MetricsError(
            language.failure(
                "مقدار `metrics.retention_sprints` باید صفر یا عدد صحیح مثبت باشد",
                "این مقدار را در `config.yaml` اصلاح کنید",
            ),
            code="PRUNE_RETENTION_INVALID",
            details={"retention_sprints": configured},
        )
    return value


def prune(
    vault: Path,
    *,
    now: str,
    apply: bool = False,
    retention: int | None = None,
) -> dict[str, Any]:
    """Drop events outside the current plus last N closed sprints."""
    keep_sprints = retention_sprints(vault) if retention is None else int(retention)
    if keep_sprints < 0:
        raise MetricsError(
            language.failure(
                "بازه نگه‌داری باید صفر یا عدد صحیح مثبت باشد",
                "مقدار `--retention` را با یک عدد صحیح مثبت بزنید",
            ),
            code="PRUNE_RETENTION_INVALID",
            details={"retention_sprints": keep_sprints},
        )
    root = root_path(vault)
    logs: list[tuple[str, Path, dict[str, Any]]] = []
    if root.is_dir():
        for path in sorted(root.glob("*.yaml")):
            if path.name.startswith(".") or path.name == "fault-proposals.yaml":
                continue
            try:
                document = load_log(path)
            except MetricsError:
                continue
            subject = normalize_user(document.get("developer")) or path.stem
            logs.append((subject, path, document))

    numbers = {
        int(event["sprint_number"])
        for _subject, _path, document in logs
        for event in document.get("events") or []
        if isinstance(event, Mapping)
        and isinstance(event.get("sprint_number"), int)
        and not isinstance(event.get("sprint_number"), bool)
    }
    current = _current_sprint(vault, {})
    current_number = _sprint_number(vault, current) if current else None
    if current_number is None and numbers:
        current_number = max(numbers)
        current = default_sprint(vault) or f"Sprint-{current_number}"

    users: dict[str, dict[str, Any]] = {}
    removed: dict[str, int] = {}
    kept_sprints: set[int] = set()
    for subject, path, document in logs:
        events = list(document.get("events") or [])
        if current_number is None:
            allowed: set[int] = set()
        else:
            closed = sorted(
                {
                    int(event["sprint_number"])
                    for event in events
                    if isinstance(event, Mapping)
                    and isinstance(event.get("sprint_number"), int)
                    and not isinstance(event.get("sprint_number"), bool)
                    and int(event["sprint_number"]) < current_number
                },
                reverse=True,
            )
            allowed = set(closed[:keep_sprints])
            allowed.add(current_number)
        kept: list[Mapping[str, Any]] = []
        for event in events:
            if not isinstance(event, Mapping):
                continue
            number = event.get("sprint_number")
            if not isinstance(number, int) or isinstance(number, bool):
                kept.append(event)
            elif current_number is None or number >= current_number or number in allowed:
                kept.append(event)
        dropped = len(events) - len(kept)
        users[subject] = {
            "events": len(events),
            "kept": len(kept),
            "removed": dropped,
            "series_points": len(document.get("series") or []),
            "sprints": sorted(allowed),
        }
        if not dropped:
            continue
        removed[subject] = dropped
        kept_sprints.update(allowed)
        if not apply:
            continue
        # Events are pruned; the per-person series is not. It is the ladder's
        # append-only data and outlives `metrics.retention_sprints`.
        document["events"] = [dict(event) for event in kept]
        document["series"] = [dict(point) for point in document.get("series") or []]
        if current is not None and current_number is not None:
            document["events"].append(
                make_event(
                    event="metrics.pruned",
                    at=now,
                    sprint=current,
                    sprint_number=current_number,
                    subject=subject,
                    actor="scheduler",
                    actor_role="scheduler",
                    occurrence_key=f"{now}:{dropped}",
                    payload={
                        "removed_events": dropped,
                        "kept_sprints": len(allowed),
                    },
                )
            )
        document["updated_at"] = now
        _save_log(vault, subject, document)

    return {
        "current": current,
        "current_sprint_number": current_number,
        "retention_sprints": keep_sprints,
        "users": users,
        "removed": removed,
        "kept_sprints": sorted(kept_sprints),
        "dry_run": not apply,
    }


# ── Read models ─────────────────────────────────────────────────────────────


def _events_for(log: Mapping[str, Any], sprint: str | None) -> list[dict[str, Any]]:
    events = [event for event in log.get("events") or [] if isinstance(event, Mapping)]
    if sprint is not None:
        events = [event for event in events if event.get("sprint") == sprint]
    return [dict(event) for event in events]


def _self_view_events(log: Mapping[str, Any], sprint: str | None) -> list[dict[str, Any]]:
    """The self-view excludes proposals and dismissals about the caller."""
    hidden = {"fault.proposed", "fault.dismissed"}
    return [
        event
        for event in _events_for(log, sprint)
        if str(event.get("event") or "") not in hidden
    ]


def _sprints_in(log: Mapping[str, Any]) -> list[tuple[str, int]]:
    found: dict[str, int] = {}
    for event in log.get("events") or []:
        if not isinstance(event, Mapping):
            continue
        sprint = str(event.get("sprint") or "")
        number = event.get("sprint_number")
        if not sprint or not isinstance(number, int):
            continue
        found[sprint] = max(found.get(sprint, number), number)
    return sorted(found.items(), key=lambda item: item[1], reverse=True)


def _current_sprint(vault: Path, log: Mapping[str, Any]) -> str | None:
    sprints = _registry_sprints(vault)
    active = [
        item
        for item in sprints
        if str(item.get("status") or "").lower() in ("active", "in_progress", "in-progress")
    ]
    if active:
        return str(max(active, key=lambda item: int(item.get("number") or 0)).get("name"))
    dated = sorted(
        (item for item in sprints if item.get("start_date") and item.get("end_date")),
        key=lambda item: str(item.get("number") or ""),
        reverse=True,
    )
    if dated:
        return str(dated[0].get("name"))
    entries = _sprints_in(log)
    return entries[0][0] if entries else None


SUMMARY_MAP = {
    "intake.submitted": "intake_submitted",
    "intake.reminder": "intake_reminders",
    "review.opened": "review_rounds",
    "review.adhoc_opened": "review_rounds",
    "review.sent_back": "review_send_backs",
    "review.edited": "review_edits",
    "peer.created": "peer_created",
    "peer.accepted": "peer_accepted",
    "peer.countered": "peer_countered",
    "peer.declined": "peer_declined",
    "peer.expired": "peer_expired",
    "peer.overridden": "peer_overridden",
    "adhoc.created": "adhoc_created",
    "adhoc.approved": "adhoc_approved",
    "adhoc.sent_back": "adhoc_sent_back",
    "adhoc.cancelled": "adhoc_cancelled",
    "carry.proposal_supplied": "carry_proposals",
    "carry.decided": "carry_decisions",
    "jira.write.succeeded": "write_succeeded",
    "jira.write.failed": "write_failed",
    "jira.write.partial": "write_partial",
    "jira.write.stuck": "write_stuck",
    "jira.write.gated": "write_gated",
    "notify.sent": "notify_sent",
    "notify.failed": "notify_failed",
    "notify.skipped": "notify_skipped",
    "fault.recorded": "faults_recorded",
}

SUMMARY_KEYS = (
    "intake_submitted",
    "intake_late",
    "intake_reminders",
    "review_rounds",
    "review_send_backs",
    "review_edits",
    "review_escalations",
    "review_late_consents",
    "peer_created",
    "peer_accepted",
    "peer_countered",
    "peer_declined",
    "peer_expired",
    "peer_overridden",
    "adhoc_created",
    "adhoc_approved",
    "adhoc_sent_back",
    "adhoc_cancelled",
    "carry_proposals",
    "carry_decisions",
    "write_succeeded",
    "write_failed",
    "write_partial",
    "write_stuck",
    "write_gated",
    "notify_sent",
    "notify_failed",
    "notify_skipped",
    "faults_recorded",
)


def _effective_fault_count(events: Sequence[Mapping[str, Any]]) -> int:
    """Recorded faults net of retractions; a closed snapshot is never touched."""
    recorded: set[str] = set()
    retracted: set[str] = set()
    for event in events:
        name = str(event.get("event") or "")
        payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
        if name == "fault.recorded":
            recorded.add(str(payload.get("proposal_id") or event.get("event_id")))
        elif name == "fault.retracted":
            key = payload.get("proposal_id") or payload.get("corrects_event_id")
            if key:
                retracted.add(str(key))
    return sum(1 for key in recorded if key not in retracted)


def summarize(events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    counts = Counter(str(event.get("event") or "") for event in events)
    summary = {key: 0 for key in SUMMARY_KEYS}
    for event_name, counter in SUMMARY_MAP.items():
        summary[counter] += counts.get(event_name, 0)
    # A retracted fault stops counting in the current log and future snapshots,
    # while a closed snapshot keeps the value it recorded at close.
    summary["faults_recorded"] = _effective_fault_count(events)
    summary["review_late_consents"] = sum(
        1
        for event in events
        if event.get("event") == "review.accepted"
        and isinstance(event.get("payload"), Mapping)
        and event["payload"].get("late") is True
    )
    summary["review_escalations"] = sum(
        1
        for event in events
        if event.get("event") == "review.sent_back"
        and isinstance(event.get("payload"), Mapping)
        and event["payload"].get("escalated") is True
    )
    summary["intake_late"] = sum(
        1
        for event in events
        if event.get("event") == "intake.submitted"
        and isinstance(event.get("payload"), Mapping)
        and event["payload"].get("late") is True
    )
    return {"counters": dict(sorted(counts.items())), "summary": summary}


def _faults(events: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    recorded: dict[str, dict[str, Any]] = {}
    corrections: dict[str, dict[str, Any]] = {}
    retracted: set[str] = set()
    for event in events:
        name = str(event.get("event") or "")
        payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
        proposal_id = payload.get("proposal_id")
        target = payload.get("corrects_event_id")
        if name == "fault.recorded":
            recorded[str(event.get("event_id"))] = dict(event)
        elif name == "fault.corrected":
            key = str(proposal_id or target or "")
            if key:
                corrections[key] = dict(event)
        elif name == "fault.retracted":
            key = str(proposal_id or target or "")
            if key:
                retracted.add(key)
    result: list[dict[str, Any]] = []
    for event_id, event in sorted(
        recorded.items(), key=lambda item: (str(item[1].get("at") or ""), item[0])
    ):
        payload = dict(event.get("payload") or {})
        key = str(payload.get("proposal_id") or event_id)
        if key in retracted or event_id in retracted:
            continue
        correction = corrections.get(key) or corrections.get(event_id)
        if correction is not None:
            payload.update(
                {
                    field: value
                    for field, value in (correction.get("payload") or {}).items()
                    if field in ("severity", "fault_type", "reason_code")
                }
            )
        result.append(
            {
                "fault_type": payload.get("fault_type"),
                "severity": payload.get("severity"),
                "recorded_at": event.get("at"),
                "sprint": event.get("sprint"),
                "event_id": event_id,
                "proposal_id": payload.get("proposal_id"),
                "corrected": correction is not None,
                "corrects_event_id": correction.get("event_id") if correction else None,
                "correction_path": {
                    "summary": "از یک ادمین بخواه این ایراد را اصلاح یا پس بگیرد.",
                    "fault_event_id": event_id,
                },
            }
        )
    return result


def _resolve_log(vault: Path, username: str) -> tuple[str, Path] | None:
    candidate = _safe_user(username)
    path = log_path(vault, candidate)
    if path.is_file():
        return candidate, path
    root = root_path(vault)
    if not root.is_dir():
        return None
    for other in sorted(root.glob("*.yaml")):
        if other.name.startswith(".") or other.name == "fault-proposals.yaml":
            continue
        try:
            document = yaml.safe_load(other.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(document, Mapping):
            continue
        aliases = document.get("aliases") or []
        if candidate in {normalize_user(item) for item in aliases}:
            return normalize_user(document.get("developer")) or other.stem, other
    return None


def self_view(
    vault: Path,
    *,
    developer: str,
    last: int = 3,
    include_events: bool = False,
    sprint: str | None = None,
) -> dict[str, Any]:
    username = _safe_user(developer)
    resolved = _resolve_log(vault, username)
    document = (
        load_log(resolved[1], developer=resolved[0])
        if resolved is not None
        else _empty_log(username, None, _now())
    )
    all_events = _self_view_events(document, None)
    current = sprint or _current_sprint(vault, document)
    current_events = _self_view_events(document, current) if current else []
    history: list[dict[str, Any]] = []
    for sprint_name, number in _sprints_in(document):
        if sprint_name == current:
            continue
        events = _self_view_events(document, sprint_name)
        summary = summarize(events)
        history.append(
            {
                "sprint": sprint_name,
                "sprint_number": number,
                "events": len(events),
                **summary,
            }
        )
        if len(history) >= max(0, int(last)):
            break
    summary = summarize(current_events)
    data: dict[str, Any] = {
        "developer": document.get("developer") or username,
        "display_name": document.get("display_name"),
        "aliases": list(document.get("aliases") or []),
        "current": {
            "sprint": current,
            "sprint_number": _sprint_number(vault, current) if current else 0,
            "events": len(current_events),
            **summary,
        },
        "history": history,
        "faults": _faults(all_events),
        "correction_path": "از یک ادمین بخواه ایراد ثبت‌شده را اصلاح یا پس بگیرد.",
        "team_channel_posts": 0,
    }
    if include_events:
        data["events"] = current_events
    return data




# ── Sprint snapshot ─────────────────────────────────────────────────────────
#
# The snapshot is the immutable close-time record: per-developer and team
# counts/sums only, never a ratio. It is written once by the 00:05 close tick
# after the registry completes the sprint and before the tick's commit. A
# second write is refused; a sprint with no events writes nothing.


COUNTER_FIELDS = (
    "capacity_hours",
    "planned_hours",
    "tasks_planned",
    "tasks_written",
    "tasks_cancelled",
    "tasks_carried_in",
    "tasks_carried_out",
    "tasks_done_from_jira",
    "delivered_hours",
    "merged_mrs",
    "self_decisions",
    "intake_late",
    "intake_deadline_missed",
    "intake_reminders",
    "review_rounds",
    "review_send_backs",
    "review_edits",
    "review_escalations",
    "review_late_consents",
    "review_consent_wait_hours_total",
    "peer_created",
    "peer_accepted",
    "peer_countered",
    "peer_declined",
    "peer_expired",
    "peer_overridden",
    "peer_response_hours_total",
    "adhoc_created",
    "adhoc_approved",
    "adhoc_sent_back",
    "adhoc_cancelled",
    "carry_candidates",
    "carry_unclarified",
    "carry_changes_approved",
    "carry_review_missed",
    "write_succeeded",
    "write_failed",
    "write_partial",
    "write_stuck",
    "write_gated",
    "notify_sent",
    "notify_failed",
    "notify_skipped",
    "faults_recorded",
)

COUNTER_TO_EVENT = {
    "intake_reminders": "intake.reminder",
    "review_rounds": "review.opened",
    "review_send_backs": "review.sent_back",
    "review_edits": "review.edited",
    "peer_created": "peer.created",
    "peer_accepted": "peer.accepted",
    "peer_countered": "peer.countered",
    "peer_declined": "peer.declined",
    "peer_expired": "peer.expired",
    "peer_overridden": "peer.overridden",
    "adhoc_created": "adhoc.created",
    "adhoc_approved": "adhoc.approved",
    "adhoc_sent_back": "adhoc.sent_back",
    "adhoc_cancelled": "adhoc.cancelled",
    "write_succeeded": "jira.write.succeeded",
    "write_failed": "jira.write.failed",
    "write_partial": "jira.write.partial",
    "write_stuck": "jira.write.stuck",
    "write_gated": "jira.write.gated",
    "notify_sent": "notify.sent",
    "notify_failed": "notify.failed",
    "notify_skipped": "notify.skipped",
    "faults_recorded": "fault.recorded",
}


def snapshot_path(vault: Path, sprint: str) -> Path:
    return Path(vault) / SPRINT_ROOT / str(sprint) / "planning" / SNAPSHOT_FILENAME


def load_snapshot(vault: Path, sprint: str) -> dict[str, Any] | None:
    path = snapshot_path(vault, sprint)
    if not path.is_file():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise MetricsError(
            _operator(f"the sprint snapshot {path} is unreadable"),
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        ) from exc
    if not isinstance(raw, Mapping):
        raise MetricsError(
            _operator(f"the sprint snapshot {path} must be a mapping"),
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        )
    return dict(raw)


def _registry_entry(vault: Path, sprint: str) -> dict[str, Any] | None:
    for item in _registry_sprints(vault):
        if str(item.get("name") or "") == str(sprint):
            return item
        number = item.get("number")
        if number is not None and str(number) == str(sprint):
            return item
    return None


def _clean_number(value: Any) -> int | float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if number.is_integer():
        return int(number)
    return round(number, 6)


def _sum(values: Iterable[Any]) -> int | float:
    total = 0.0
    for value in values:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            total += float(value)
    return _clean_number(total) or 0


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    return 0


def _bool_count(values: Iterable[Any]) -> int:
    return sum(1 for value in values if value is True)


def _event_count(events: Sequence[Mapping[str, Any]], name: str) -> int:
    return sum(1 for event in events if event.get("event") == name)


def _payload_sum(events: Sequence[Mapping[str, Any]], name: str, field: str) -> int | float:
    total = 0.0
    for event in events:
        if event.get("event") != name:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        value = payload.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            total += float(value)
    return _clean_number(total) or 0


def _intake_submitted_at(events: Sequence[Mapping[str, Any]]) -> str | None:
    for event in events:
        if event.get("event") == "intake.submitted":
            at = event.get("at")
            if isinstance(at, str) and at:
                return at
    return None


def _intake_lead_hours(submitted_at: str | None, start_date: Any) -> int | float | None:
    if not submitted_at or not start_date:
        return None
    try:
        submitted = datetime.fromisoformat(str(submitted_at).replace("Z", "+00:00"))
        start = datetime.fromisoformat(str(start_date) + "T00:00:00")
    except ValueError:
        return None
    if submitted.tzinfo is not None and start.tzinfo is None:
        start = start.replace(tzinfo=submitted.tzinfo)
    return _clean_number(round((start - submitted).total_seconds() / 3600.0, 1))


def _carry_rows(
    vault: Path, sprint: str
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    folder = Path(vault) / SPRINT_ROOT / sprint
    record = _record(vault, folder, "carry-over-review.md")
    if not record:
        return [], [], []
    candidates = [item for item in record.get("candidates") or [] if isinstance(item, Mapping)]
    proposals = [item for item in record.get("proposals") or [] if isinstance(item, Mapping)]
    audit = [item for item in record.get("audit") or [] if isinstance(item, Mapping)]
    return candidates, proposals, audit


def _developer_counters(
    *,
    events: Sequence[Mapping[str, Any]],
    metadata: Mapping[str, Any],
    carry_candidates: Sequence[Mapping[str, Any]],
    carry_proposals: Sequence[Mapping[str, Any]],
    carry_audit: Sequence[Mapping[str, Any]],
    done_tasks: int | None,
    done_task_ids: set[str] | None = None,
    merged_mrs: int | None = None,
    start_date: Any,
) -> dict[str, Any]:
    summary = summarize(events)["summary"]
    tasks = [task for task in metadata.get("tasks") or [] if isinstance(task, Mapping)]
    non_cancelled = [task for task in tasks if task.get("state") != "cancelled"]
    written = [
        task
        for task in tasks
        if task.get("state") == "written"
        or (task.get("jira") or {}).get("write_status") == "written"
    ]
    submitted_at = _intake_submitted_at(events)
    candidate_ids = {str(item.get("task_id")) for item in carry_candidates}
    approved = sum(
        1
        for item in carry_proposals
        if str(item.get("task_id")) in candidate_ids
        and str(item.get("decision")) in ("approved", "modified")
    )
    unclarified = {
        str(item.get("task_id"))
        for item in carry_audit
        if item.get("action") == "carry.unclarified"
        and str(item.get("task_id")) in candidate_ids
    }
    submitted_events = [event for event in events if event.get("event") == "intake.submitted"]
    reminders = _event_count(events, "intake.reminder")
    if submitted_events:
        deadline_missed = any(
            isinstance(event.get("payload"), Mapping)
            and event["payload"].get("late") is True
            for event in submitted_events
        )
    else:
        # A reminder with no submission is a missed deadline; a developer with
        # no intake activity at all is not on this exception surface.
        deadline_missed = reminders > 0
    delivered_hours: int | float | None = None
    if done_task_ids is not None:
        delivered = 0.0
        for task in non_cancelled:
            if str(task.get("id")) not in done_task_ids:
                continue
            value = task.get("hours_needed")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                delivered += float(value)
        delivered_hours = _clean_number(delivered)
    self_decisions = sum(
        1
        for entry in metadata.get("audit") or []
        if isinstance(entry, Mapping)
        and str(entry.get("action") or "") in SELF_DECISION_ACTIONS
        and normalize_user(entry.get("by")) == normalize_user(metadata.get("developer"))
    )
    return {
        "capacity_hours": _clean_number(metadata.get("capacity_hours")) or 0,
        "planned_hours": _clean_number(metadata.get("planned_hours")) or 0,
        "tasks_planned": len(non_cancelled),
        "tasks_written": len(written),
        "tasks_cancelled": len(tasks) - len(non_cancelled),
        "tasks_carried_in": sum(1 for task in non_cancelled if task.get("origin") == "carried"),
        "tasks_carried_out": approved,
        "tasks_done_from_jira": done_tasks,
        "delivered_hours": delivered_hours,
        "merged_mrs": merged_mrs,
        "self_decisions": self_decisions,
        "intake_submitted_at": submitted_at,
        "intake_lead_hours": _intake_lead_hours(submitted_at, start_date),
        "intake_late": bool(summary.get("intake_late")),
        "intake_reminders": reminders,
        "intake_deadline_missed": deadline_missed,
        "review_rounds": _as_int(summary.get("review_rounds")),
        "review_send_backs": _as_int(summary.get("review_send_backs")),
        "review_edits": _as_int(summary.get("review_edits")),
        "review_escalations": _as_int(summary.get("review_escalations")),
        "review_late_consents": _as_int(summary.get("review_late_consents")),
        "review_consent_wait_hours_total": _payload_sum(
            events, "review.accepted", "consent_wait_hours"
        ),
        "peer_created": _as_int(summary.get("peer_created")),
        "peer_accepted": _as_int(summary.get("peer_accepted")),
        "peer_countered": _as_int(summary.get("peer_countered")),
        "peer_declined": _as_int(summary.get("peer_declined")),
        "peer_expired": _as_int(summary.get("peer_expired")),
        "peer_overridden": _as_int(summary.get("peer_overridden")),
        "peer_response_hours_total": _payload_sum(
            events, "peer.accepted", "response_hours"
        ),
        "adhoc_created": _as_int(summary.get("adhoc_created")),
        "adhoc_approved": _as_int(summary.get("adhoc_approved")),
        "adhoc_sent_back": _as_int(summary.get("adhoc_sent_back")),
        "adhoc_cancelled": _as_int(summary.get("adhoc_cancelled")),
        "carry_candidates": len(carry_candidates),
        "carry_unclarified": len(unclarified),
        "carry_changes_approved": approved,
        "carry_review_missed": bool(_event_count(events, "carry.review_missed")),
        "write_succeeded": _as_int(summary.get("write_succeeded")),
        "write_failed": _as_int(summary.get("write_failed")),
        "write_partial": _as_int(summary.get("write_partial")),
        "write_stuck": _as_int(summary.get("write_stuck")),
        "write_gated": _as_int(summary.get("write_gated")),
        "notify_sent": _as_int(summary.get("notify_sent")),
        "notify_failed": _as_int(summary.get("notify_failed")),
        "notify_skipped": _as_int(summary.get("notify_skipped")),
        "faults_recorded": _as_int(summary.get("faults_recorded")),
    }


def _gather(vault: Path, sprint: str) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    drafts: dict[str, dict[str, Any]] = {}
    for path, metadata in _drafts(vault, sprint):
        name = normalize_user(metadata.get("developer")) or path.stem
        if name:
            drafts[name] = dict(metadata)
    events: dict[str, list[dict[str, Any]]] = defaultdict(list)
    root = root_path(vault)
    if root.is_dir():
        for path in sorted(root.glob("*.yaml")):
            if path.name.startswith(".") or path.name == "fault-proposals.yaml":
                continue
            try:
                document = load_log(path)
            except MetricsError:
                # A corrupt private log never blocks the close; its events are
                # simply absent from the immutable record.
                continue
            subject = normalize_user(document.get("developer")) or path.stem
            for event in document.get("events") or []:
                if isinstance(event, Mapping) and event.get("sprint") == sprint:
                    events[subject].append(dict(event))
    return drafts, {name: list(items) for name, items in events.items()}


def _search_issue_pages(transport: Any, jql: str) -> list[Mapping[str, Any]]:
    issues: list[Mapping[str, Any]] = []
    start = 0
    for _ in range(20):
        if hasattr(transport, "search_page"):
            page = transport.search_page(jql, 50, start)
        else:  # pragma: no cover - the fixture and MCP transports page
            page = transport.search(jql, limit=50)
        batch = page.get("issues") if isinstance(page, Mapping) else None
        if not isinstance(batch, list) or not all(isinstance(item, Mapping) for item in batch):
            raise MetricsError(
                _operator("the Jira search result was not a structured issue list"),
                code="METRICS_INVALID",
            )
        issues.extend(batch)
        total = int(page.get("total") or 0)
        start += len(batch)
        if not batch or start >= total or len(batch) < 50:
            break
    return issues


def _jira_done_tasks(
    vault: Path,
    sprint: str,
    drafts: Mapping[str, Mapping[str, Any]],
    *,
    transport: Any,
    entry: Mapping[str, Any] | None,
) -> tuple[str, list[dict[str, Any]]]:
    """The single close-time Jira read: done keys joined to written tasks."""
    if transport is None:
        return "failed", []
    from . import carry as carry_engine

    sprint_id = (entry or {}).get("jira_sprint_id")
    if sprint_id not in (None, ""):
        jql = f"sprint = {sprint_id} AND statusCategory = Done"
    else:
        jql = f'sprint = "{sprint}" AND statusCategory = Done'
    try:
        issues = _search_issue_pages(transport, jql)
    except Exception:  # noqa: BLE001 - unavailable Jira is a recorded fact
        return "failed", []
    written = carry_engine.written_tasks_by_key(drafts)
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for issue in issues:
        key = str(issue.get("key") or "").strip()
        if not key or key.upper() in seen:
            continue
        joined = written.get(key.upper())
        if joined is None:
            continue
        developer, task = joined
        if not carry_engine.is_done(issue):
            continue
        seen.add(key.upper())
        found.append(
            {
                "developer": normalize_user(developer),
                "task_id": str(task.get("id")),
                "jira_key": key,
            }
        )
    found.sort(key=lambda item: (item["developer"], item["task_id"]))
    return "ok", found


def _team_gitlab_logins(vault: Path) -> dict[str, str]:
    """GitLab login (lowercased) to team username, from the team mapping."""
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
        login = identity.gitlab_username(entry)
        if username and login:
            logins[login.lower()] = normalize_user(username)
    return logins


def _merged_on(value: Any, zone: Any) -> date | None:
    """The local calendar date of an MR's merge timestamp, if parseable."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(zone).date()


def _gitlab_merged_counts(
    vault: Path,
    sprint: str,
    entry: Mapping[str, Any] | None,
    *,
    transport: Any = None,
    projects: Sequence[str] | None = None,
) -> tuple[str, dict[str, int] | None, list[str]]:
    """The one close-time GitLab read: merged MRs per author in the window.

    Returns ``(outcome, counts, warnings)``. ``counts`` is ``None`` whenever the
    count is unknown (skipped or failed); a successful read always returns a
    mapping, with ``0`` for a person who merged nothing.
    """
    try:
        effective = configfile.load_effective(Path(vault)) if (
            projects is None or transport is None
        ) else None
    except Exception as exc:  # noqa: BLE001 - the close is never blocked by config
        return "failed", None, [
            f"خواندن تنظیم GitLab ناموفق ماند ({exc})؛ "
            "ستون merged MRs این اسپرینت خالی می‌ماند و بسته شدن اسپرینت متوقف نمی‌شود"
        ]
    if projects is None:
        projects = tuple(effective.get("gitlab.projects") or ())
    else:
        projects = tuple(str(item) for item in projects if str(item).strip())
    if not projects:
        return "skipped", None, []
    start = _entry_date(entry, "start_date")
    end = _entry_date(entry, "end_date")
    if start is None or end is None or end <= start:
        return "failed", None, [
            f"تاریخ‌های اسپرینت {sprint} برای خواندن MR معتبر نیست؛ "
            "ستون merged MRs این اسپرینت خالی می‌ماند"
        ]
    if transport is None:
        base_url = configfile.expand_env(str(effective.get("gitlab.base_url") or ""))
        transport = gitlab_transport.GitLabTransport(base_url)
    try:
        zone = ZoneInfo(_sprint_timezone_name(vault))
    except Exception:  # noqa: BLE001 - a bad zone name degrades to UTC, never fails
        zone = timezone.utc
    logins = _team_gitlab_logins(vault)
    counts: dict[str, int] = {}
    for project in projects:
        try:
            items = transport.merged_after(
                project, updated_after=f"{start.isoformat()}T00:00:00"
            )
        except Exception as exc:  # noqa: BLE001 - unavailable GitLab is a fact
            return "failed", None, [
                f"خواندن MRهای ادغام‌شده از پروژه `{project}` ناموفق ماند ({exc})؛ "
                "ستون merged MRs این اسپرینت خالی می‌ماند و بسته شدن اسپرینت متوقف نمی‌شود"
            ]
        for item in items:
            merged = _merged_on(item.get("merged_at"), zone)
            if merged is None or not (start <= merged <= end):
                continue
            author = item.get("author")
            login = author.get("username") if isinstance(author, Mapping) else None
            developer = logins.get(str(login).lower()) if login else None
            if developer:
                counts[developer] = counts.get(developer, 0) + 1
    return "ok", counts, []


def _entry_date(entry: Mapping[str, Any] | None, key: str) -> date | None:
    try:
        return date.fromisoformat(str((entry or {}).get(key) or ""))
    except ValueError:
        return None


def _done_events(
    found: Sequence[Mapping[str, Any]],
    *,
    sprint: str,
    sprint_number: int,
    at: str,
) -> list[dict[str, Any]]:
    return [
        make_event(
            event="task.done",
            at=at,
            sprint=sprint,
            sprint_number=sprint_number,
            subject=str(item["developer"]),
            actor="scheduler",
            actor_role="scheduler",
            occurrence_key=str(item["task_id"]),
            task_id=str(item["task_id"]),
            payload={"jira_key": str(item["jira_key"])},
        )
        for item in found
    ]


def _sprint_timezone_name(vault: Path) -> str:
    from . import configfile

    name = configfile.load_effective(Path(vault)).get("sprint.timezone")
    resolved = configfile.expand_env(str(name or ""))
    return resolved or config_schema.DEFAULT_TIMEZONE


def _team_totals(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    team: dict[str, Any] = {"developers": len(rows)}
    for field in COUNTER_FIELDS:
        values = [row.get(field) for row in rows]
        if field in ("intake_late", "intake_deadline_missed", "carry_review_missed"):
            team[field] = _bool_count(values)
        elif field in ("tasks_done_from_jira", "delivered_hours", "merged_mrs"):
            if any(value is None for value in values) and values:
                team[field] = None
            else:
                team[field] = _sum(values)
        else:
            team[field] = _sum(values)
    team["system"] = {
        "late_ticks": 0,
        "catchups": 0,
        "permission_denials": sum(
            int(row.get("_permission_denials") or 0) for row in rows
        ),
        "write_failures": _as_int(team.get("write_failed")),
        "metrics_sync_failures": sum(
            int(row.get("_metrics_sync_failures") or 0) for row in rows
        ),
    }
    for row in rows:
        row.pop("_permission_denials", None)
        row.pop("_metrics_sync_failures", None)
    return team


def _build_snapshot(
    vault: Path,
    *,
    sprint: str,
    now: str,
    entry: Mapping[str, Any] | None,
    jira_read: str,
    done_found: Sequence[Mapping[str, Any]],
    merged_mrs: Mapping[str, int] | None = None,
    gitlab_read: str | None = None,
) -> dict[str, Any] | None:
    drafts, events = _gather(vault, sprint)
    total = sum(len(items) for items in events.values())
    if not total:
        return None
    carry_candidates, carry_proposals, carry_audit = _carry_rows(vault, sprint)
    done_by_dev: dict[str, int] | None = None
    done_ids_by_dev: dict[str, set[str]] | None = None
    if jira_read == "ok":
        done_by_dev = defaultdict(int)
        done_ids_by_dev = defaultdict(set)
        for item in done_found:
            done_by_dev[str(item["developer"])] += 1
            done_ids_by_dev[str(item["developer"])].add(str(item["task_id"]))
    start_date = (entry or {}).get("start_date")
    number = int((entry or {}).get("number") or _sprint_number(vault, sprint))
    rows: list[dict[str, Any]] = []
    names = sorted(set(drafts) | set(events))
    for name in names:
        dev_events = events.get(name, [])
        metadata = drafts.get(name, {})
        dev_candidates = [
            item
            for item in carry_candidates
            if normalize_user(item.get("assignee")) == name
        ]
        dev_candidate_ids = {str(item.get("task_id")) for item in dev_candidates}
        counters = _developer_counters(
            events=dev_events,
            metadata=metadata,
            carry_candidates=dev_candidates,
            carry_proposals=[
                item
                for item in carry_proposals
                if str(item.get("task_id")) in dev_candidate_ids
            ],
            carry_audit=[
                item
                for item in carry_audit
                if str(item.get("task_id")) in dev_candidate_ids
            ],
            done_tasks=(
                int(done_by_dev.get(name, 0)) if jira_read == "ok" and done_by_dev is not None else None
            ),
            done_task_ids=(
                set(done_ids_by_dev.get(name, set()))
                if done_ids_by_dev is not None
                else None
            ),
            merged_mrs=(
                int(merged_mrs.get(name, 0)) if merged_mrs is not None else None
            ),
            start_date=start_date,
        )
        counters["developer"] = name
        counters["display_name"] = str(
            metadata.get("display_name") or (events.get(name) and name) or name
        )
        counters["source_events"] = {
            "count": len(dev_events),
            "first_event_id": str(dev_events[0].get("event_id")) if dev_events else None,
            "last_event_id": str(dev_events[-1].get("event_id")) if dev_events else None,
        }
        counters["_permission_denials"] = _event_count(dev_events, "jira.write.permission_denied")
        counters["_metrics_sync_failures"] = _event_count(
            dev_events, "system.metrics_sync_failed"
        )
        # Keep the row in the contract's order: identity, counters, sources.
        ordered: dict[str, Any] = {
            "developer": counters.pop("developer"),
            "display_name": counters.pop("display_name"),
        }
        ordered.update(counters)
        rows.append(ordered)
    team = _team_totals(rows)
    return {
        "schema_version": SCHEMA_VERSION,
        "template_version": TEMPLATE_VERSION,
        "sprint": sprint,
        "sprint_number": number,
        "start_date": start_date,
        "end_date": (entry or {}).get("end_date"),
        "method": (entry or {}).get("method") or "scrum",
        "timezone": (entry or {}).get("timezone") or _sprint_timezone_name(vault),
        "generated_at": now,
        "generated_by": AGENT_NAME,
        "event_count": total,
        "jira_read": jira_read,
        "gitlab_read": gitlab_read,
        "team": team,
        "developers": rows,
    }


def write_snapshot(
    vault: Path,
    *,
    sprint: str,
    now: str,
    transport: Any = None,
    merged_mrs: Mapping[str, int] | None = None,
    gitlab_transport: Any = None,
    gitlab_projects: Sequence[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Write the immutable close snapshot once; zero events writes nothing.

    ``merged_mrs`` is for callers that already have the count; otherwise the
    GitLab read runs here, records its outcome beside ``jira_read``, and never
    turns an unavailable source into a zero or a failed close.
    """
    path = snapshot_path(vault, sprint)
    if path.is_file():
        # A crash between the snapshot and the series leaves the series short.
        # Completing it from the stored snapshot is idempotent and is not a
        # historical recalculation: the close is finished, nothing is replayed.
        # Broad on purpose: the snapshot write already froze the record, and no
        # exception from repairing the derived series may turn a finished close
        # into a failure the caller would retry.
        try:
            stored = load_snapshot(vault, sprint)
            if stored is not None:
                write_series(vault, stored)
        except Exception:  # noqa: BLE001 - a series failure never blocks the close
            pass
        raise MetricsError(
            _operator(f"the sprint snapshot for {sprint} is already written"),
            code="SNAPSHOT_ALREADY_WRITTEN",
            details={"sprint": sprint, "path": str(path)},
        )
    drafts, events = _gather(vault, sprint)
    total = sum(len(items) for items in events.values())
    if not total:
        return {
            "sprint": sprint,
            "written": False,
            "reason": "zero_events",
            "path": str(path),
            "dry_run": dry_run,
        }
    entry = _registry_entry(vault, sprint) or {}
    if merged_mrs is not None:
        gitlab_read, gitlab_warnings = "ok", []
    else:
        gitlab_read, merged_mrs, gitlab_warnings = _gitlab_merged_counts(
            vault,
            sprint,
            entry,
            transport=gitlab_transport,
            projects=gitlab_projects,
        )
    jira_read, done_found = _jira_done_tasks(
        vault, sprint, drafts, transport=transport, entry=entry
    )
    snapshot = _build_snapshot(
        vault,
        sprint=sprint,
        now=now,
        entry=entry,
        jira_read=jira_read,
        done_found=done_found,
        merged_mrs=merged_mrs,
        gitlab_read=gitlab_read,
    )
    if snapshot is None:
        return {
            "sprint": sprint,
            "written": False,
            "reason": "zero_events",
            "path": str(path),
            "dry_run": dry_run,
        }
    if dry_run:
        return {
            "sprint": sprint,
            "written": False,
            "reason": "dry_run",
            "path": str(path),
            "snapshot": snapshot,
            "gitlab_read": gitlab_read,
            "warnings": gitlab_warnings,
            "dry_run": True,
        }
    if jira_read == "ok" and done_found:
        number = int(snapshot.get("sprint_number") or 0)
        try:
            append_events(
                vault,
                _done_events(
                    done_found,
                    sprint=sprint,
                    sprint_number=number,
                    at=now,
                ),
            )
            # The task.done events are part of the sprint record.
            refreshed = _build_snapshot(
                vault,
                sprint=sprint,
                now=now,
                entry=entry,
                jira_read=jira_read,
                done_found=done_found,
                merged_mrs=merged_mrs,
                gitlab_read=gitlab_read,
            )
            if refreshed is not None:
                snapshot = refreshed
        except Exception:  # noqa: BLE001 - the snapshot still records the read
            # Broad on purpose: the Jira read already happened and its outcome
            # is what the snapshot must record; a failure replaying task.done
            # events into the logs must not abort or change the close.
            pass
    with locking.lock_for(path):
        if path.is_file():
            raise MetricsError(
                _operator(f"the sprint snapshot for {sprint} is already written"),
                code="SNAPSHOT_ALREADY_WRITTEN",
                details={"sprint": sprint, "path": str(path)},
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic.atomic_write_text(
            path,
            yaml.safe_dump(
                snapshot, sort_keys=False, allow_unicode=True, default_flow_style=False
            ),
        )
    # The per-person series is written at the same close and never pruned.
    # Broad on purpose: the snapshot is on disk, so a derived-series write of
    # any failure class must be reported as an empty append, never as a failed
    # close that the caller would retry against an immutable file.
    series_written: dict[str, Any] = {"sprint": sprint, "appended": {}}
    try:
        series_written = write_series(vault, snapshot)
    except Exception:  # noqa: BLE001 - a series failure never fails the close
        series_written["appended"] = {}
    return {
        "sprint": sprint,
        "written": True,
        "path": str(path),
        "event_count": snapshot.get("event_count"),
        "jira_read": snapshot.get("jira_read"),
        "gitlab_read": snapshot.get("gitlab_read"),
        "series": series_written.get("appended") or {},
        "warnings": gitlab_warnings,
        "dry_run": False,
    }


# ── Manager queries and report renders (counters now, ratios at render) ─────


def _ratios(capacity: Any, planned: Any) -> dict[str, Any]:
    cap = float(capacity or 0)
    plan = float(planned or 0)
    return {
        "utilization_pct": round(plan / cap * 100.0, 1) if cap else None,
        "headroom_hours": _clean_number(cap - plan),
        "gap_hours": _clean_number(max(0.0, plan - cap)),
    }


def _draft_for(vault: Path, sprint: str, developer: str) -> dict[str, Any] | None:
    for path, metadata in _drafts(vault, sprint):
        if (normalize_user(metadata.get("developer")) or path.stem) == developer:
            return dict(metadata)
    return None


def _live_snapshot(vault: Path, sprint: str, *, now: str) -> dict[str, Any] | None:
    drafts, events = _gather(vault, sprint)
    if not events and not drafts:
        return None
    done_found: list[dict[str, Any]] = []
    for developer, items in events.items():
        for event in items:
            if event.get("event") != "task.done":
                continue
            payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
            done_found.append(
                {
                    "developer": developer,
                    "task_id": str(event.get("task_id") or payload.get("task_id") or ""),
                    "jira_key": str(payload.get("jira_key") or ""),
                }
            )
    entry = _registry_entry(vault, sprint) or {}
    snapshot = _build_snapshot(
        vault,
        sprint=sprint,
        now=now,
        entry=entry,
        jira_read="ok",
        done_found=done_found,
    )
    return snapshot


def default_sprint(vault: Path) -> str | None:
    entries = _registry_sprints(vault)
    if entries:
        return str(max(entries, key=lambda item: int(item.get("number") or 0)).get("name"))
    root = Path(vault) / SPRINT_ROOT
    if root.is_dir():
        folders = sorted(path.name for path in root.iterdir() if path.is_dir())
        if folders:
            return folders[-1]
    return None


def sprint_metrics(vault: Path, sprint: str, *, now: str | None = None) -> dict[str, Any]:
    """Snapshot if present, else the current log; never invents a ratio."""
    resolved = resolve_sprint(vault, sprint) or str(sprint)
    snapshot = load_snapshot(vault, resolved)
    source = "snapshot"
    if snapshot is None:
        snapshot = _live_snapshot(vault, resolved, now=now or _now())
        source = "log"
    if snapshot is None:
        raise MetricsError(
            language.failure(
                f"برای اسپرینت {resolved} متریکی ثبت نشده است",
                "نام اسپرینت را بررسی کنید یا پس از ثبت رویدادها دوباره بزنید",
            ),
            code="METRICS_NOT_FOUND",
            details={"sprint": resolved},
        )
    team = dict(snapshot.get("team") or {})
    data = {
        "sprint": snapshot.get("sprint") or resolved,
        "sprint_number": snapshot.get("sprint_number"),
        "start_date": snapshot.get("start_date"),
        "end_date": snapshot.get("end_date"),
        "method": snapshot.get("method"),
        "timezone": snapshot.get("timezone"),
        "generated_at": snapshot.get("generated_at"),
        "event_count": snapshot.get("event_count"),
        "jira_read": snapshot.get("jira_read"),
        "gitlab_read": snapshot.get("gitlab_read"),
        "source": source,
        "team": team,
        "team_ratios": _ratios(team.get("capacity_hours"), team.get("planned_hours")),
        "developers": [],
    }
    for row in snapshot.get("developers") or []:
        if not isinstance(row, Mapping):
            continue
        item = dict(row)
        item["ratios"] = _ratios(item.get("capacity_hours"), item.get("planned_hours"))
        item["series"] = None
        data["developers"].append(item)
    # Leadership rows read the append-only series when the sprint has one; the
    # snapshot/log counters stay in the row for a sprint closed before the
    # series existed. Nothing is recalculated.
    points = series_for_sprint(vault, str(data["sprint"]))
    if points:
        for item in data["developers"]:
            point = points.get(normalize_user(item.get("developer")))
            if point is not None:
                item["series"] = point
    data["pending_proposals"] = pending_proposals(vault)
    return data


# ── Two audiences: totals to town-square, rows to leadership (D5) ───────────
#
# One read feeds two renderers. ``render_team_digest(totals)`` is never handed
# the per-person rows and refuses any key outside the aggregate whitelist;
# ``render_lead_digest(totals, rows)`` is the admin-only table. All copy is a
# fixed Persian template rendered from code — the model picks nothing.

TEAM_FLOOR = 3
DIGEST_SNAPSHOT = "team-digest.yaml"
DIGEST_RELATIVE = "01_Sprints/{sprint}/planning/" + DIGEST_SNAPSHOT
DIGEST_LOCK_RELATIVE = "01_Sprints/{sprint}/planning/.locks/team-digest.lock"

TEAM_TOTALS_FIELDS = (
    "sprint",
    "sprint_number",
    "day",
    "days",
    "days_remaining",
    "active_developers",
    "committed_tasks",
    "done_tasks",
    "committed_hours",
    "delivered_hours",
    "remaining_hours",
    "added_tasks",
    "carried_tasks",
    "focus",
)

# A totals mapping is aggregates only. Any of these keys means a caller tried
# to hand the team renderer something person-shaped, so it fails closed.
TEAM_FORBIDDEN_FIELDS = frozenset(
    {
        "rows",
        "developers",
        "developer",
        "display_name",
        "username",
        "usernames",
        "names",
        "people",
        "subject",
        "ranking",
        "rank",
        "average",
        "avg",
        "trend",
        "delta",
        "per_developer",
    }
)

# A team post may not point into the vault or name a runtime record.
_TEAM_LEAK = re.compile(
    r"(01_Sprints/|02_Daily_Reports/|https?://|\b\w[\w.-]*-T\d+\b|:R\d+\b|\.md\b)"
)

TEAM_DIGEST_FOCUS = {
    "first_day": "امروز روز نخست اسپرینت است.",
    "close_soon": "کمتر از دو روز کاری تا پایان اسپرینت مانده است.",
    "last_day": "امروز آخرین روز اسپرینت است.",
}

TEAM_DIGEST_HEADER = "🌱 **{sprint} · روز {day} از {days} · {days_remaining} روز باقی‌مانده**"
TEAM_DIGEST_COMMITMENT = "تعهد: {committed_tasks} تسک · انجام‌شده: {done_tasks} تسک"
TEAM_DIGEST_HOURS = (
    "ساعت تعهد: {committed_hours} · ساعت تحویل‌شده: {delivered_hours} · "
    "ساعت باقی‌مانده: {remaining_hours}"
)
TEAM_DIGEST_MOVEMENT = "افزوده‌شده: {added_tasks} · منتقل‌شده: {carried_tasks}"
TEAM_DIGEST_FLOOR_NOTE = (
    "جمع تیمی برای {active_developers} توسعه‌دهنده فعال؛ "
    "هیچ عدد فردی در این کانال منتشر نمی‌شود."
)
TEAM_END_SUMMARY = (
    "جمع تیمی: {committed_tasks} تسک تعهد · {done_tasks} تسک انجام‌شده · "
    "{remaining_hours} باقی‌مانده"
)

LEAD_HEADING = "## متریک‌های تیم (مدیریتی)"
LEAD_NOTE = (
    "اسپرینت {sprint} · {active_developers} توسعه‌دهنده · "
    "مرتب بر اساس نام کاربری؛ بدون رتبه‌بندی، بدون مقایسه و بدون روند."
)
LEAD_TABLE_HEADER = (
    "| نام کاربری | برنامه‌ریزی‌شده | انجام‌شده | ساعت تعهد | ساعت تحویل | MR ادغام‌شده |"
)
LEAD_TABLE_RULE = "|---|---|---|---|---|---|"
LEAD_TOTALS_NOTE = "جمع تیم: {committed_tasks} تسک تعهد · {done_tasks} تسک انجام‌شده · ساعت باقی‌مانده {remaining_hours}"


def _fa_hours(value: Any) -> str:
    number = _clean_number(value)
    if number is None:
        return "—"
    if float(number).is_integer():
        return f"{int(number)} ساعت"
    return f"{number} ساعت"


def _check_team_totals(totals: Mapping[str, Any]) -> None:
    """Fail closed on a non-aggregate or unknown key, before any rendering."""
    if not isinstance(totals, Mapping):
        raise MetricsError(
            _operator("the team digest needs an aggregate totals mapping"),
            code="METRICS_INVALID",
        )
    forbidden = sorted(str(key) for key in totals if key in TEAM_FORBIDDEN_FIELDS)
    if forbidden:
        raise MetricsError(
            _operator("the team digest never receives per-person rows"),
            code="METRICS_INVALID",
            details={"forbidden": forbidden},
        )
    unknown = sorted(str(key) for key in totals if key not in TEAM_TOTALS_FIELDS)
    if unknown:
        raise MetricsError(
            _operator("the team digest accepts only the aggregate totals whitelist"),
            code="METRICS_INVALID",
            details={"unknown": unknown},
        )
    if _as_int(totals.get("active_developers")) < TEAM_FLOOR:
        raise MetricsError(
            _operator("no numeric team figure is published below three active developers"),
            code="TEAM_DIGEST_BELOW_FLOOR",
            details={"active_developers": totals.get("active_developers")},
        )


def _team_leak_check(text: str) -> None:
    match = _TEAM_LEAK.search(str(text or ""))
    if match:
        raise MetricsError(
            _operator("the team digest may not carry a vault path or a record id"),
            code="METRICS_INVALID",
            details={"match": match.group(0)},
        )


def render_team_digest(totals: Mapping[str, Any]) -> str:
    """The town-square digest: aggregate totals only, fixed Persian template.

    The signature takes the totals mapping alone. It is never handed the rows,
    refuses a person-shaped key, refuses to render below the floor, and scans
    its own output for a vault reference.
    """
    _check_team_totals(totals)
    done = totals.get("done_tasks")
    lines = [
        TEAM_DIGEST_HEADER.format(
            sprint=totals.get("sprint"),
            day=_as_int(totals.get("day")),
            days=_as_int(totals.get("days")),
            days_remaining=_as_int(totals.get("days_remaining")),
        ),
        TEAM_DIGEST_COMMITMENT.format(
            committed_tasks=_as_int(totals.get("committed_tasks")),
            done_tasks="—" if done is None else str(_as_int(done)),
        ),
        TEAM_DIGEST_HOURS.format(
            committed_hours=_fa_hours(totals.get("committed_hours")),
            delivered_hours=_fa_hours(totals.get("delivered_hours")),
            remaining_hours=_fa_hours(totals.get("remaining_hours")),
        ),
        TEAM_DIGEST_MOVEMENT.format(
            added_tasks=_as_int(totals.get("added_tasks")),
            carried_tasks=_as_int(totals.get("carried_tasks")),
        ),
        TEAM_DIGEST_FLOOR_NOTE.format(
            active_developers=_as_int(totals.get("active_developers"))
        ),
    ]
    focus = TEAM_DIGEST_FOCUS.get(str(totals.get("focus") or ""))
    if focus:
        lines.append(focus)
    text = "\n".join(lines)
    _team_leak_check(text)
    return text


def render_team_summary(totals: Mapping[str, Any]) -> str:
    """One aggregate line for an end-of-sprint post; same guards, same floor."""
    _check_team_totals(totals)
    done = totals.get("done_tasks")
    text = TEAM_END_SUMMARY.format(
        committed_tasks=_as_int(totals.get("committed_tasks")),
        done_tasks="—" if done is None else str(_as_int(done)),
        remaining_hours=_fa_hours(totals.get("remaining_hours")),
    )
    _team_leak_check(text)
    return text


def render_lead_digest(
    totals: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]
) -> str:
    """The leadership digest: the full per-developer table, unranked.

    The series supplies planned, done, committed hours, delivered hours and
    merged MRs when the sprint has a point; otherwise the row's own counters.
    Rows are ordered by username. No delta, no ranking, no ``who improved``.
    """
    items = [row for row in rows if isinstance(row, Mapping)]
    items.sort(key=lambda item: normalize_user(item.get("developer")) or "")
    lines = [
        LEAD_HEADING,
        "",
        LEAD_NOTE.format(
            sprint=totals.get("sprint"),
            active_developers=_as_int(totals.get("active_developers")),
        ),
        "",
        LEAD_TABLE_HEADER,
        LEAD_TABLE_RULE,
    ]
    for row in items:
        point = row.get("series") if isinstance(row.get("series"), Mapping) else {}
        planned = point.get("tasks_planned", row.get("tasks_planned"))
        done = point.get("tasks_done", row.get("tasks_done_from_jira"))
        committed = point.get("committed_hours", row.get("planned_hours"))
        delivered = point.get("delivered_hours", row.get("delivered_hours"))
        merged = point.get("merged_mrs", row.get("merged_mrs"))
        lines.append(
            "| "
            + " | ".join(
                (
                    str(normalize_user(row.get("developer")) or "—"),
                    str(_as_int(planned)),
                    "—" if done is None else str(_as_int(done)),
                    _hours_text(committed),
                    "—" if delivered is None else _hours_text(delivered),
                    "—" if merged is None else str(_as_int(merged)),
                )
            )
            + " |"
        )
    lines.extend(
        [
            "",
            LEAD_TOTALS_NOTE.format(
                committed_tasks=_as_int(totals.get("committed_tasks")),
                done_tasks=_as_int(totals.get("done_tasks")),
                remaining_hours=_fa_hours(totals.get("remaining_hours")),
            ),
        ]
    )
    return "\n".join(lines)


def _date_or_none(value: Any) -> Any:
    from datetime import date

    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _is_working_day(vault: Path, sprint: str, day: Any) -> bool:
    from . import capacity

    config = capacity.load_config(capacity.resolve_config_path(Path(vault)))
    calendar = capacity.load_calendar(Path(vault), sprint)
    names = tuple(calendar.workdays or config.workdays)
    if capacity._weekday_name(day) not in names:
        return False
    for holiday in calendar.team_holidays:
        if _date_or_none(holiday.get("date")) != day:
            continue
        hours = holiday.get("hours")
        if hours is None or float(hours) > 0:
            return False
    return True


def _digest_focus(day: int, days: int) -> str:
    if days and day == 1:
        return "first_day"
    if days and day >= days:
        return "last_day"
    if days and days - day <= 2:
        return "close_soon"
    return ""


def digest_totals(
    vault: Path, sprint: str, *, now: datetime
) -> dict[str, Any]:
    """Build the whitelisted aggregate totals from the one metrics read."""
    resolved = resolve_sprint(vault, sprint) or str(sprint)
    view = sprint_metrics(vault, resolved, now=now.isoformat())
    return _totals_from_view(vault, view, now)


def _activity_day(value: Any) -> Any:
    """The calendar day of a stored timestamp, never a guessed one."""
    from datetime import date

    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(text)
        except (TypeError, ValueError):
            return None


def _active_developers_on(
    vault: Path, sprint: str, rows: Sequence[Mapping[str, Any]], day: Any
) -> int:
    """Developers whose own activity is dated ``day``; a sprint count is not a day count.

    D5's floor is about the people active that day, not the roster. The events
    and the Draft task edits are the stored evidence; a stored snapshot that no
    longer carries them counts as inactive rather than publishing below the
    floor.
    """
    drafts, events = _gather(vault, sprint)
    active: set[str] = set()
    for developer, items in events.items():
        if any(
            isinstance(item, Mapping) and _activity_day(item.get("at")) == day
            for item in items
        ):
            active.add(normalize_user(developer))
    for developer, metadata in drafts.items():
        if _activity_day(metadata.get("updated_at")) == day:
            active.add(normalize_user(developer))
            continue
        for task in metadata.get("tasks") or []:
            if isinstance(task, Mapping) and _activity_day(task.get("updated_at")) == day:
                active.add(normalize_user(developer))
                break
    known = {normalize_user(row.get("developer")) for row in rows}
    return len(active & known)


def _totals_from_view(
    vault: Path, view: Mapping[str, Any], now: datetime
) -> dict[str, Any]:
    resolved = str(view.get("sprint") or "")
    team = dict(view.get("team") or {})
    entry = _registry_entry(vault, resolved) or {}
    start = _date_or_none(entry.get("start_date") or view.get("start_date"))
    end = _date_or_none(entry.get("end_date") or view.get("end_date"))
    today = now.date()
    days = (end - start).days + 1 if start is not None and end is not None else 0
    day = 0
    days_remaining = 0
    if start is not None and days > 0:
        day = max(1, min(days, (today - start).days + 1))
        days_remaining = max(0, days - day)
    rows = [row for row in view.get("developers") or [] if isinstance(row, Mapping)]
    committed_tasks = _as_int(team.get("tasks_planned"))
    carried_tasks = _as_int(team.get("tasks_carried_in"))
    committed_hours = _clean_number(team.get("planned_hours")) or 0
    delivered = _clean_number(team.get("delivered_hours"))
    remaining = (
        _clean_number(max(0.0, float(committed_hours) - float(delivered)))
        if delivered is not None
        else None
    )
    return {
        "sprint": str(view.get("sprint") or resolved),
        "sprint_number": view.get("sprint_number"),
        "day": day,
        "days": days,
        "days_remaining": days_remaining,
        "active_developers": _active_developers_on(vault, resolved, rows, today),
        "committed_tasks": committed_tasks,
        "done_tasks": team.get("tasks_done_from_jira"),
        "committed_hours": committed_hours,
        "delivered_hours": delivered,
        "remaining_hours": remaining,
        "added_tasks": max(0, committed_tasks - carried_tasks),
        "carried_tasks": carried_tasks,
        "focus": _digest_focus(day, days),
    }


def _digest_signature(totals: Mapping[str, Any]) -> str:
    """What changed since the last digest — deliberately not the day counter."""
    payload = json.dumps(
        [
            totals.get("sprint_number"),
            totals.get("committed_tasks"),
            totals.get("done_tasks"),
            totals.get("committed_hours"),
            totals.get("delivered_hours"),
            totals.get("remaining_hours"),
            totals.get("added_tasks"),
            totals.get("carried_tasks"),
            totals.get("active_developers"),
        ],
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def team_digest(
    vault: Path, *, sprint: str | None = None, now: datetime
) -> dict[str, Any]:
    """Decide whether the configured-hour digest fires, then render totals only."""
    name = resolve_sprint(vault, sprint) if sprint else default_sprint(vault)
    if not name:
        return {"render": False, "reason": "no_sprint", "sprint": None, "text": ""}
    if now.hour < digest_hour(vault):
        return {
            "render": False,
            "reason": "before_hour",
            "sprint": name,
            "text": "",
        }
    try:
        view = sprint_metrics(vault, name, now=now.isoformat())
    except MetricsError as exc:
        if exc.code == "METRICS_NOT_FOUND":
            return {"render": False, "reason": "empty", "sprint": name, "text": ""}
        raise
    rows = [row for row in view.get("developers") or [] if isinstance(row, Mapping)]
    if not rows or not _as_int(view.get("event_count")):
        return {"render": False, "reason": "empty", "sprint": name, "text": ""}
    if not _is_working_day(vault, name, now.date()):
        return {
            "render": False,
            "reason": "non_working_day",
            "sprint": name,
            "text": "",
        }
    totals = digest_totals(vault, name, now=now)
    if _as_int(totals.get("active_developers")) < TEAM_FLOOR:
        return {
            "render": False,
            "reason": "below_floor",
            "sprint": name,
            "totals": totals,
            "text": "",
        }
    text = render_team_digest(totals)
    return {
        "render": True,
        "reason": "ready",
        "sprint": name,
        "totals": totals,
        "signature": _digest_signature(totals),
        "text": text,
    }


# ── The digest delivery ledger: loud failure, retry, adopt, no fallback ─────


def digest_path(vault: Path, sprint: str) -> Path:
    return Path(vault) / DIGEST_RELATIVE.format(sprint=sprint)


def load_digest(vault: Path, sprint: str) -> dict[str, Any]:
    path = digest_path(vault, sprint)
    if not path.is_file():
        return {"schema_version": 1, "sprint": sprint, "deliveries": []}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise MetricsError(
            _operator(f"cannot read the team-digest ledger {path}: {exc}"),
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        ) from exc
    if not isinstance(raw, Mapping):
        raise MetricsError(
            _operator(f"the team-digest ledger {path} must be a mapping"),
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        )
    document = dict(raw)
    document.setdefault("schema_version", 1)
    document.setdefault("sprint", sprint)
    deliveries = document.get("deliveries")
    if deliveries is None:
        document["deliveries"] = []
    elif not isinstance(deliveries, list):
        raise MetricsError(
            _operator(f"the team-digest ledger {path} has a malformed deliveries list"),
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        )
    return document


def _save_digest(vault: Path, sprint: str, document: Mapping[str, Any]) -> None:
    path = digest_path(vault, sprint)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic.atomic_write_text(
        path,
        yaml.safe_dump(
            dict(document), sort_keys=False, allow_unicode=True, default_flow_style=False
        ),
    )


def _digest_key(sprint: str, day: Any) -> str:
    return f"{sprint}:{day.isoformat()}"


def _digest_failure_text(channel: str, error: str) -> str:
    problem = f"the team digest post to channel {channel!r} failed: {error}"
    action = (
        "عضویت ربات در کانال تیم و مقدار `MM_TEAM_CHANNEL` را بررسی کنید؛ "
        "ارسال بعدی دوباره تلاش می‌کند و جای دیگری ارسال نمی‌شود"
    )
    return language.failure(problem, action, reader="operator")


def deliver_team_digest(
    vault: Path,
    *,
    sprint: str | None = None,
    now: datetime,
    transport: Any,
    env: Mapping[str, str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Post the totals digest once per day, loudly, with no silent fallback."""
    state = team_digest(vault, sprint=sprint, now=now)
    name = str(state.get("sprint") or "")
    if not state.get("render"):
        return {
            "status": "skipped",
            "reason": state.get("reason"),
            "sprint": name or None,
            "text": "",
            "deliveries": [],
        }
    key = _digest_key(name, now.date())
    signature = str(state.get("signature") or "")
    lock_path = Path(vault) / DIGEST_LOCK_RELATIVE.format(sprint=name)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with locking.FileLock(digest_path(vault, name), path=lock_path):
        document = load_digest(vault, name)
        deliveries = [
            dict(item)
            for item in document.get("deliveries") or []
            if isinstance(item, Mapping)
        ]
        entry = next((item for item in deliveries if item.get("key") == key), None)
        if entry is not None and entry.get("state") == "sent":
            return {
                "status": "already_sent",
                "reason": "sent",
                "sprint": name,
                "text": "",
                "message_id": entry.get("message_id"),
                "deliveries": deliveries,
            }
        last = next(
            (item for item in reversed(deliveries) if item.get("state") == "sent"),
            None,
        )
        if entry is None and last is not None and last.get("signature") == signature:
            return {
                "status": "skipped",
                "reason": "no_change",
                "sprint": name,
                "text": "",
                "deliveries": deliveries,
            }
        if entry is None:
            entry = {
                "key": key,
                "at": now.replace(microsecond=0).isoformat(),
                "state": "pending",
                "attempts": 0,
                "message_id": None,
                "channel": None,
                "channel_id": None,
                "last_error": None,
                "signature": signature,
            }
            deliveries.append(entry)
        entry["attempts"] = int(entry.get("attempts") or 0) + 1
        entry["last_attempt_at"] = now.replace(microsecond=0).isoformat()
        entry["signature"] = signature
        if dry_run:
            # A rehearsal writes nothing, not even a ledger row.
            return {
                "status": "planned",
                "reason": "dry_run",
                "sprint": name,
                "text": state.get("text"),
                "deliveries": deliveries,
            }
        if entry.get("message_id"):
            # A prior attempt already posted; adopt it instead of duplicating.
            entry.update(state="sent", last_error=None)
            document["deliveries"] = deliveries
            _save_digest(vault, name, document)
            return {
                "status": "adopted",
                "reason": "post_exists",
                "sprint": name,
                "text": "",
                "message_id": entry.get("message_id"),
                "deliveries": deliveries,
            }
        entry["state"] = "sending"
        document["deliveries"] = deliveries
        _save_digest(vault, name, document)
        channel = ""
        try:
            channel = str(transport.resolve_team_channel())
        except Exception as exc:  # noqa: BLE001 - a missing channel is the failure
            channel = ""
            error = str(exc)
        else:
            error = ""
        if not error:
            try:
                post = transport.send_team(str(state.get("text") or ""))
            except Exception as exc:  # noqa: BLE001 - the failure is the loud row
                error = str(exc)
            else:
                entry.update(
                    state="sent",
                    message_id=str(post.get("id")),
                    channel_id=str(post.get("channel_id") or ""),
                    channel=channel,
                    last_error=None,
                    sent_at=now.replace(microsecond=0).isoformat(),
                )
                document["deliveries"] = deliveries
                _save_digest(vault, name, document)
                return {
                    "status": "sent",
                    "reason": "posted",
                    "sprint": name,
                    "text": state.get("text"),
                    "message_id": entry.get("message_id"),
                    "deliveries": deliveries,
                }
        entry.update(
            state="failed",
            channel=channel or None,
            last_error=error,
            fix="MM_TEAM_CHANNEL resolves to a channel the bot may post in",
        )
        document["deliveries"] = deliveries
        _save_digest(vault, name, document)
        dms: list[dict[str, Any]] = []
        if transport is not None:
            message = _digest_failure_text(channel or "team", error)
            for admin in rbac.admins(dict(env) if env is not None else None):
                record = {"recipient": admin, "status": "failed"}
                try:
                    post = transport.send_dm(admin, message)
                except Exception as exc:  # noqa: BLE001 - a failed DM is reported
                    record["error"] = str(exc)
                else:
                    record.update(status="sent", message_id=post.get("id"))
                dms.append(record)
        return {
            "status": "failed",
            "reason": "team_channel_unavailable",
            "sprint": name,
            "text": "",
            "error": error,
            "attempts": entry.get("attempts"),
            "admins": dms,
            "deliveries": deliveries,
        }


def pending_proposals(vault: Path) -> dict[str, Any]:
    """The admin-only proposal section, owned by the fault ledger."""
    path = root_path(vault) / "fault-proposals.yaml"
    if not path.is_file():
        return {"available": False, "items": [], "note": "دفتر ایرادها نصب نشده است"}
    try:
        from . import faults

        result = faults.pending(vault)
    except Exception:  # noqa: BLE001 - the report never invents a proposal
        return {"available": False, "items": [], "note": "دفتر ایرادها خوانا نیست"}
    return {"available": True, "items": list(result.get("items") or [])}


def manager_user_view(
    vault: Path,
    *,
    user: str,
    sprint: str | None = None,
    last: int = 3,
    include_events: bool = False,
) -> dict[str, Any]:
    username = _safe_user(user)
    resolved = _resolve_log(vault, username)
    if resolved is None:
        raise MetricsError(
            language.failure(
                f"برای {username} دفتر متریکی وجود ندارد",
                "نام کاربری را بررسی کنید یا از ادمین بخواهید نگاشت تیم را اصلاح کند",
            ),
            code="METRICS_NOT_FOUND",
            details={"user": username, "path": str(log_path(vault, username))},
        )
    developer, path = resolved
    document = load_log(path, developer=developer)
    all_events = _events_for(document, None)
    if sprint is not None:
        selected = [item for item in _sprints_in(document) if item[0] == sprint]
        if not selected:
            selected = [(str(sprint), _sprint_number(vault, str(sprint)))]
    else:
        selected = _sprints_in(document)[: max(0, int(last))]
    sprints: list[dict[str, Any]] = []
    for sprint_name, number in selected:
        snapshot = load_snapshot(vault, sprint_name)
        row = None
        if snapshot is not None:
            row = next(
                (
                    item
                    for item in snapshot.get("developers") or []
                    if isinstance(item, Mapping)
                    and normalize_user(item.get("developer")) == developer
                ),
                None,
            )
        if row is not None:
            events = _events_for(document, sprint_name)
            summary = summarize(events)
            counters = {key: row.get(key) for key in COUNTER_FIELDS}
            sprints.append(
                {
                    "sprint": sprint_name,
                    "sprint_number": number,
                    "events": int((row.get("source_events") or {}).get("count") or 0),
                    "source": "snapshot",
                    "counters": counters,
                    "ratios": _ratios(row.get("capacity_hours"), row.get("planned_hours")),
                    "jira_read": snapshot.get("jira_read"),
                    "event_counts": summary["counters"],
                    "summary": summary["summary"],
                }
            )
            continue
        events = _events_for(document, sprint_name)
        summary = summarize(events)
        draft = _draft_for(vault, sprint_name, developer) or {}
        counters = {
            "capacity_hours": _clean_number(draft.get("capacity_hours")) or 0,
            "planned_hours": _clean_number(draft.get("planned_hours")) or 0,
        }
        counters.update(summary["summary"])
        sprints.append(
            {
                "sprint": sprint_name,
                "sprint_number": number,
                "events": len(events),
                "source": "log",
                "counters": counters,
                "ratios": _ratios(counters.get("capacity_hours"), counters.get("planned_hours")),
                "event_counts": summary["counters"],
                "summary": summary["summary"],
            }
        )
    data: dict[str, Any] = {
        "developer": document.get("developer") or developer,
        "display_name": document.get("display_name"),
        "aliases": list(document.get("aliases") or []),
        "sprints": sprints,
        "faults": _faults(all_events),
        "event_count": len(all_events),
        "pending_proposals": pending_proposals(vault),
        "team_channel_posts": 0,
    }
    if include_events:
        data["events"] = all_events
    return data


def team_view(
    vault: Path, *, sprint: str | None = None, now: str | None = None
) -> dict[str, Any]:
    name = resolve_sprint(vault, sprint) if sprint else default_sprint(vault)
    if not name:
        raise MetricsError(
            language.failure(
                "اسپرینتی برای گزارش وجود ندارد",
                "نام اسپرینت را با `--sprint` بفرستید یا از ادمین بخواهید اسپرینت را ثبت کند",
            ),
            code="METRICS_NOT_FOUND",
            details={"sprint": None},
        )
    return sprint_metrics(vault, name, now=now)


def _daily_deltas(
    vault: Path, sprint: str, *, now: datetime, window_hours: int = DAILY_WINDOW_HOURS
) -> dict[str, Any]:
    start = now - timedelta(hours=window_hours)
    deltas: Counter = Counter()
    root = root_path(vault)
    if root.is_dir():
        for path in sorted(root.glob("*.yaml")):
            if path.name.startswith(".") or path.name == "fault-proposals.yaml":
                continue
            try:
                document = load_log(path)
            except MetricsError:
                continue
            for event in document.get("events") or []:
                if not isinstance(event, Mapping) or event.get("sprint") != sprint:
                    continue
                try:
                    at = datetime.fromisoformat(
                        str(event.get("at") or "").replace("Z", "+00:00")
                    )
                except ValueError:
                    continue
                if at.tzinfo is None:
                    at = at.replace(tzinfo=now.tzinfo)
                if not start <= at <= now:
                    continue
                name = str(event.get("event") or "")
                mapped = SUMMARY_MAP.get(name)
                if mapped:
                    deltas[mapped] += 1
                elif name == "task.done":
                    deltas["tasks_done_from_jira"] += 1
    return {key: int(deltas.get(key, 0)) for key in COUNTER_TO_EVENT}


def crossed_signals(row: Mapping[str, Any]) -> list[str]:
    signals: list[str] = []
    if row.get("intake_deadline_missed") is True or row.get("intake_late") is True:
        signals.append("مهلت دریافت از دست رفته")
    if _as_int(row.get("review_escalations")) >= 1:
        signals.append("بازبینی ارجاع شده")
    if _as_int(row.get("review_send_backs")) >= 2:
        signals.append("بازگشت برای اصلاح ≥ 2")
    if _as_int(row.get("peer_expired")) >= 1:
        signals.append("درخواست همتا منقضی")
    if row.get("carry_review_missed") is True or _as_int(row.get("carry_unclarified")) >= 1:
        signals.append("انتقال در انتظار شفاف‌سازی")
    if _as_int(row.get("write_stuck")) >= 1:
        signals.append("نوشتن گیرکرده")
    if _as_int(row.get("faults_recorded")) >= 1:
        signals.append("ایراد ثبت‌شده")
    return signals


def _team_lines(team: Mapping[str, Any]) -> list[tuple[str, Any, Any]]:
    ratios = _ratios(team.get("capacity_hours"), team.get("planned_hours"))
    return [
        (
            "ظرفیت / برنامه‌ریزی‌شده / بهره‌برداری",
            f"{_hours_text(team.get('capacity_hours'))} / "
            f"{_hours_text(team.get('planned_hours'))} / "
            f"{ratios['utilization_pct'] if ratios['utilization_pct'] is not None else '—'}%",
            None,
        ),
        (
            "تسک‌ها برنامه‌ریزی‌شده / نوشته‌شده / منتقل‌شده / انجام‌شده",
            f"{_as_int(team.get('tasks_planned'))} / {_as_int(team.get('tasks_written'))} / "
            f"{_as_int(team.get('tasks_carried_out'))} / "
            f"{'—' if team.get('tasks_done_from_jira') is None else _as_int(team.get('tasks_done_from_jira'))}",
            "tasks_planned",
        ),
        ("دریافت دیرهنگام / مهلت ازدست‌رفته / یادآورها", _intake_text(team), "intake_reminders"),
        (
            "دورهای بازبینی / بازگشت برای اصلاح / ویرایش‌ها / ارجاع‌ها",
            f"{_as_int(team.get('review_rounds'))} / {_as_int(team.get('review_send_backs'))} / "
            f"{_as_int(team.get('review_edits'))} / {_as_int(team.get('review_escalations'))}",
            "review_rounds",
        ),
        (
            "درخواست‌های همتا: ایجاد / پذیرش / پیشنهاد متقابل / رد / انقضا",
            f"{_as_int(team.get('peer_created'))} / {_as_int(team.get('peer_accepted'))} / "
            f"{_as_int(team.get('peer_countered'))} / {_as_int(team.get('peer_declined'))} / "
            f"{_as_int(team.get('peer_expired'))}",
            "peer_created",
        ),
        (
            "تسک موردی: ایجاد / تأیید / بازگشت برای اصلاح / لغو",
            f"{_as_int(team.get('adhoc_created'))} / {_as_int(team.get('adhoc_approved'))} / "
            f"{_as_int(team.get('adhoc_sent_back'))} / {_as_int(team.get('adhoc_cancelled'))}",
            "adhoc_created",
        ),
        (
            "کاندیدهای انتقال / در انتظار شفاف‌سازی / تغییرهای تأییدشده",
            f"{_as_int(team.get('carry_candidates'))} / {_as_int(team.get('carry_unclarified'))} / "
            f"{_as_int(team.get('carry_changes_approved'))}",
            "carry_candidates",
        ),
        (
            "نوشتن‌ها: موفق / ناموفق / ناقص / گیرکرده / دروازه‌شده",
            f"{_as_int(team.get('write_succeeded'))} / {_as_int(team.get('write_failed'))} / "
            f"{_as_int(team.get('write_partial'))} / {_as_int(team.get('write_stuck'))} / "
            f"{_as_int(team.get('write_gated'))}",
            "write_succeeded",
        ),
        ("ایرادهای ثبت‌شده", str(_as_int(team.get("faults_recorded"))), "faults_recorded"),
    ]


def _hours_text(value: Any) -> str:
    number = _clean_number(value)
    if number is None:
        return "—"
    return f"{number}h"


def _intake_text(team: Mapping[str, Any]) -> str:
    return (
        f"{_as_int(team.get('intake_late'))} / "
        f"{_as_int(team.get('intake_deadline_missed'))} / "
        f"{_as_int(team.get('intake_reminders'))}"
    )


def counter_table_lines(team: Mapping[str, Any] | None) -> list[str]:
    """The primary report's metrics table: counters only, ratios at render."""
    lines = [
        "## متریک‌های فرایند (مدیریتی)",
        "",
    ]
    if not team:
        lines.extend(["—", ""])
        return lines
    lines.extend(["| متریک | جمع تیم |", "|---|---|"])
    for label, value, _delta_key in _team_lines(team):
        lines.append(f"| {label} | {value} |")
    lines.append("")
    return lines


def pending_section_lines(pending: Mapping[str, Any] | None) -> list[str]:
    lines = ["## پیشنهادهای ایراد در انتظار", "", "_فقط ادمین._", ""]
    items = (pending or {}).get("items") or []
    if not items:
        lines.extend(["—", ""])
        return lines
    lines.extend(
        [
            "| پیشنهاد | موضوع | نوع | شدت | شواهد | مهلت |",
            "|---|---|---|---|---|---|",
        ]
    )
    for item in items:
        lines.append(
            "| "
            + " | ".join(
                str(item.get(key) or "—")
                for key in (
                    "proposal_id",
                    "subject",
                    "type",
                    "severity",
                    "evidence_count",
                    "deadline_at",
                )
            )
            + " |"
        )
    lines.append("")
    return lines


# D2/D3: the mark replaces the second pair of eyes, so each self-decision gets
# exactly one digest line (sprint, admin, subject, action, time). The audit
# entry stays the record; this only renders it.
SELF_DECISION_ACTIONS = {
    "review.self_consented": "review",
    "dedup.self_consented": "dedup",
    "request.self_decided": "peer",
}
_PEER_VERBS = {
    "override": "جایگزینی",
    "extend": "تمدید",
    "cancel": "لغو",
    "uphold": "تأیید رد",
}
_PEER_ROLES = {
    "creator": "سازنده",
    "target": "گیرنده",
}


def self_decision_rows(
    vault: Path,
    *,
    sprint: str,
    now: datetime,
    window_hours: int = DAILY_WINDOW_HOURS,
) -> list[dict[str, Any]]:
    """One row per self-consented or self-decided decision inside the window.

    Rows come from the Draft audit, so a replayed report renders the same
    decision once. A decision recorded before the deploy has no mark and no
    row; nothing is backfilled.
    """
    start = now - timedelta(hours=window_hours)
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for _path, metadata in _drafts(vault, sprint):
        requests = {
            str(item.get("id")): item
            for item in metadata.get("requests") or []
            if isinstance(item, Mapping)
        }
        for entry in metadata.get("audit") or []:
            if not isinstance(entry, Mapping):
                continue
            action = str(entry.get("action") or "")
            kind = SELF_DECISION_ACTIONS.get(action)
            if kind is None:
                continue
            at = str(entry.get("at") or "")
            try:
                moment = datetime.fromisoformat(at.replace("Z", "+00:00"))
            except ValueError:
                continue
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=now.tzinfo)
            if not start <= moment <= now:
                continue
            admin = normalize_user(entry.get("by")) or "system"
            subject = str(entry.get("task_id") or "")
            key = (action, admin, subject, at)
            if key in seen:
                continue
            seen.add(key)
            row: dict[str, Any] = {
                "kind": kind,
                "admin": admin,
                "subject": subject,
                "at": at,
                "label": "",
                "creator": None,
                "target": None,
                "role": None,
                "line": "",
            }
            detail = str(entry.get("detail") or "")
            if kind == "review":
                review_id = _review_id(entry) or subject
                row["subject"] = review_id
                row["label"] = "تأیید شخصی"
                row["line"] = (
                    f"- {row['label']} · {admin} · دسته {review_id} · "
                    f"{language.format_moment(at, today=now.date())}"
                )
            elif kind == "dedup":
                row["label"] = "تصمیم شخصی"
                row["line"] = (
                    f"- {row['label']} · {admin} · تسک {subject} · "
                    f"{language.format_moment(at, today=now.date())}"
                )
            else:
                match = re.search(r"(override|extend|cancel|uphold)\s", detail)
                verb = match.group(1) if match else ""
                role_match = re.search(r"role=([a-z_,]+)", detail)
                role = (role_match.group(1).split(",")[0] if role_match else "") or None
                request = requests.get(subject) or {}
                creator = str(request.get("creator") or "") or (
                    subject.rsplit("-R", 1)[0] if "-R" in subject else ""
                )
                target = str(request.get("target") or "") or None
                row.update(
                    {
                        "label": "تصمیم شخصی",
                        "action": verb,
                        "creator": creator,
                        "target": target,
                        "role": role,
                    }
                )
                row["line"] = (
                    f"- {row['label']} · {admin} · درخواست {subject} · "
                    f"{creator} → {target or '—'} · "
                    f"{_PEER_VERBS.get(verb, 'تصمیم')} · "
                    f"نقش {_PEER_ROLES.get(role or '', role or '—')} · "
                    f"{language.format_moment(at, today=now.date())}"
                )
            rows.append(row)
    rows.sort(key=lambda item: (str(item.get("at") or ""), str(item.get("subject") or "")))
    return rows


def decline_rows(
    vault: Path,
    *,
    sprint: str,
    now: datetime,
    window_hours: int = DAILY_WINDOW_HOURS,
) -> list[dict[str, Any]]:
    """One row per banded decline inside the window: band and deadline only.

    A decline written before the deploy has no band, reads as ``unspecified``
    and is never re-rendered here; nothing is backfilled.
    """
    start = now - timedelta(hours=window_hours)
    rows: list[dict[str, Any]] = []
    for _path, metadata in _drafts(vault, sprint):
        for request in metadata.get("requests") or []:
            if not isinstance(request, Mapping):
                continue
            decline = request.get("decline")
            if not isinstance(decline, Mapping):
                continue
            band = decline.get("reason_band")
            if band not in ("not_now", "wrong_ask"):
                continue
            at = str(decline.get("at") or "")
            try:
                moment = datetime.fromisoformat(at.replace("Z", "+00:00"))
            except ValueError:
                continue
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=now.tzinfo)
            if not start <= moment <= now:
                continue
            request_id = str(request.get("id") or "")
            creator = request_id.rsplit("-R", 1)[0] if "-R" in request_id else ""
            target = str(request.get("target") or "")
            deadline = decline.get("contest_deadline")
            row = {
                "request_id": request_id,
                "title": request.get("title"),
                "creator": creator,
                "target": target,
                "band": band,
                "contest_deadline": deadline,
                "at": at,
            }
            row["line"] = (
                f"- {request_id} · {row['title']} · {creator} → {target} · "
                f"باند {band} · مهلت اعتراض "
                f"{language.format_moment(deadline, today=now.date())}"
            )
            rows.append(row)
    rows.sort(
        key=lambda item: (str(item.get("at") or ""), str(item.get("request_id") or ""))
    )
    return rows


def _declared_team_off(vault: Path, sprint: str) -> dict[str, Any]:
    """The sprint's declared team off, read from the same calendar the calculator uses."""
    from . import capacity

    config = capacity.load_config(capacity.resolve_config_path(Path(vault)))
    calendar = capacity.load_calendar(Path(vault), sprint)
    return capacity.team_off_totals(
        calendar.team_holidays,
        hours_per_day=float(config.hours_per_day),
        workdays=calendar.workdays or config.workdays,
    )


def daily_section(
    vault: Path,
    *,
    sprint: str | None = None,
    now: datetime,
    window_hours: int = DAILY_WINDOW_HOURS,
) -> dict[str, Any]:
    """Team totals and 48h deltas plus the full per-developer table; never a ranking."""
    view = team_view(vault, sprint=sprint, now=now.isoformat())
    name = str(view["sprint"])
    deltas = _daily_deltas(vault, name, now=now, window_hours=window_hours)
    rows = []
    for row in view.get("developers") or []:
        if not isinstance(row, Mapping):
            continue
        signals = crossed_signals(row)
        if not signals:
            continue
        rows.append(
            {
                "developer": row.get("developer"),
                "signals": signals,
            }
        )
    rows.sort(key=lambda item: str(item.get("developer")))
    team = dict(view.get("team") or {})
    totals = _totals_from_view(vault, view, now)
    self_decisions = self_decision_rows(
        vault, sprint=name, now=now, window_hours=window_hours
    )
    declines = decline_rows(vault, sprint=name, now=now, window_hours=window_hours)
    refusals = 0
    self_count = 0
    for row in view.get("developers") or []:
        if not isinstance(row, Mapping):
            continue
        point = row.get("series") if isinstance(row.get("series"), Mapping) else {}
        refusals += _as_int(point.get("refusals", row.get("peer_declined")))
        self_count += _as_int(point.get("self_decisions", row.get("self_decisions")))
    lines = [
        "## متریک‌های فرایند (مدیریتی)",
        "",
        f"اسپرینت {name} · جمع‌های تیم و حرکت {window_hours} ساعت گذشته. "
        "جدول توسعه‌دهندگان بر اساس نام کاربری مرتب است و رتبه‌بندی نیست.",
        "",
        "| متریک | جمع تیم | Δ" + f"{window_hours}h |",
        "|---|---|---|",
    ]
    for label, value, delta_key in _team_lines(team):
        delta = "—"
        if delta_key:
            delta = str(int(deltas.get(delta_key, 0)))
        lines.append(f"| {label} | {value} | {delta} |")
    lines.extend(["", render_lead_digest(totals, view.get("developers") or [])])
    team_off = _declared_team_off(vault, name)
    if float(team_off.get("days") or 0) > 2:
        lines.extend(
            [
                "",
                f"تعطیلی تیمی اعلام‌شده: {team_off['days']} روز "
                f"({team_off['hours']} ساعت) در این اسپرینت.",
            ]
        )
    lines.extend(["", "### استثناهای عبورکرده", ""])
    if rows:
        lines.extend(["| توسعه‌دهنده | سیگنال‌ها |", "|---|---|"])
        for row in rows:
            lines.append(f"| {row['developer']} | {', '.join(row['signals'])} |")
    else:
        lines.append("—")
    if self_decisions:
        lines.extend(["", "### تصمیم‌های شخصی", ""])
        lines.extend(str(item.get("line") or "") for item in self_decisions)
    if declines:
        lines.extend(["", "### ردهای درخواست همتا", ""])
        lines.extend(str(item.get("line") or "") for item in declines)
    if self_count:
        lines.extend(["", f"تصمیم شخصی: {self_count} مورد در این اسپرینت."])
    if refusals:
        lines.extend(["", f"خط رد درخواست: {refusals} درخواست ردشده در این اسپرینت."])
    lines.append("")
    text = "\n".join(lines).rstrip() + "\n"
    return {
        "sprint": name,
        "team": team,
        "totals": totals,
        "deltas": deltas,
        "exceptions": rows,
        "self_decisions": self_decisions,
        "self_decisions": self_decisions,
        "declines": declines,
        "self_decision_count": self_count,
        "refusals": refusals,
        "team_off": team_off,
        "section": text,
        "team_channel_posts": 0,
    }
