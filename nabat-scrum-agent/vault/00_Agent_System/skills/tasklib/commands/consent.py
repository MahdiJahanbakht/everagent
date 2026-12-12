"""``consent overload``: bind the developer's gap acceptance to one plan version.

The helper computes the current plan version, refuses a consent that has no
real gap or that cannot help (zero capacity with tasks), and records the
consent under the record lock. The record is only valid while its
``plan_version`` equals the current plan version; any material task, capacity,
or declaration change invalidates it without deleting the audit history.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .. import capacity as capacity_engine
from .. import diagnostics, envelope, feature, locking, model, plan as plan_engine, rbac
from ..errors import TaskError
from . import capacity as capacity_commands
from . import draft as draft_commands
from . import plan as plan_commands
from . import review as review_commands

SKILL = "task-intake"


def _consent_record(metadata: Mapping[str, Any], *, actor: str, note: str | None) -> dict[str, Any]:
    """Validate the gap and build the record, or raise the refusal code."""
    gate = plan_engine.review_gate(metadata)
    status = metadata.get("capacity_status")
    if status != "computed":
        raise capacity_engine.CapacityError(
            f"capacity is {status or 'unknown'}; compute it before consenting to overload",
            code="STALE_CAPACITY",
            details={"capacity_status": status, "reasons": gate.reasons},
        )
    if gate.task_count == 0:
        raise plan_engine.PlanError(
            "there is nothing to consent to: the Draft has no planned tasks",
            code="NO_OVERLOAD_GAP",
            details={"planned_hours": gate.planned_hours, "capacity_hours": gate.capacity_hours},
        )
    capacity_hours = float(gate.capacity_hours or 0)
    planned_hours = float(gate.planned_hours or 0)
    if capacity_hours <= 0 and planned_hours > 0:
        raise plan_engine.PlanError(
            "zero capacity with planned tasks cannot be consented into review",
            code="REVIEW_BLOCKED",
            details={
                "reasons": gate.reasons,
                "planned_hours": gate.planned_hours,
                "capacity_hours": gate.capacity_hours,
            },
        )
    gap = round(planned_hours - capacity_hours, 6)
    if gap <= 0:
        raise plan_engine.PlanError(
            "overload consent needs a real gap; the planned hours fit within capacity",
            code="NO_OVERLOAD_GAP",
            details={
                "planned_hours": gate.planned_hours,
                "capacity_hours": gate.capacity_hours,
                "gap_hours": 0,
            },
        )
    return {
        "consented": True,
        "consented_by": actor,
        "consented_at": model.now_iso(),
        "gap_hours": gate.gap_hours,
        "plan_version": gate.plan_version,
        "note": (note or "").strip() or None,
    }


def overload(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    actor: str | None = None,
    note: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = capacity_commands._normalise_actor(actor, developer_name)
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_ref = capacity_commands._resolve_sprint(vault, sprint)
    path = draft_commands.draft_path(vault, str(sprint_ref["name"]), developer_name)
    warnings = list(state.warnings)

    def apply(metadata: dict[str, Any], role: str) -> dict[str, Any]:
        record = _consent_record(metadata, actor=actor_name, note=note)
        metadata["overload_consent"] = record
        capacity_commands._audit(
            metadata,
            actor=actor_name,
            role=role,
            action="capacity.overload_consented",
            detail=(
                f"overload consent {record['gap_hours']}h over capacity; "
                f"plan {record['plan_version']}"
                + (f": {record['note']}" if record["note"] else "")
            ),
        )
        capacity_commands._finish(metadata, actor=actor_name)
        return record

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        planned = model.jsonable(metadata)
        record = apply(planned, identity.actor_role)
        capacity_commands._validate(planned, path)
        return envelope.ok(
            f"اجرای آزمایشی: تأیید اضافه‌بار برای {developer_name} · "
            f"{sprint_ref['name']} ({record['gap_hours']}h فاصله) ثبت می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "write_overload_consent",
                        "path": str(path),
                        "consent": record,
                        "plan_version": record["plan_version"],
                        "next_revision": planned.get("revision"),
                    }
                ]
            },
            data=plan_commands.plan_data(path, planned),
            warnings=warnings,
        )

    with locking.lock_for(path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, _body = draft_commands.load_draft(path)
        current = metadata.get("revision")
        if base_revision is not None and base_revision != current:
            raise TaskError(
                "پیش نویس پس از خواندن شما تغییر کرده است؛ آن را دوباره بخوانید و تکرار کنید",
                code="STALE_REVISION",
                details={
                    "path": str(path),
                    "base_revision": base_revision,
                    "current_revision": current,
                },
            )
        record = apply(metadata, identity.actor_role)
        capacity_commands._validate(metadata, path)
        draft_commands.save_draft(path, metadata)

    # The overload gate on a mid-sprint proposal opens here, not by hand: the
    # consent is bound to the current plan version, so the batch becomes
    # decidable and the admins get the "ready to decide" notice.
    opened = review_commands.open_consented(
        vault,
        sprint=str(sprint_ref["name"]),
        developer=developer_name,
        now_value=record.get("consented_at"),
        config_path=None,
        env=env,
    )
    warnings.extend(opened.warnings)
    data = plan_commands.plan_data(path, metadata)
    data["review"] = opened.data

    diagnostics.log(
        "capacity.overload_consented",
        path=str(path),
        sprint=str(sprint_ref["name"]),
        developer=developer_name,
        gap=record["gap_hours"],
        plan_version=record["plan_version"],
    )
    return envelope.ok(
        f"تأیید اضافه‌بار برای {developer_name} · {sprint_ref['name']} ثبت شد: "
        f"{record['gap_hours']}h بیش از ظرفیت برای {record['plan_version']}",
        data=data,
        warnings=warnings,
    )
