"""Deterministic plan version, task hashes, consent bundle, and review gate.

A plan version is a ``sha256:<hex>`` over canonical JSON of the material
content of one plan: the sprint, the developer, the capacity payload, the
declared days off, and each task's content and estimate. Workflow and
presentation fields (state, review, Jira, carry, peer, audit, timestamps) are
excluded, so a status change or a Jira key never invalidates a consent.

The batch variant is the same computation over a subset of tasks. The capacity
hours stay whole-plan, but the planned total and the overload decision describe
only the tasks passed in, so a task added later never invalidates an earlier
consent.

This module is pure: it reads a Draft mapping and writes nothing. The command
layer owns identity, locking, persistence, and audit.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from . import capacity as capacity_engine
from .errors import TaskError

PLAN_SCHEMA_VERSION = 1
CANCELLED = "cancelled"

# The material task fields: content, ownership, estimate, origin, and the
# dedup decision. Everything else on a task is workflow or presentation.
TASK_MATERIAL_FIELDS = (
    "id",
    "title",
    "assignee",
    "cause",
    "proposed_solution",
    "acceptance_criteria",
    "hours_needed",
    "origin",
    "phase",
    "dedup_status",
    "dedup_resolution",
)

GATE_CAPACITY_PENDING = "capacity_pending"
GATE_CAPACITY_STALE = "capacity_stale"
GATE_CAPACITY_UNCOMPUTED = "capacity_not_computed"
GATE_NO_TASKS = "no_tasks"
GATE_ZERO_CAPACITY = "zero_capacity_with_tasks"
GATE_OVERLOAD_UNCONSENTED = "overload_unconsented"
GATE_CONSENT_STALE = "consent_stale"


class PlanError(TaskError):
    """A plan-version or consent violation carrying a manifest-shaped code."""

    reader = "person"

    def __init__(
        self,
        message: str,
        *,
        code: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


# ── Canonical serialisation ─────────────────────────────────────────────────


def canonical_json(payload: Any) -> str:
    """UTF-8 canonical JSON: sorted keys, compact separators, no ASCII escapes."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _digest(payload: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _number(value: Any) -> int | float | None:
    """A stable number: whole hours render as ``int`` so 6 and 6.0 agree."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):  # NaN / infinity
        return None
    if number.is_integer():
        return int(number)
    return round(number, 6)


def _whole(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _hours_of(task: Mapping[str, Any]) -> float:
    value = _number(task.get("hours_needed"))
    return float(value) if value is not None else 0.0


# ── Task selection and material shape ───────────────────────────────────────


def _suffix(task: Mapping[str, Any]) -> tuple[int, str]:
    """Sort by the numeric ``-T<n>`` suffix, never by string order."""
    identifier = str(task.get("id") or "")
    if "-T" in identifier:
        tail = identifier.rsplit("-T", 1)[1]
        if tail.isdigit():
            return int(tail), identifier
    return 2**31, identifier


def _selected_tasks(tasks: Iterable[Any]) -> list[Mapping[str, Any]]:
    """Every non-cancelled task, ordered by numeric id suffix."""
    selected = [
        task
        for task in tasks or []
        if isinstance(task, Mapping) and task.get("state") != CANCELLED
    ]
    selected.sort(key=_suffix)
    return selected


def material_task(task: Mapping[str, Any]) -> dict[str, Any]:
    """The hashed task: content and estimate, never state, Jira, or history."""
    criteria = task.get("acceptance_criteria")
    if not isinstance(criteria, list):
        criteria = []
    return {
        "id": _text(task.get("id")),
        "title": _text(task.get("title")),
        "assignee": _text(task.get("assignee")),
        "cause": _text(task.get("cause")),
        "proposed_solution": _text(task.get("proposed_solution")),
        "acceptance_criteria": [str(item) for item in criteria],
        "hours_needed": _number(task.get("hours_needed")),
        "origin": _text(task.get("origin")),
        "phase": _text(task.get("phase")),
        "dedup_status": _text(task.get("dedup_status")),
        "dedup_resolution": _text(task.get("dedup_resolution")),
    }


def _planned_from(tasks: Sequence[Mapping[str, Any]]) -> float:
    return round(sum(_hours_of(task) for task in tasks), 6)


def _capacity_payload(metadata: Mapping[str, Any], planned_hours: float) -> dict[str, Any] | None:
    basis = metadata.get("capacity_basis")
    snapshot = basis.get("snapshot") if isinstance(basis, Mapping) else None
    if not isinstance(snapshot, Mapping):
        return None
    return capacity_engine.plan_payload_from_snapshot(snapshot, planned_hours=planned_hours)


def _declared_days_off(metadata: Mapping[str, Any]) -> list[dict[str, Any]]:
    entries = metadata.get("declared_days_off")
    if not isinstance(entries, list):
        return []
    days: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        day = _text(entry.get("date"))
        if day is None:
            continue
        days.append({"date": day, "hours": _number(entry.get("hours"))})
    days.sort(key=lambda item: item["date"])
    return days


# ── Public computation ──────────────────────────────────────────────────────


def material_payload(
    metadata: Mapping[str, Any], tasks: Iterable[Any] | None = None
) -> dict[str, Any]:
    """The exact tree the plan version hashes.

    ``tasks`` selects a batch; omitted, the payload covers every non-cancelled
    task in the Draft. The planned total always follows the selected tasks.
    """
    selected = _selected_tasks(tasks if tasks is not None else metadata.get("tasks") or [])
    planned = _planned_from(selected)
    return {
        "schema_version": PLAN_SCHEMA_VERSION,
        "sprint": {
            "name": _text(metadata.get("sprint")),
            "number": _whole(metadata.get("sprint_number")),
        },
        "developer": _text(metadata.get("developer")),
        "capacity_hours": _number(metadata.get("capacity_hours")),
        "capacity": _capacity_payload(metadata, planned),
        "planned_hours": _number(planned),
        "declared_days_off": _declared_days_off(metadata),
        "tasks": [material_task(task) for task in selected],
    }


def plan_version(metadata: Mapping[str, Any], tasks: Iterable[Any] | None = None) -> str:
    """``sha256:<hex>`` over the canonical material payload."""
    return _digest(material_payload(metadata, tasks))


def task_hash(task: Mapping[str, Any]) -> str:
    """``sha256:<hex>`` over one task's material fields."""
    return _digest(material_task(task))


