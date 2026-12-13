"""The manager-review readiness gate, batch shape, report, and record.

This module owns the deterministic rules of D8 that need no I/O:

* who is active, who is ready, and why a developer is not;
* when the primary report may be sent (immediate, next day, or the T-1
  fallback);
* one batch's plan version and consent bundle;
* the exact manager report text and the generated review-record body.

The command layer resolves the sprint, reads and writes Drafts and the review
record, and posts the report through the Mattermost transport; nothing here
writes a file or sends a message.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Iterable, Mapping, Sequence

from . import dedup as dedup_engine
from . import language, model, plan as plan_engine
from .model import digest_text

SCHEMA_VERSION = 1
TEMPLATE_VERSION = 1
TEMPLATE_RELATIVE = "99_Templates/manager-plan-review-template.md"

MAX_REFINEMENT_ROUNDS = 3
# The historical name: consent is still bounded, but the cap now counts
# send-backs (refinements), not consent cycles.
MAX_REVIEW_ROUNDS = MAX_REFINEMENT_ROUNDS

BATCH_KINDS = ("primary", "supplemental", "adhoc", "late")
BATCH_STATES = ("open", "overload_consent_required", "escalated", "closed")
TASK_DECISIONS = ("pending", "accepted", "sent_back", "cancelled", "expired")

# D8: only these content fields may change in place; reassignment is cancel + a
# new manager-assigned task, and identity/cross-draft fields never move.
EDITABLE_CONTENT_FIELDS = (
    "title",
    "cause",
    "proposed_solution",
    "acceptance_criteria",
    "hours_needed",
)
NON_EDITABLE_FIELDS = (
    "id",
    "creator",
    "assignee",
    "origin",
    "phase",
    "peer_request_id",
    "carry",
    "jira",
    "state",
    "dedup_status",
    "dedup_resolution",
    "manager_consent",
)
DECISIONS = (
    None,
    "accepted",
    "edited",
    "sent_back",
    "escalated",
    "cancelled",
    "expired",
    "self_consented",
)
EXCEPTION_KINDS = (
    "not_ready",
    "zero_capacity",
    "capacity_pending",
    "unregistered",
    "dedup_escalation",
    "overload_missing",
    "round_cap",
    "late_batch",
    "fault_proposal",
)

# Delivery window and fallback, in the sprint's local time.
WINDOW_START = time(8, 0)
WINDOW_END = time(19, 0)
NEXT_DAY = time(9, 0)
FALLBACK = time(12, 0)

_OPEN_STATES = ("ready", "manager_review", "approved", "writing", "written")


def _num(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number.is_integer():
        return int(number)
    return round(number, 6)


def _hours(value: Any) -> str:
    number = _num(value)
    return f"{number}h" if number is not None else "—"


def _text(value: Any, fallback: str = "—") -> str:
    if value is None or value == "":
        return fallback
    return str(value)


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


# ── Active set and readiness ────────────────────────────────────────────────


@dataclass
class Readiness:
    developer: str
    status: str  # ready | no_tasks | exempt | exception
    detail: str = ""
    exception_kind: str | None = None
    tasks: list[Mapping[str, Any]] = field(default_factory=list)
    metadata: Mapping[str, Any] | None = None

    @property
    def ready(self) -> bool:
        return self.status in ("ready", "no_tasks")

    @property
    def has_batch(self) -> bool:
        return self.status == "ready" and bool(self.tasks)

    def exception(self) -> dict[str, Any] | None:
        if self.exception_kind is None:
            return None
        return {
            "developer": self.developer,
            "kind": self.exception_kind,
            "detail": self.detail,
        }

    def to_data(self) -> dict[str, Any]:
        return {
            "developer": self.developer,
            "status": self.status,
            "detail": self.detail,
            "exception": self.exception_kind,
            "tasks": [str(task.get("id")) for task in self.tasks],
        }


def _non_cancelled(tasks: Iterable[Any]) -> list[Mapping[str, Any]]:
    return [
        task
        for task in tasks or []
        if isinstance(task, Mapping) and task.get("state") != "cancelled"
    ]


def evaluate_readiness(
    metadata: Mapping[str, Any] | None,
    *,
    developer: str,
    exempt: bool = False,
) -> Readiness:
    """Apply D8's ready definition and return the first blocking reason."""
    if exempt:
        return Readiness(developer=developer, status="exempt", detail="معافیت مدیر")
    if not metadata:
        return Readiness(developer=developer, status="no_tasks", detail="بدون پیش‌نویس")

    tasks = _non_cancelled(metadata.get("tasks") or [])
    if not tasks:
        return Readiness(
            developer=developer, status="no_tasks", detail="آماده — بدون تسک", metadata=metadata
        )

    def blocked(kind: str, detail: str) -> Readiness:
        return Readiness(
            developer=developer,
            status="exception",
            exception_kind=kind,
            detail=detail,
            metadata=metadata,
        )

    if not metadata.get("sprint_registered"):
        return blocked("unregistered", "اسپرینت ثبت نشده است")
    review = metadata.get("review") if isinstance(metadata.get("review"), Mapping) else {}
    if review.get("escalated"):
        return blocked(
            "round_cap",
            "سقف اصلاح ارجاع شد؛ مدیر باید تأیید، ویرایش یا لغو کند",
        )
    refinements = review.get("refinement_rounds")
    if isinstance(refinements, int) and not isinstance(refinements, bool):
        if refinements > MAX_REFINEMENT_ROUNDS:
            return blocked(
                "round_cap",
                f"دور اصلاح {refinements} از سقف "
                f"{MAX_REFINEMENT_ROUNDS} دور گذشته است",
            )

    pending = metadata.get("pending") if isinstance(metadata.get("pending"), Mapping) else {}
    if pending.get("action"):
        return blocked("not_ready", f"پرسش باز {pending.get('action')} بی‌پاسخ مانده است")

    escalated = [
        task for task in tasks if task.get("dedup_status") == "escalated"
    ]
    if escalated:
        return blocked(
            "dedup_escalation",
            "تکراری‌زدایی روی "
            + ", ".join(str(task.get("id")) for task in escalated)
            + " ارجاع شده است",
        )

    capacity_status = metadata.get("capacity_status")
    capacity_hours = _num(metadata.get("capacity_hours"))
    if capacity_status != "computed":
        return blocked(
            "capacity_pending",
            f"ظرفیت {capacity_status or 'نامشخص'} است؛ پیش از بازبینی آن را محاسبه کنید",
        )
    if capacity_hours is not None and float(capacity_hours) <= 0:
        return blocked("zero_capacity", "ظرفیت اسپرینت صفر است و برنامه تسک دارد")

    ready_tasks = [task for task in tasks if task.get("state") == "ready"]
    unfinished = [
        task
        for task in tasks
        if task.get("state") in ("drafting", "needs_refinement")
    ]
    if unfinished:
        first = unfinished[0]
        return blocked(
            "not_ready",
            f"تسک {first.get('id')} هنوز {first.get('state')} است",
        )
    if not ready_tasks:
        return blocked("not_ready", "هیچ تسکی برای بازبینی مدیر آماده نیست")

    for task in ready_tasks:
        reasons = dedup_engine.blocking_reasons(task)
        if reasons:
            return blocked(
                "not_ready",
                f"تسک {task.get('id')} تکراری‌زدایی حل‌نشده دارد ({', '.join(reasons)})",
            )

    report = model.validate_draft(metadata)
    if not report.valid:
        first = report.errors[0]
        return blocked("not_ready", f"پیش‌نویس نامعتبر است: {first.message}")

    gate = plan_engine.review_gate(metadata, ready_tasks)
    if gate.reasons:
        if plan_engine.GATE_OVERLOAD_UNCONSENTED in gate.reasons or (
            plan_engine.GATE_CONSENT_STALE in gate.reasons
        ):
            return blocked(
                "overload_missing",
                "برنامه از ظرفیت بیشتر است و تأیید اضافه‌بار موجود یا به‌روز نیست",
            )
        if plan_engine.GATE_ZERO_CAPACITY in gate.reasons:
            return blocked("zero_capacity", "ظرفیت صفر با تسک‌های برنامه‌ریزی‌شده")
        if (
            plan_engine.GATE_CAPACITY_PENDING in gate.reasons
            or plan_engine.GATE_CAPACITY_STALE in gate.reasons
            or plan_engine.GATE_CAPACITY_UNCOMPUTED in gate.reasons
        ):
            return blocked("capacity_pending", "ظرفیت برای این برنامه محاسبه نشده است")
        return blocked("not_ready", "دروازه بازبینی مسدود است: " + ", ".join(gate.reasons))

    return Readiness(
        developer=developer,
        status="ready",
        detail=f"{len(ready_tasks)} تسک آماده",
        tasks=ready_tasks,
        metadata=metadata,
    )


