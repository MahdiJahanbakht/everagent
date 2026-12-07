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
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import frontmatter
import yaml

from . import atomic, locking, rbac
from .errors import TaskError

SCHEMA_VERSION = 1
TEMPLATE_VERSION = 1
TEMPLATE_RELATIVE = "99_Templates/team-metrics-template.md"

ROOT_RELATIVE = "02_Daily_Reports/team-metrics"
LOCK_RELATIVE = "02_Daily_Reports/team-metrics/.locks"
QUEUE_RELATIVE = "02_Daily_Reports/team-metrics/.sync-queue"
SPRINT_ROOT = "01_Sprints"
TEAM_SENTINEL = "team"

LOG_FIELDS = (
    "schema_version",
    "template_version",
    "developer",
    "display_name",
    "aliases",
    "created_at",
    "updated_at",
    "events",
)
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
# that is not a workflow transition (template plumbing, the sample command) is
# deliberately absent so it never reaches a private log.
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
            "a metrics subject must be one Mattermost username",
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
            "a metrics payload must be a mapping of enums, numbers, booleans, "
            "timestamps, or id lists",
            code="METRICS_INVALID",
        )
    result: dict[str, Any] = {}
    for key, value in payload.items():
        name = str(key)
        if name in FORBIDDEN_PAYLOAD_KEYS:
            raise MetricsError(
                f"the metrics payload field {name!r} would carry free text",
                code="METRICS_INVALID",
                details={"field": name},
            )
        if not _valid_value(value):
            raise MetricsError(
                f"the metrics payload value for {name!r} is not an enum, number, "
                "boolean, timestamp, or list of ids",
                code="METRICS_INVALID",
                details={"field": name},
            )
        result[name] = value
    return result


def validate_event(event: Mapping[str, Any]) -> dict[str, Any]:
    if list(event) != list(EVENT_FIELDS):
        raise MetricsError(
            "a metrics event must carry exactly the D14 envelope fields",
            code="METRICS_INVALID",
            details={"fields": list(event), "expected": list(EVENT_FIELDS)},
        )
    name = str(event.get("event") or "")
    if name not in CATALOGUE:
        raise MetricsError(
            f"{name!r} is not in the metrics event catalogue",
            code="METRICS_INVALID",
            details={"event": name},
        )
    role = str(event.get("actor_role") or "")
    if role not in ACTOR_ROLES:
        raise MetricsError(
            f"{role!r} is not a metrics actor role",
            code="METRICS_INVALID",
            details={"actor_role": role},
        )
    for field in ("sprint", "subject", "actor", "event_id", "at"):
        value = event.get(field)
        if not isinstance(value, str) or not value.strip():
            raise MetricsError(
                f"a metrics event needs a non-empty {field}",
                code="METRICS_INVALID",
                details={"field": field},
            )
    if not isinstance(event.get("sprint_number"), int) or isinstance(
        event.get("sprint_number"), bool
    ):
        raise MetricsError(
            "a metrics event needs an integer sprint_number",
            code="METRICS_INVALID",
            details={"sprint_number": event.get("sprint_number")},
        )
    try:
        datetime.fromisoformat(str(event["at"]).replace("Z", "+00:00"))
    except ValueError as exc:
        raise MetricsError(
            "a metrics event needs an ISO timestamp in at",
            code="METRICS_INVALID",
            details={"at": event.get("at")},
        ) from exc
    for field in ("task_id", "pair_id"):
        value = event.get(field)
        if value is not None and (not isinstance(value, str) or not _valid_value(value)):
            raise MetricsError(
                f"a metrics event needs an id or null in {field}",
                code="METRICS_INVALID",
                details={"field": field},
            )
    prefix = f"{event['sprint']}:{event['subject']}:{name}:"
    if not str(event["event_id"]).startswith(prefix) or str(event["event_id"]) == prefix:
        raise MetricsError(
            "event_id must be <sprint>:<subject>:<event>:<occurrence-key>",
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
            "a metrics event needs a non-empty occurrence key without whitespace",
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
    }