# ── Consent bundle ──────────────────────────────────────────────────────────


def consent_bundle(
    metadata: Mapping[str, Any], tasks: Iterable[Any] | None = None
) -> dict[str, Any]:
    """Plan version + capacity snapshot hash + one hash per selected task."""
    selected = _selected_tasks(tasks if tasks is not None else metadata.get("tasks") or [])
    planned = _planned_from(selected)
    capacity_payload = _capacity_payload(metadata, planned)
    return {
        "plan_version": plan_version(metadata, selected),
        "capacity_hash": _digest(capacity_payload) if capacity_payload is not None else None,
        "tasks": [
            {"id": _text(task.get("id")) or "", "hash": task_hash(task)} for task in selected
        ],
    }


def _task_map(bundle: Mapping[str, Any]) -> dict[str, str] | None:
    entries = bundle.get("tasks")
    if not isinstance(entries, list):
        return None
    result: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            return None
        identifier = entry.get("id")
        digest = entry.get("hash")
        if not isinstance(identifier, str) or not isinstance(digest, str):
            return None
        result[identifier] = digest
    return result


def verify_bundle(
    metadata: Mapping[str, Any],
    bundle: Mapping[str, Any],
    tasks: Iterable[Any] | None = None,
) -> dict[str, Any]:
    """Recompute the bundle and raise ``CONSENT_STALE`` on any mismatch."""
    current = consent_bundle(metadata, tasks)
    expected_tasks = {item["id"]: item["hash"] for item in current["tasks"]}

    reason: str | None = None
    if not isinstance(bundle, Mapping):
        reason = "malformed_bundle"
    elif bundle.get("plan_version") != current["plan_version"]:
        reason = "plan_version_mismatch"
    elif bundle.get("capacity_hash") != current["capacity_hash"]:
        reason = "capacity_hash_mismatch"
    else:
        actual_tasks = _task_map(bundle)
        if actual_tasks is None:
            reason = "malformed_bundle"
        elif actual_tasks != expected_tasks:
            reason = "task_hash_mismatch"

    if reason is not None:
        raise PlanError(
            "the consent bundle does not match the current plan; re-consent before review",
            code="CONSENT_STALE",
            details={
                "reason": reason,
                "expected": current,
                "actual": dict(bundle) if isinstance(bundle, Mapping) else bundle,
            },
        )
    return current