# ── Send moment ─────────────────────────────────────────────────────────────


def last_working_day_before(
    start_date: date,
    *,
    workdays: Sequence[str],
    holidays: Sequence[date] = (),
) -> date:
    """The last non-holiday working day strictly before ``start_date``."""
    from .capacity import WEEKDAYS

    names = [str(day).lower() for day in workdays] or list(WEEKDAYS)
    holiday_set = set(holidays)
    day = start_date - timedelta(days=1)
    while True:
        if day.weekday() is not None and WEEKDAYS[day.weekday()] in names and day not in holiday_set:
            return day
        day -= timedelta(days=1)


def fallback_moment(
    start_date: date,
    *,
    timezone: Any,
    workdays: Sequence[str],
    holidays: Sequence[date] = (),
) -> datetime:
    day = last_working_day_before(start_date, workdays=workdays, holidays=holidays)
    return datetime.combine(day, FALLBACK, tzinfo=timezone)


def send_moment(
    now: datetime,
    *,
    all_ready: bool,
    start_date: date,
    timezone: Any,
    workdays: Sequence[str],
    holidays: Sequence[date] = (),
) -> tuple[datetime | None, str]:
    """Return ``(send_at, mode)`` or ``(None, "waiting")`` before the fallback."""
    local = now.astimezone(timezone) if now.tzinfo else now.replace(tzinfo=timezone)
    if all_ready:
        if WINDOW_START <= local.time() <= WINDOW_END:
            return local, "immediate"
        tomorrow = (local + timedelta(days=1)).date()
        return datetime.combine(tomorrow, NEXT_DAY, tzinfo=timezone), "next_day"
    fallback = fallback_moment(
        start_date, timezone=timezone, workdays=workdays, holidays=holidays
    )
    if local >= fallback:
        return local, "fallback"
    return None, "waiting"


# ── Batch shape ─────────────────────────────────────────────────────────────


def batch_review_id(sprint: str, developer: str, round_number: int) -> str:
    return f"{sprint}:{developer}:R{round_number}"


def _batch_tasks(metadata: Mapping[str, Any], tasks: Iterable[Any]) -> list[Mapping[str, Any]]:
    selected = [
        task
        for task in tasks or []
        if isinstance(task, Mapping) and task.get("state") != "cancelled"
    ]
    selected.sort(key=plan_engine._suffix)
    return selected


def build_batch(
    metadata: Mapping[str, Any],
    *,
    sprint: str,
    developer: str,
    round_number: int,
    kind: str,
    tasks: Iterable[Any],
    sent_at: str | None = None,
) -> dict[str, Any]:
    """One batch section: plan version, full capacity snapshot, bundle, tasks."""
    selected = _batch_tasks(metadata, tasks)
    bundle = plan_engine.consent_bundle(metadata, selected)
    basis = metadata.get("capacity_basis") if isinstance(metadata.get("capacity_basis"), Mapping) else {}
    snapshot = basis.get("snapshot") if isinstance(basis, Mapping) else None
    snapshot = dict(snapshot) if isinstance(snapshot, Mapping) else {}
    return {
        "review_id": batch_review_id(sprint, developer, round_number),
        "developer": developer,
        "round": round_number,
        "kind": kind,
        "plan_version": bundle["plan_version"],
        "capacity_snapshot": snapshot,
        "capacity_snapshot_hash": bundle["capacity_hash"],
        "tasks": [
            {
                "id": item["id"],
                "hours": _num(
                    next(
                        (
                            task.get("hours_needed")
                            for task in selected
                            if str(task.get("id")) == item["id"]
                        ),
                        None,
                    )
                ),
                "task_hash": item["hash"],
                "decision": "pending",
            }
            for item in bundle["tasks"]
        ],
        "report": {
            "sent_at": sent_at,
            "message_id": None,
            "permalink": None,
            "body_sha256": None,
        },
        "decision": None,
        "decided_by": None,
        "decided_at": None,
        "notes": None,
        "late": False,
        "consent_at": None,
        "sprint_started_at": None,
        "state": "open",
        "edits": [],
        "escalation": {"at": None, "reason": None},
        "consent": None,
    }