def load_log(path: Path, *, developer: str | None = None) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise MetricsError(
            f"cannot read the metrics log {path}: {type(exc).__name__}",
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        ) from exc
    except yaml.YAMLError as exc:
        raise MetricsError(
            f"the metrics log {path} is not valid YAML",
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        ) from exc
    if not isinstance(raw, Mapping):
        raise MetricsError(
            f"the metrics log {path} must be a mapping",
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
            f"the metrics log {path} has a malformed events list",
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        )
    document["events"] = [dict(item) for item in events]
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
                    "an event cannot be filed under another developer's subject",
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
            f"the metrics log path {path} is not a file",
            code="METRICS_LOG_INVALID",
            details={"path": str(path)},
        )
    return {str(item.get("event_id")) for item in load_log(path, developer=username)["events"]}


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
    try:
        atomic.atomic_write_text(path, json.dumps(queue, sort_keys=True) + "\n")
    except OSError:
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


def summarize(events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    counts = Counter(str(event.get("event") or "") for event in events)
    summary = {key: 0 for key in SUMMARY_KEYS}
    for event_name, counter in SUMMARY_MAP.items():
        summary[counter] += counts.get(event_name, 0)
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
    corrected: dict[str, dict[str, Any]] = {}
    retracted: set[str] = set()
    for event in events:
        name = str(event.get("event") or "")
        payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
        target = payload.get("corrects_event_id")
        if name == "fault.recorded":
            recorded[str(event.get("event_id"))] = dict(event)
        elif name == "fault.corrected" and isinstance(target, str):
            corrected[target] = dict(event)
        elif name == "fault.retracted" and isinstance(target, str):
            retracted.add(target)
    result: list[dict[str, Any]] = []
    for event_id, event in sorted(recorded.items()):
        if event_id in retracted:
            continue
        payload = dict(event.get("payload") or {})
        correction = corrected.get(event_id)
        if correction is not None:
            payload.update(
                {
                    key: value
                    for key, value in (correction.get("payload") or {}).items()
                    if key in ("severity", "fault_type", "reason_code")
                }
            )
        result.append(
            {
                "fault_type": payload.get("fault_type"),
                "severity": payload.get("severity"),
                "recorded_at": event.get("at"),
                "sprint": event.get("sprint"),
                "event_id": event_id,
                "corrected": correction is not None,
                "corrects_event_id": correction.get("event_id") if correction else None,
                "correction_path": {
                    "summary": "Ask an admin to correct or retract this fault.",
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
        "correction_path": "Ask an admin to correct or retract a recorded fault.",
        "team_channel_posts": 0,
    }
    if include_events:
        data["events"] = current_events
    return data


def admin_view(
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
            f"no metrics log exists for {username}",
            code="METRICS_NOT_FOUND",
            details={"user": username, "path": str(log_path(vault, username))},
        )
    developer, path = resolved
    document = load_log(path, developer=developer)
    all_events = _events_for(document, None)
    if sprint is not None:
        selected = [item for item in _sprints_in(document) if item[0] == sprint]
    else:
        selected = _sprints_in(document)[: max(0, int(last))]
    sprints: list[dict[str, Any]] = []
    for sprint_name, number in selected:
        events = _events_for(document, sprint_name)
        summary = summarize(events)
        sprints.append(
            {
                "sprint": sprint_name,
                "sprint_number": number,
                "events": len(events),
                **summary,
            }
        )
    data: dict[str, Any] = {
        "developer": document.get("developer") or developer,
        "display_name": document.get("display_name"),
        "aliases": list(document.get("aliases") or []),
        "sprints": sprints,
        "faults": _faults(all_events),
        "event_count": len(all_events),
    }
    if include_events:
        data["events"] = all_events
    return data