# ── Overload consent and the review gate ────────────────────────────────────


def consent_status(
    metadata: Mapping[str, Any], tasks: Iterable[Any] | None = None
) -> dict[str, Any]:
    """Whether an overload consent is bound to the current plan version."""
    stored = metadata.get("overload_consent")
    stored = stored if isinstance(stored, Mapping) else {}
    current = plan_version(metadata, tasks)
    consented = stored.get("consented") is True
    bound = stored.get("plan_version")
    valid = consented and isinstance(bound, str) and bool(bound) and bound == current
    if not consented:
        reason = "no_consent"
    elif valid:
        reason = None
    else:
        reason = "consent_stale"
    return {
        "consented": consented,
        "valid": valid,
        "plan_version": bound if isinstance(bound, str) and bound else None,
        "current_plan_version": current,
        "gap_hours": _number(stored.get("gap_hours")) or 0,
        "consented_by": _text(stored.get("consented_by")),
        "consented_at": _text(stored.get("consented_at")),
        "note": _text(stored.get("note")),
        "reason": reason,
    }


@dataclass(frozen=True)
class GateResult:
    open: bool
    reasons: list[str]
    plan_version: str
    capacity_status: str | None
    capacity_hours: int | float | None
    planned_hours: int | float
    gap_hours: int | float
    consent_valid: bool
    task_count: int = field(default=0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "open": self.open,
            "reasons": list(self.reasons),
            "plan_version": self.plan_version,
            "capacity_status": self.capacity_status,
            "capacity_hours": self.capacity_hours,
            "planned_hours": self.planned_hours,
            "gap_hours": self.gap_hours,
            "consent_valid": self.consent_valid,
            "task_count": self.task_count,
        }


def review_gate(
    metadata: Mapping[str, Any], tasks: Iterable[Any] | None = None
) -> GateResult:
    """Can a review batch open for these tasks?

    It can when capacity is computed, the planned hours fit the capacity or a
    current overload consent covers the gap, and the plan is not zero-capacity
    with tasks (which no consent can fix).
    """
    selected = _selected_tasks(tasks if tasks is not None else metadata.get("tasks") or [])
    status = metadata.get("capacity_status")
    status = status if isinstance(status, str) else None
    capacity_hours = _number(metadata.get("capacity_hours"))
    planned = _planned_from(selected)
    consent = consent_status(metadata, selected)

    reasons: list[str] = []
    if not selected:
        reasons.append(GATE_NO_TASKS)
    if status == "computed" and capacity_hours is None:
        reasons.append(GATE_CAPACITY_UNCOMPUTED)
    elif status == "computed":
        pass
    elif status == "pending":
        reasons.append(GATE_CAPACITY_PENDING)
    elif status == "stale":
        reasons.append(GATE_CAPACITY_STALE)
    else:
        reasons.append(GATE_CAPACITY_UNCOMPUTED)

    if capacity_hours is not None and planned > float(capacity_hours):
        if float(capacity_hours) <= 0 and planned > 0:
            reasons.append(GATE_ZERO_CAPACITY)
        if consent["consented"] and not consent["valid"]:
            reasons.append(GATE_CONSENT_STALE)
        if not consent["valid"]:
            reasons.append(GATE_OVERLOAD_UNCONSENTED)

    gap = (
        round(max(0.0, planned - float(capacity_hours)), 6)
        if capacity_hours is not None
        else 0
    )
    return GateResult(
        open=not reasons,
        reasons=reasons,
        plan_version=consent["current_plan_version"],
        capacity_status=status,
        capacity_hours=capacity_hours,
        planned_hours=_number(planned),
        gap_hours=_number(gap),
        consent_valid=consent["valid"],
        task_count=len(selected),
    )