def batch_for_task(
    record: Mapping[str, Any] | None, task_id: str
) -> Mapping[str, Any] | None:
    """The accepted batch that governs ``task_id``; a later round supersedes one before it."""
    if not isinstance(record, Mapping):
        return None
    for batch in reversed(list(record.get("batches") or [])):
        if not isinstance(batch, Mapping) or batch.get("decision") != "accepted":
            continue
        if any(
            isinstance(item, Mapping) and str(item.get("id")) == str(task_id)
            for item in batch.get("tasks") or []
        ):
            return batch
    return None


def internal_bundle(batch: Mapping[str, Any]) -> dict[str, Any]:
    """The bundle shape :func:`plan.verify_bundle` recomputes.

    Tasks withdrawn from the batch (cancelled) or expired are not part of the
    live plan, so they drop out of the bundle; the record still keeps their row
    and decision.
    """
    return {
        "plan_version": batch.get("plan_version"),
        "capacity_hash": batch.get("capacity_snapshot_hash"),
        "tasks": [
            {"id": item.get("id"), "hash": item.get("task_hash")}
            for item in batch.get("tasks") or []
            if isinstance(item, Mapping)
            and item.get("decision") not in ("cancelled", "expired")
        ],
    }


def consent_from_bundle(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """The stored consent shape: plan version + capacity hash + per-task hashes."""
    hashes = {
        str(item.get("id")): str(item.get("hash"))
        for item in bundle.get("tasks") or []
        if isinstance(item, Mapping)
    }
    return {
        "plan_version": bundle.get("plan_version"),
        "capacity_snapshot_hash": bundle.get("capacity_hash"),
        "task_hashes": hashes,
    }


def batch_tasks_by_id(metadata: Mapping[str, Any], batch: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    ids = [str(item.get("id")) for item in batch.get("tasks") or [] if isinstance(item, Mapping)]
    wanted = set(ids)
    return [
        task
        for task in metadata.get("tasks") or []
        if isinstance(task, Mapping) and str(task.get("id")) in wanted
    ]


def apply_open(
    metadata: dict[str, Any],
    batch: dict[str, Any],
    *,
    developer: str,
    actor: str,
) -> None:
    """Move the batch's tasks into manager review and freeze exactly those ids."""
    ids = [str(item.get("id")) for item in batch.get("tasks") or []]
    review = metadata.get("review") if isinstance(metadata.get("review"), dict) else {}
    round_number = batch.get("round") or 1
    review.update(
        {
            "round": round_number,
            "plan_version": batch.get("plan_version"),
            "open_batch": ids,
            "last_decision": None,
            "last_reviewed_by": None,
            "last_reviewed_at": None,
            "report_sent_at": batch.get("report", {}).get("sent_at"),
        }
    )
    metadata["review"] = review
    wanted = set(ids)
    for task in metadata.get("tasks") or []:
        if not isinstance(task, dict) or str(task.get("id")) not in wanted:
            continue
        task["state"] = "manager_review"
        task["manager_consent"] = "pending"
        task["manager_consent_by"] = None
        task["manager_consent_at"] = None
        task["manager_consent_round"] = round_number
    _audit(
        metadata,
        actor=actor,
        role="manager",
        action="review.batch_opened",
        detail=f"batch {batch.get('review_id')} opened with {len(ids)} task(s)",
    )
    _finish(metadata, actor=actor)


def apply_accept(
    metadata: dict[str, Any],
    batch: Mapping[str, Any],
    *,
    admin: str,
    at: str,
    late: bool,
    sprint_started_at: str | None = None,
    self_consent_roles: Sequence[str] = (),
) -> None:
    """Approve every task in one batch and clear the frozen set.

    ``self_consent_roles`` is non-empty when the deciding admin is also the
    batch's developer or an assignee (D2, ADR 0005). The consent is then marked
    ``self_consented`` with ``consent_source: self_consent`` and bound to the
    material content through ``consent_hash``, exactly as the other
    non-review consent paths are. It is still an explicit decision: nothing is
    approved without this call.
    """
    ids = {str(item.get("id")) for item in batch.get("tasks") or []}
    round_number = batch.get("round") or 1
    self_consent = bool(self_consent_roles)
    for task in metadata.get("tasks") or []:
        if not isinstance(task, dict) or str(task.get("id")) not in ids:
            continue
        task["state"] = "approved"
        task["manager_consent"] = "approved"
        task["manager_consent_by"] = admin
        task["manager_consent_at"] = at
        task["manager_consent_round"] = round_number
        if self_consent:
            task["self_consented"] = True
            task["consent_source"] = "self_consent"
            task["consent_hash"] = plan_engine.task_hash(task)
        else:
            task["consent_source"] = "review"
    review = metadata.get("review") if isinstance(metadata.get("review"), dict) else {}
    review.update(
        {
            "round": round_number + 1 if batch.get("kind") == "adhoc" else round_number,
            "open_batch": [],
            "last_decision": "accepted",
            "last_reviewed_by": admin,
            "last_reviewed_at": at,
            "late_consent": bool(late),
            "consent_at": at,
            "sprint_started_at": sprint_started_at,
            "escalated": False,
            "escalation_reason": None,
        }
    )
    metadata["review"] = review
    _audit(
        metadata,
        actor=admin,
        role="manager",
        action="review.accepted",
        detail=(
            f"batch {batch.get('review_id')} accepted for round {round_number}"
            + (" (late)" if late else "")
        ),
    )
    if self_consent:
        _audit(
            metadata,
            actor=admin,
            role="manager",
            action="review.self_consented",
            detail=(
                f"batch {batch.get('review_id')} self-consented by {admin} "
                f"as {', '.join(dict.fromkeys(self_consent_roles))}"
            ),
        )
    _finish(metadata, actor=admin)


def apply_send_back(
    metadata: dict[str, Any],
    batch: Mapping[str, Any],
    *,
    admin: str,
    at: str,
    note: str,
    escalate: bool,
    refinement_rounds: int | None = None,
) -> int:
    """Move every batch task to ``needs_refinement`` and count the refinement.

    ``refinement_rounds`` is separate from ``round``: a send-back consumes one
    refinement (three per developer per sprint), while an ad-hoc approval moves
    the consent round and consumes none. At the cap the record keeps the batch
    open for the admin's final accept/edit/cancel; the Draft flags the
    escalation and a later open is refused by the command layer.
    """
    ids = {str(item.get("id")) for item in batch.get("tasks") or []}
    round_number = batch.get("round") or 1
    for task in metadata.get("tasks") or []:
        if not isinstance(task, dict) or str(task.get("id")) not in ids:
            continue
        task["state"] = "needs_refinement"
        task["manager_consent"] = "sent_back"
        task["manager_consent_by"] = admin
        task["manager_consent_at"] = at
        task["manager_consent_round"] = round_number
    review = metadata.get("review") if isinstance(metadata.get("review"), dict) else {}
    if refinement_rounds is None:
        refinement_rounds = int(review.get("refinement_rounds") or 0) + 1
    review.update(
        {
            "refinement_rounds": refinement_rounds,
            "round": round_number,
            "open_batch": [],
            "last_decision": "sent_back",
            "last_reviewed_by": admin,
            "last_reviewed_at": at,
            "escalated": bool(escalate),
            "escalation_reason": "round_cap" if escalate else None,
        }
    )
    metadata["review"] = review
    _audit(
        metadata,
        actor=admin,
        role="manager",
        action="review.sent_back",
        detail=(
            f"batch {batch.get('review_id')} sent back for round {round_number} "
            f"(refinement {refinement_rounds}): {note}"
            + (" (refinement cap escalated)" if escalate else "")
        ),
    )
    _finish(metadata, actor=admin)
    return refinement_rounds


def apply_expire(
    metadata: dict[str, Any],
    batch: Mapping[str, Any],
    *,
    at: str,
    reason: str = "consent_expired",
) -> list[str]:
    """Cancel every undecided batch task at close; no Jira write, no carry."""
    ids = [str(item.get("id")) for item in batch.get("tasks") or []]
    for task in metadata.get("tasks") or []:
        if not isinstance(task, dict) or str(task.get("id")) not in ids:
            continue
        task["state"] = "cancelled"
        task["updated_at"] = at
        task["updated_by"] = "scheduler"
        _audit(
            metadata,
            actor="scheduler",
            role="scheduler",
            action="review.expired",
            detail=f"batch {batch.get('review_id')} expired at close ({reason})",
            task_id=str(task.get("id")),
        )
    review = metadata.get("review") if isinstance(metadata.get("review"), dict) else {}
    open_batch = [str(item) for item in review.get("open_batch") or []]
    review["open_batch"] = [item for item in open_batch if item not in set(ids)]
    review.update(
        {
            "last_decision": "expired",
            "last_reviewed_by": "scheduler",
            "last_reviewed_at": at,
            "escalated": False,
            "escalation_reason": None,
        }
    )
    metadata["review"] = review
    _recompute_planned(metadata)
    _finish(metadata, actor="scheduler")
    return ids


def _recompute_planned(metadata: dict[str, Any]) -> None:
    """Refresh planned hours and utilization after a close-time cancellation."""
    planned = 0.0
    for task in metadata.get("tasks") or []:
        if not isinstance(task, Mapping) or task.get("state") == "cancelled":
            continue
        hours = task.get("hours_needed")
        if isinstance(hours, (int, float)) and not isinstance(hours, bool):
            planned += float(hours)
    planned = round(planned, 6)
    metadata["planned_hours"] = int(planned) if planned.is_integer() else planned
    capacity = metadata.get("capacity_hours")
    if isinstance(capacity, (int, float)) and not isinstance(capacity, bool) and capacity > 0:
        metadata["utilization_pct"] = round(planned / float(capacity) * 100, 1)
    else:
        metadata["utilization_pct"] = None
    if metadata.get("capacity_status") == "computed":
        metadata["capacity_status"] = "stale"


def apply_assignment_expire(
    metadata: dict[str, Any],
    task_ids: Iterable[str],
    *,
    at: str,
    reason: str = "consent_expired",
) -> list[str]:
    """Cancel unconfirmed manager-assigned tasks at the close tick.

    A manager-assigned task never entered a review batch, so there is no batch
    record to close; the Draft audit is the evidence, exactly like an expired
    undecided batch. It is never written and never carried.
    """
    wanted = {str(item) for item in task_ids}
    expired: list[str] = []
    for task in metadata.get("tasks") or []:
        if not isinstance(task, dict) or str(task.get("id")) not in wanted:
            continue
        if task.get("state") == "cancelled":
            continue
        task["state"] = "cancelled"
        task["updated_at"] = at
        task["updated_by"] = "scheduler"
        _audit(
            metadata,
            actor="scheduler",
            role="scheduler",
            action="review.expired",
            detail=(
                "manager-assigned task expired at close "
                f"({reason}); assignee confirmation was pending"
            ),
            task_id=str(task.get("id")),
        )
        expired.append(str(task.get("id")))
    if expired:
        _recompute_planned(metadata)
        _finish(metadata, actor="scheduler")
    return expired


def _audit(
    metadata: dict[str, Any],
    *,
    actor: str,
    role: str,
    action: str,
    detail: str,
    task_id: str | None = None,
) -> None:
    entries = metadata.get("audit")
    if not isinstance(entries, list):
        entries = []
        metadata["audit"] = entries
    entries.append(
        {
            "seq": len(entries) + 1,
            "at": model.now_iso(),
            "by": actor,
            "role": role,
            "action": action,
            "task_id": task_id,
            "detail": detail,
        }
    )


def _finish(metadata: dict[str, Any], *, actor: str) -> None:
    state, reason = model.derive_state(metadata.get("tasks") or [])
    metadata["state"] = state
    metadata["state_reason"] = reason
    metadata["updated_at"] = model.now_iso()
    metadata["updated_by"] = actor
    metadata["revision"] = int(metadata.get("revision") or 0) + 1


def record_exception(
    record: dict[str, Any],
    *,
    developer: str,
    kind: str,
    detail: str,
    at: str,
) -> dict[str, Any]:
    """Record a private exception beside the batches (never a team post)."""
    entry = {"developer": developer, "kind": kind, "detail": detail, "at": at}
    primary = record.get("primary_report")
    if isinstance(primary, dict):
        entries = primary.get("exceptions")
        if not isinstance(entries, list):
            entries = []
            primary["exceptions"] = entries
        entries.append(dict(entry))
        return entry
    entries = record.get("exceptions")
    if not isinstance(entries, list):
        entries = []
        record["exceptions"] = entries
    entries.append(dict(entry))
    return entry


# ── Report rendering ────────────────────────────────────────────────────────


def _snapshot_summary(metadata: Mapping[str, Any]) -> dict[str, Any]:
    capacity = _num(metadata.get("capacity_hours"))
    planned = _num(metadata.get("planned_hours"))
    headroom = (
        round(float(capacity) - float(planned), 6)
        if capacity is not None and planned is not None
        else None
    )
    utilization = metadata.get("utilization_pct")
    gap = (
        round(max(0.0, float(planned) - float(capacity)), 6)
        if capacity is not None and planned is not None
        else 0
    )
    consent = metadata.get("overload_consent") if isinstance(metadata.get("overload_consent"), Mapping) else {}
    return {
        "capacity_hours": capacity,
        "planned_hours": planned,
        "headroom_hours": _num(headroom) if headroom is not None else None,
        "utilization_pct": utilization,
        "gap_hours": _num(gap),
        "overload": bool(gap and gap > 0),
        "consent": consent,
    }


def task_report_flags(task: Mapping[str, Any], metadata: Mapping[str, Any]) -> list[str]:
    flags: list[str] = []
    summary = _snapshot_summary(metadata)
    if summary["overload"] or (summary["consent"].get("gap_hours") or 0) > 0:
        flags.append("overload")
    dedup_status = task.get("dedup_status")
    if dedup_status and dedup_status != "clear":
        flags.append("dedup")
    if task.get("dedup_resolution") == "update_existing":
        flags.append("dedup")
    if task.get("phase") == "mid-sprint":
        flags.append("late_intake")
    if task.get("origin") == "carried":
        flags.append("carried")
    if task.get("self_consented"):
        flags.append("self_consented")
    seen: list[str] = []
    for flag in flags:
        if flag not in seen:
            seen.append(flag)
    return seen


def _dedup_cell(task: Mapping[str, Any]) -> str:
    status = _text(task.get("dedup_status"))
    resolution = task.get("dedup_resolution")
    key = task.get("dedup_resolution_key")
    if resolution == "update_existing" and key:
        return f"update_existing {key}"
    if resolution == "new":
        return f"{status} · new"
    return status


def _developer_block(
    readiness: Readiness,
    *,
    batch: Mapping[str, Any] | None,
    batch_tasks: Sequence[Mapping[str, Any]],
) -> list[str]:
    metadata = readiness.metadata or {}
    display_name = str(metadata.get("display_name") or readiness.developer)
    lines = [f"## {readiness.developer} — {display_name}", ""]
    if readiness.status == "no_tasks":
        lines.extend(["آماده — بدون تسک. تصمیمی لازم نیست.", ""])
        return lines

    summary = _snapshot_summary(metadata)
    capacity = summary["capacity_hours"]
    planned = summary["planned_hours"]
    utilization = summary["utilization_pct"]
    headroom = summary["headroom_hours"]
    consent = summary["consent"]
    capacity_line = (
        f"ظرفیت {_hours(capacity)} · برنامه‌ریزی‌شده {_hours(planned)} · "
        f"بهره‌برداری {utilization if utilization is not None else '—'}% · "
        f"باقی‌مانده {_hours(headroom)}"
    )
    if summary["overload"]:
        if consent.get("consented"):
            capacity_line += (
                f" · شکاف {_hours(summary['gap_hours'])} · تأیید اضافه‌بار: ثبت شده "
                f"{_text(consent.get('consented_at'))}"
            )
        else:
            capacity_line += f" · شکاف {_hours(summary['gap_hours'])} · تأیید اضافه‌بار: ندارد"
    else:
        capacity_line += " · تأیید اضافه‌بار لازم نیست"
    lines.append(capacity_line)
    round_number = (batch or {}).get("round") or 1
    batch_hours = sum(float(task.get("hours_needed") or 0) for task in batch_tasks)
    lines.append(
        f"تأیید: pending · دور {round_number} · {len(batch_tasks)} تسک · "
        f"{_hours(_num(batch_hours))}"
    )
    lines.extend(["", "| تسک | ساعت | منشأ | تکراری | نشانه‌ها |", "|---|---|---|---|---|"])
    for task in batch_tasks:
        flags = task_report_flags(task, metadata)
        flag_text = ", ".join(flags) if flags else "—"
        lines.append(
            "| "
            + " | ".join(
                _cell(value)
                for value in (
                    f"{task.get('id')} {task.get('title') or ''}".strip(),
                    _hours(task.get("hours_needed")),
                    _text(task.get("origin")),
                    _dedup_cell(task),
                    flag_text,
                )
            )
            + " |"
        )
    lines.extend(
        [
            "",
            f"تصمیم: `accept {readiness.developer}` · "
            f"`edit <task-id> <field> <value>` · `send-back {readiness.developer} <note>`",
            "",
        ]
    )
    return lines


def render_report(
    *,
    sprint: str,
    sprint_number: int | None,
    start_date: date,
    end_date: date,
    method: str,
    sent_at: datetime,
    blocks: Sequence[tuple[Readiness, Mapping[str, Any] | None]],
    exceptions: Sequence[Mapping[str, Any]],
    kind: str = "primary",
    developer: str | None = None,
    team_metrics: Mapping[str, Any] | None = None,
    pending_proposals: Mapping[str, Any] | None = None,
) -> str:
    """Render the exact Markdown posted to the management channel."""
    batch_blocks = [(readiness, batch) for readiness, batch in blocks]
    task_count = sum(
        len([task for task in (readiness.tasks or [])]) for readiness, _batch in batch_blocks
    )
    hours = 0.0
    capacity = 0.0
    overload = 0
    for readiness, _batch in batch_blocks:
        metadata = readiness.metadata or {}
        for task in readiness.tasks or []:
            hours += float(task.get("hours_needed") or 0)
        summary = _snapshot_summary(metadata)
        if summary["capacity_hours"]:
            capacity += float(summary["capacity_hours"])
        if summary["overload"]:
            overload += 1

    if kind == "supplemental":
        heading = f"# {sprint} برنامه‌ریزی — بازبینی تکمیلی: {developer or 'توسعه‌دهنده'}"
    elif kind == "adhoc":
        heading = f"# {sprint} بازبینی موردی — {developer or 'توسعه‌دهنده'}"
    else:
        heading = f"# {sprint} برنامه‌ریزی — بازبینی مدیر"
    lines = [
        heading,
        "",
        f"اسپرینت: {sprint} · {language.format_range(start_date, end_date)} · {method}",
        f"گزارش: {sent_at.strftime('%Y-%m-%d %H:%M')} · توسعه‌دهنده‌ها "
        f"{len(blocks) + len(exceptions)} · "
        f"تسک‌ها {task_count} · ساعت {_hours(_num(hours))} · ظرفیت {_hours(_num(capacity))}",
        f"اضافه‌بار: {overload} · آماده‌نشده: {len(exceptions)}",
        "",
    ]
    if kind == "primary":
        from . import metrics as metrics_engine

        lines.extend(metrics_engine.counter_table_lines(team_metrics or {}))

    for readiness, batch in batch_blocks:
        batch_tasks = list(readiness.tasks or [])
        lines.extend(_developer_block(readiness, batch=batch, batch_tasks=batch_tasks))

    lines.extend(["## استثناها", ""])
    if exceptions:
        for exception in exceptions:
            lines.append(
                f"- {exception.get('developer')} — {exception.get('detail')}. "
                "یک پیام مستقیم برایشان فرستاده شد."
            )
    else:
        lines.append("—")
    if kind == "primary":
        from . import metrics as metrics_engine

        lines.append("")
        lines.extend(metrics_engine.pending_section_lines(pending_proposals))
    lines.extend(
        [
            "",
            "## دستورها",
            "",
            "`accept <developer>` · `accept all` · `edit <task-id> <field> <value>` ·",
            "`send-back <developer> <note>` · `cancel <task-id> <reason>` · `status`",
            "",
        ]
    )
    if kind == "adhoc":
        lines.append(
            "این کار میان‌اسپرینت است: تأیید، ایشو را فوراً می‌نویسد وقتی اسپرینت فعال "
            "است و در غیر این صورت منتظر نویسنده می‌ماند. سکوت به معنای تأیید نیست؛ "
            "تسک بدون تصمیم در پایان اسپرینت منقضی می‌شود."
        )
    else:
        lines.append(
            f"تأیید پیش از {language.format_date(start_date)} 00:05 نشانه دیرهنگام را دور می‌کند. "
            "تأیید خودکار وجود ندارد."
        )
    return "\n".join(lines) + "\n"


def render_notice(
    *,
    sprint: str,
    sprint_number: int | None,
    start_date: date,
    end_date: date,
    method: str,
    sent_at: datetime,
    exceptions: Sequence[Mapping[str, Any]],
) -> str:
    """The short notice sent when nobody is ready; no batch opens."""
    lines = [
        f"# {sprint} برنامه‌ریزی — بازبینی مدیر",
        "",
        f"اسپرینت: {sprint} · {language.format_range(start_date, end_date)} · {method}",
        f"گزارش: {sent_at.strftime('%Y-%m-%d %H:%M')}",
        "هنوز هیچ توسعه‌دهنده‌ای برای بازبینی مدیر آماده نیست. هیچ دسته‌ای باز نشد.",
        "",
        "## استثناها",
        "",
    ]
    if exceptions:
        for exception in exceptions:
            lines.append(
                f"- {exception.get('developer')} — {exception.get('detail')}. "
                "یک پیام مستقیم برایشان فرستاده شد."
            )
    else:
        lines.append("—")
    lines.extend(
        [
            "",
            "## دستورها",
            "",
            "`accept <developer>` · `accept all` · `edit <task-id> <field> <value>` ·",
            "`send-back <developer> <note>` · `cancel <task-id> <reason>` · `status`",
            "",
            "تأیید خودکار وجود ندارد.",
        ]
    )
    return "\n".join(lines) + "\n"


# ── Decision notices (D7) ───────────────────────────────────────────────────

NOTICE_ACTIONS = ("accept", "edit", "send-back", "cancel-task", "expired")

# The outcome word that follows ``Nabat · <sprint> ·`` in the header.
NOTICE_HEADERS = {
    "accept": "تأیید شد",
    "edit": "ویرایش شد",
    "send-back": "بازگردانده شد",
    "cancel-task": "لغو شد",
    "expired": "پایان اسپرینت",
}

# Persian labels for the editable content fields; the command layer renders the
# value, never the YAML field name, into the developer's DM.
NOTICE_FIELD_LABELS = {
    "title": "عنوان",
    "cause": "علت",
    "proposed_solution": "راه‌حل پیشنهادی",
    "acceptance_criteria": "معیار پذیرش",
    "hours_needed": "ساعت",
}

# The truthful write line, one shape per writer outcome. A Jira key only ever
# appears when the writer returned one.
WRITE_LINES = {
    "written": "در Jira ثبت شد",
    "pending": "هنوز در Jira ثبت نشده؛ تلاش دوباره انجام می‌شود",
    "failed": "ثبت در Jira ناموفق بود؛ تلاش دوباره انجام می‌شود",
    "sprint_start": "ثبت در Jira به جریان آغاز اسپرینت واگذار شد",
    "scheduled": "ثبت در Jira طبق زمان‌بندی انجام می‌شود",
}


def notice_number(value: Any) -> str:
    """Hours and other numbers stay Latin in person-facing copy."""
    number = _num(value)
    if number is None:
        return _text(value)
    return f"{int(number)}" if float(number).is_integer() else f"{number:g}"


def notice_hours(value: Any) -> str:
    """Team copy spells hours ``«8 ساعت»`` with Latin digits."""
    number = _num(value)
    if number is None:
        return "—"
    return f"{notice_number(number)} ساعت"


def decision_notice_key(
    *,
    review_id: Any,
    action: str,
    at: str,
    body: str,
    task_id: Any = None,
) -> str:
    """The content-addressed ledger key of one decision event.

    ``<review_id>:<action>[:<task_id>]:<short hash of (at, body)>`` makes a
    retry idempotent while a second edit the same day is a distinct event.
    Expiry is once per review: ``<review_id>:expired``.
    """
    if action == "expired":
        return f"{review_id}:expired"
    digest = hashlib.sha256(f"{at}\n{body}".encode("utf-8")).hexdigest()[:12]
    parts = [str(review_id), str(action)]
    if task_id:
        parts.append(str(task_id))
    parts.append(digest)
    return ":".join(parts)


def _notice_write_line(write: Mapping[str, Any] | None) -> str:
    state = str((write or {}).get("status") or "scheduled")
    line = WRITE_LINES.get(state, WRITE_LINES["scheduled"])
    key = (write or {}).get("key")
    if state == "written" and key:
        return f"{line} ({key})"
    return line


def _notice_value(field: str, value: Any) -> str:
    if field == "hours_needed":
        return notice_hours(value)
    return _text(value)


def _render_accept(payload: Mapping[str, Any]) -> list[str]:
    lines = [
        f"مدیر ({payload.get('admin')}) دسته شما را تأیید کرد.",
    ]
    for task in payload.get("tasks") or []:
        if not isinstance(task, Mapping):
            continue
        lines.append(
            f"- {task.get('id')} · {notice_hours(task.get('hours'))} · "
            f"{_notice_write_line(task.get('write') if isinstance(task.get('write'), Mapping) else {})}"
        )
    return lines


def _render_edit(payload: Mapping[str, Any]) -> list[str]:
    field = str(payload.get("field") or "")
    label = NOTICE_FIELD_LABELS.get(field, field)
    task_id = payload.get("task_id")
    lines = [f"مدیر ({payload.get('admin')}) تسک {task_id} را ویرایش کرد."]
    old = payload.get("old")
    new = payload.get("new")
    if field in ("title", "hours_needed") and old is not None:
        lines.append(
            f"- {label}: {_notice_value(field, old)} → {_notice_value(field, new)}"
        )
    else:
        # Long text: the new value only, so the DM stays readable.
        lines.append(f"- {label}: {_notice_value(field, new)}")
    lines.append("برنامه دوباره محاسبه شد؛ نیازی به تأیید دوباره نیست.")
    if payload.get("paused"):
        lines.append(
            "برنامه از ظرفیت گذشت؛ برای ادامه `consent overload` را اجرا کنید."
        )
    return lines


def _render_send_back(payload: Mapping[str, Any]) -> list[str]:
    round_number = payload.get("round")
    if payload.get("escalated"):
        # At the cap the fraction is dropped: there is no next refinement.
        opening = (
            f"مدیر ({payload.get('admin')}) دسته شما را بازگرداند "
            f"(دور {round_number})."
        )
    else:
        opening = (
            f"مدیر ({payload.get('admin')}) دسته شما را برای اصلاح بازگرداند "
            f"(دور {round_number}، اصلاح {payload.get('refinement_rounds')} "
            f"از {payload.get('cap')})."
        )
    lines = [opening, f"یادداشت مدیر: {payload.get('note')}"]
    if payload.get("escalated"):
        lines.append(
            "دورهای اصلاح به سقف رسید؛ مدیر اکنون درباره این دسته تصمیم می‌گیرد "
            "و `submit` دوباره لازم نیست."
        )
    else:
        lines.append("تسک‌ها را به‌روز کنید و دوباره `submit` کنید.")
    return lines


def _render_cancel(payload: Mapping[str, Any]) -> list[str]:
    lines = [
        f"مدیر ({payload.get('admin')}) تسک {payload.get('task_id')} را لغو کرد.",
        f"دلیل: {payload.get('reason')}",
    ]
    if payload.get("closed"):
        lines.append("دسته بسته شد؛ تسک دیگری در آن نمانده است.")
    else:
        lines.append("دسته باز می‌ماند؛ تسک‌های دیگر منتظر تصمیم‌اند.")
    return lines


def _render_expired(payload: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    task_ids = [str(item) for item in payload.get("task_ids") or []]
    if task_ids:
        lines.append("پیشنهادهای تصمیم‌نشده شما در پایان اسپرینت منقضی شد:")
        lines.extend(f"- {task_id}" for task_id in task_ids)
    assignee = [str(item) for item in payload.get("assignee_task_ids") or []]
    if assignee:
        lines.append("تأیید تخصیص مدیر برای این تسک‌ها هم منقضی شد:")
        lines.extend(f"- {task_id}" for task_id in assignee)
    hours = payload.get("hours")
    if _num(hours):
        lines.append(f"مجموع: {notice_hours(hours)}")
    lines.append(
        "هیچ چیزی در Jira نوشته نشد و هیچ چیزی به اسپرینت بعد منتقل نشد."
    )
    return lines


def render_decision_notice(payload: Mapping[str, Any]) -> str:
    """The one private Persian DM for a decision event (D7).

    Human decisions name the admin; the automatic expiry speaks as
    ``پایان اسپرینت``. No emoji, Latin identifiers and numbers, Persian labels,
    and a truthful write line — a key appears only when the writer returned it.
    """
    action = str(payload.get("action") or "")
    sprint = str(payload.get("sprint") or "")
    outcome = NOTICE_HEADERS.get(action, "تصمیم")
    lines = [f"Nabat · {sprint} · {outcome}"]
    renderer = {
        "accept": _render_accept,
        "edit": _render_edit,
        "send-back": _render_send_back,
        "cancel-task": _render_cancel,
        "expired": _render_expired,
    }.get(action)
    if renderer is not None:
        lines.extend(renderer(payload))
    return "\n".join(lines)


# ── Record skeleton and body ────────────────────────────────────────────────


def new_record(
    *,
    sprint: str,
    sprint_number: int | None,
    timezone: str,
    at: str,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "template_version": TEMPLATE_VERSION,
        "sprint": sprint,
        "sprint_number": sprint_number,
        "timezone": timezone,
        "primary_report": None,
        "batches": [],
        "report_log": [],
        "created_at": at,
        "updated_at": at,
    }


def report_log_entry(
    *, review_id: str, at: str, kind: str, text: str
) -> dict[str, Any]:
    return {
        "review_id": review_id,
        "at": at,
        "kind": kind,
        "sha256": digest_text(text),
        "text": text,
    }


def _yaml_block(value: Any) -> list[str]:
    import yaml

    return yaml.safe_dump(
        value, sort_keys=False, allow_unicode=True, default_flow_style=False
    ).rstrip("\n").splitlines()


def render_record_body(record: Mapping[str, Any]) -> str:
    batches = [item for item in record.get("batches") or [] if isinstance(item, Mapping)]
    report_log = [item for item in record.get("report_log") or [] if isinstance(item, Mapping)]
    primary = record.get("primary_report") if isinstance(record.get("primary_report"), Mapping) else None
    accepted = sum(1 for batch in batches if batch.get("decision") == "accepted")
    sent_back = sum(1 for batch in batches if batch.get("decision") == "sent_back")
    open_batches = sum(1 for batch in batches if batch.get("decision") is None)
    exceptions = primary.get("exceptions") if primary else []
    late = sum(1 for batch in batches if batch.get("late"))

    lines = [
        f"{language.HEADINGS['manager_review']} {_text(record.get('sprint'))}",
        "",
        f"> سند تأیید برای {_text(record.get('sprint'))} "
        f"({_text(record.get('sprint_number'))}). فقط برای ادمین؛ در کانال تیم منتشر نمی‌شود.",
        f"> از روی frontmatter ساخته شده است. آخرین به‌روزرسانی {_text(record.get('updated_at'))}.",
        "",
        language.HEADINGS["summary"],
        "",
        language.FIELD_VALUE_HEADER,
        language.TABLE_SEPARATOR,
        f"| اسپرینت | {_text(record.get('sprint'))} ({_text(record.get('sprint_number'))}) |",
    ]
    if primary:
        link = primary.get("permalink") or ""
        lines.append(
            f"| گزارش اصلی | {_text(primary.get('sent_at'))}"
            + (f" · [thread]({link})" if link else "")
            + " |"
        )
    else:
        lines.append("| گزارش اصلی | — |")
    lines.extend(
        [
            f"| توسعه‌دهندگان در گزارش | {len(batches) + (len(exceptions) if exceptions else 0)} |",
            f"| دسته‌ها | {len(batches)} ({accepted} تأییدشده، {sent_back} بازگشتی، "
            f"{open_batches} باز) |",
            f"| استثناها | {len(exceptions)} |",
            f"| تأییدهای دیرهنگام | {late} |",
            "",
            language.HEADINGS["batches"],
            "",
        ]
    )

    if not batches:
        lines.extend(["—", ""])
    for batch in batches:
        decision = batch.get("decision") or "_در انتظار تصمیم._"
        lines.extend(
            [
                f"### {_text(batch.get('review_id'))} — {_text(batch.get('developer'))} — "
                f"{decision}",
                "",
                language.FIELD_VALUE_HEADER,
                language.TABLE_SEPARATOR,
                f"| نوع / دور | {_text(batch.get('kind'))} / {_text(batch.get('round'))} |",
                f"| وضعیت | {_text(batch.get('state'))} |",
                f"| نسخه برنامه | {_text(batch.get('plan_version'))} |",
            ]
        )
        snapshot = batch.get("capacity_snapshot") if isinstance(batch.get("capacity_snapshot"), Mapping) else {}
        counts = snapshot.get("counts") if isinstance(snapshot.get("counts"), Mapping) else {}
        planned = snapshot.get("planned") if isinstance(snapshot.get("planned"), Mapping) else {}
        consent = snapshot.get("overload_consent") if isinstance(snapshot.get("overload_consent"), Mapping) else {}
        lines.extend(
            [
                f"| ظرفیت | {_hours(counts.get('capacity_hours'))} · برنامه‌ریزی‌شده "
                f"{_hours(planned.get('hours'))} · شکاف {_hours(planned.get('gap_hours'))} |",
                f"| تأیید اضافه‌بار | {str(bool(consent.get('consented'))).lower()} |",
                f"| تصمیم | {_text(batch.get('decision'))} · {_text(batch.get('decided_by'))} · "
                f"{_text(batch.get('decided_at'))} |",
                f"| دیرهنگام | {str(bool(batch.get('late'))).lower()} |",
                "",
                "#### تسک‌ها",
                "",
                "| تسک | ساعت | هش تسک | تصمیم |",
                "|---|---|---|---|",
            ]
        )
        for item in batch.get("tasks") or []:
            if not isinstance(item, Mapping):
                continue
            hours = item.get("hours")
            lines.append(
                f"| {_text(item.get('id'))} | {_hours(hours)} | {_text(item.get('task_hash'))} | "
                f"{_text(item.get('decision'))} |"
            )
        lines.extend(["", language.HEADINGS["edits"], ""])
        edits = [item for item in batch.get("edits") or [] if isinstance(item, Mapping)]
        if not edits:
            lines.append("—")
        else:
            lines.extend(
                [
                    "| زمان | توسط | تسک | فیلد | از | به | نسخه برنامه پس از ویرایش |",
                    "|---|---|---|---|---|---|---|",
                ]
            )
            for edit in edits:
                lines.append(
                    "| "
                    + " | ".join(
                        _cell(value)
                        for value in (
                            _text(edit.get("at")),
                            _text(edit.get("by")),
                            _text(edit.get("task_id")),
                            _text(edit.get("field")),
                            _text(edit.get("from")),
                            _text(edit.get("to")),
                            _text(edit.get("plan_version_after")),
                        )
                    )
                    + " |"
                )
        lines.extend(["", language.HEADINGS["consent"], ""])
        if batch.get("consent"):
            lines.extend(["```yaml", *_yaml_block(batch.get("consent")), "```"])
        else:
            lines.append("_در انتظار تصمیم._")
        lines.append("")

    lines.extend([language.HEADINGS["report_log"], ""])
    if not report_log:
        lines.extend(["—", ""])
    for entry in report_log:
        lines.extend(
            [
                f"### {_text(entry.get('kind'))} — {_text(entry.get('at'))} — "
                f"{_text(entry.get('review_id'))}",
                "",
                "```text",
                str(entry.get("text") or "").rstrip("\n"),
                "```",
                "",
            ]
        )
    lines.extend(
        [
            language.HEADINGS["metrics_captured"],
            "",
            "- خانواده‌های ثبت‌شده در این سند: `review.*`، `notify.*`، `task.updated`، "
            "`task.cancelled`.",
            "- هر تصمیم رویداد خود را از مسیر متریک ثبت می‌کند؛ این فایل هیچ متریکی "
            "ذخیره نمی‌کند.",
            "",
        ]
    )
    return "\n".join(lines)
