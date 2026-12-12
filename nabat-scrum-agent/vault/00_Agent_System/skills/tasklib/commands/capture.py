"""Shared plumbing for the intake commands.

Identity, the sprint target, the canonical task shape, audit entries, the
derived-state finish step, and the read-only summaries live here so ``task``,
``pending``, and ``submit`` stay thin and behave identically.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .. import capacity as capacity_engine
from .. import intake, model, plan as plan_engine, rbac
from ..errors import TaskError
from . import draft as draft_commands

SKILL = "task-intake"


# ── Sprint targeting ────────────────────────────────────────────────────────


def _sprint_method(vault: Path, name: str) -> str | None:
    for sprint in draft_commands._registry_sprints(vault) or []:
        if str(sprint.get("name") or "") == name:
            return str(sprint.get("method") or "scrum").strip().lower()
    return None


def sprint_status(vault: Path, name: str) -> str | None:
    """The registry status of one sprint, or ``None`` when it is not registered."""
    for sprint in draft_commands._registry_sprints(vault) or []:
        if str(sprint.get("name") or "") == name:
            status = str(sprint.get("status") or "").strip().lower()
            return status or None
    return None


def assert_scrum(vault: Path, name: str) -> None:
    """Refuse a span that the registry declares as Kanban."""
    method = _sprint_method(vault, name)
    if method is not None and method != "scrum":
        raise TaskError(
            f"اسپرینت `{name}` به روش `{method}` است؛ جریان تسک فقط اسپرینت Scrum را "
            "برنامه ریزی می کند",
            code="SPRINT_NOT_SCRUM",
            details={"sprint": name, "method": method},
        )


def sprint_for_capture(
    vault: Path, name: str, *, provisional: bool = False
) -> tuple[draft_commands.SprintRef, list[str]]:
    """Resolve the sprint for a new task, allowing a provisional Draft."""
    value = draft_commands._safe_sprint_name(name)
    sprints = draft_commands._registry_sprints(vault)
    if sprints:
        for sprint in sprints:
            if str(sprint.get("name") or "") == value:
                method = str(sprint.get("method") or "scrum").strip().lower()
                number = sprint.get("number")
                if method != "scrum":
                    raise TaskError(
                        f"اسپرینت `{value}` به روش `{method}` است؛ جریان تسک فقط "
                        "اسپرینت Scrum را برنامه ریزی می کند",
                        code="SPRINT_NOT_SCRUM",
                        details={"sprint": value, "method": method},
                    )
                return (
                    draft_commands.SprintRef(
                        name=value,
                        number=number
                        if isinstance(number, int) and not isinstance(number, bool)
                        else None,
                        registered=True,
                    ),
                    [],
                )
        if not provisional:
            candidates = [str(sprint.get("name")) for sprint in sprints if sprint.get("name")]
            raise TaskError(
                f"اسپرینت `{value}` در رجیستری نیست؛ یکی از گزینه ها را بفرستید یا "
                "`--provisional` را اضافه کنید",
                code="UNKNOWN_SPRINT",
                details={"sprint": value, "candidates": candidates},
            )
    return draft_commands.SprintRef(name=value, number=None, registered=False), [
        f"sprint {value!r} is not registered; the Draft is provisional until a sprint is registered"
    ]


# ── Assignee ────────────────────────────────────────────────────────────────


def resolve_assignee(
    vault: Path, raw: str | None, *, developer: str
) -> str:
    """Map the owner. Self intake sends no assignee at all; a name must map."""
    if raw is None or not str(raw).strip() or rbac.normalize(raw) in ("me", "self"):
        return developer
    mapping = draft_commands.load_team_mapping(vault)
    needle = rbac.normalize(raw)
    if needle in mapping:
        name = needle
    else:
        name = ""
        lowered = str(raw).strip().lower()
        for username, entry in mapping.items():
            if str(entry.get("display_name") or "").strip().lower() == lowered:
                name = username
                break
        if not name:
            candidates = draft_commands._candidate_names(mapping, str(raw))
            raise TaskError(
                f"`{raw}` در `team-mapping.yaml` نیست"
                + (f"؛ منظورتان {', '.join(candidates)} بود؟" if candidates else "؛ نام کاربری را بررسی کنید"),
                code="UNKNOWN_ASSIGNEE",
                details={
                    "assignee": str(raw),
                    "candidates": candidates,
                    "authority": "team-mapping.yaml",
                },
            )
    if name != developer:
        raise TaskError(
            f"`{name}` توسعه دهنده دیگری است؛ این پیش نویس فقط تسک های سپرده شده به "
            f"`{developer}` را نگه می دارد. کار بین توسعه دهندگان با درخواست همتا می آید.",
            code="INVALID_VALUE",
            details={
                "field": "assignee",
                "reason": "not_self",
                "assignee": name,
                "developer": developer,
                "extension": "peer requests (#31)",
            },
        )
    return name


# ── Canonical task shape ────────────────────────────────────────────────────


def new_task(
    *,
    task_id: str,
    creator: str,
    assignee: str,
    developer: str,
    at: str,
    title: str | None = None,
    cause: str | None = None,
    proposed_solution: str | None = None,
    acceptance_criteria: list[str] | None = None,
    hours_needed: int | float | None = None,
    origin: str | None = None,
    phase: str | None = None,
) -> dict[str, Any]:
    """A full task mapping: every schema key, drafting, dedup left for #25."""
    return {
        "id": task_id,
        "title": title,
        "creator": creator,
        "assignee": assignee,
        "cause": cause,
        "proposed_solution": proposed_solution,
        "acceptance_criteria": list(acceptance_criteria or []),
        "hours_needed": hours_needed,
        "origin": origin or ("sprint-plan" if creator == developer else "manager-assigned"),
        "phase": phase or "sprint-start",
        "state": "drafting",
        "dedup_status": "clear",
        "dedup_reason": None,
        "dedup_candidates": [],
        "dedup_resolution": None,
        "dedup_resolution_key": None,
        "dedup_override": False,
        "dedup_resolved_by": None,
        "dedup_resolved_at": None,
        "dedup_log_ref": None,
        "manager_consent": "not_requested",
        "manager_consent_by": None,
        "manager_consent_at": None,
        "manager_consent_round": 1,
        "consent_source": "review",
        "consent_hash": None,
        "self_consented": False,
        "assignee_confirmation": {
            "state": "not_required" if assignee == developer else "pending",
            "at": None,
            "note": None,
        },
        "peer_request_id": None,
        "peer_accepted_by": None,
        "peer_accepted_at": None,
        "peer_override": False,
        "override_by": None,
        "override_at": None,
        "override_reason": None,
        "jira": {
            "key": None,
            "sprint_id": None,
            "issue_type": "Task",
            "reporter": None,
            "reporter_source": None,
            "write_status": "pending",
            "pending_action": None,
            "gate_reason": None,
            "cancel_mode": None,
            "written_at": None,
            "last_error": None,
            "attempts": 0,
            "overview_sync": None,
            "vault_sync": None,
        },
        "carry": {
            "from_sprint": None,
            "original_hours": None,
            "last_known_remaining": None,
            "proposed_remaining": None,
            "kind": None,
            "progress_note": None,
            "blocked_reason": None,
            "scope_note": None,
            "source": None,
            "supplied_by": None,
            "proposal_id": None,
            "proposal_version": None,
            "replied_at": None,
            "status": None,
            "reviewed_by": None,
            "reviewed_at": None,
            "apply_status": "none",
            "applied_at": None,
            "last_error": None,
        },
        "created_at": at,
        "updated_at": at,
        "updated_by": creator,
    }


# ── Draft loading, audit, and finish ────────────────────────────────────────


def load_or_build(
    vault: Path,
    identity: draft_commands.Identity,
    sprint: draft_commands.SprintRef,
    *,
    at: str,
) -> tuple[dict[str, Any], bool, list[str]]:
    """Load the Draft, or build the canonical one when capture starts first."""
    path = draft_commands.draft_path(vault, sprint.name, identity.developer.username)
    warnings: list[str] = []
    if path.is_file():
        metadata, _body = draft_commands.load_draft(path)
        return metadata, False, warnings
    template = draft_commands.read_template(vault)
    if not template.found:
        warnings.append(
            f"the Draft template contract is missing at {model.TEMPLATE_RELATIVE}; "
            f"using the installed version {model.TEMPLATE_VERSION}"
        )
    elif template.warning:
        warnings.append(template.warning)
    return draft_commands.build_draft(identity, sprint, template, at=at), True, warnings


def audit(
    metadata: dict[str, Any],
    *,
    actor: str,
    role: str,
    action: str,
    task_id: str | None = None,
    detail: str | None = None,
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


def planned_hours(metadata: Mapping[str, Any]) -> int | float:
    total = 0.0
    for task in metadata.get("tasks") or []:
        if not isinstance(task, Mapping) or task.get("state") == "cancelled":
            continue
        value = task.get("hours_needed")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        total += float(value)
    total = round(total, 6)
    return int(total) if total.is_integer() else total


def utilization(metadata: Mapping[str, Any], planned: int | float) -> float | None:
    capacity = metadata.get("capacity_hours")
    if isinstance(capacity, bool) or not isinstance(capacity, (int, float)) or capacity <= 0:
        return None
    return round(float(planned) / float(capacity) * 100, 1)


def finish(metadata: dict[str, Any], *, actor: str, material_change: bool = True) -> None:
    """Recompute the derived facts and bump the revision.

    Every mutation goes through this one function: planned hours, utilization,
    the stale-capacity signal after a material change, the derived state, the
    timestamps, and the revision.
    """
    planned = planned_hours(metadata)
    metadata["planned_hours"] = planned
    if material_change and metadata.get("capacity_status") == "computed":
        metadata["capacity_status"] = "stale"
    metadata["utilization_pct"] = utilization(metadata, planned)
    state, reason = model.derive_state(metadata.get("tasks") or [])
    metadata["state"] = state
    metadata["state_reason"] = reason
    metadata["updated_at"] = model.now_iso()
    metadata["updated_by"] = actor
    metadata["revision"] = int(metadata.get("revision") or 0) + 1


def validate_and_save(path: Path, metadata: dict[str, Any]) -> None:
    report = model.validate_draft(metadata)
    if not report.valid:
        first = report.errors[0]
        raise TaskError(
            f"این تغییر پیش نویس را نامعتبر می ساخت و چیزی نوشته نشد؛ {first.message}",
            code="DRAFT_INVALID",
            details={"path": str(path), **report.to_data()},
        )
    draft_commands.save_draft(path, metadata)


def check_base_revision(
    metadata: Mapping[str, Any], path: Path, base_revision: int | None
) -> None:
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


# ── Read-only summaries ─────────────────────────────────────────────────────


def capacity_summary(metadata: Mapping[str, Any]) -> dict[str, Any] | None:
    return capacity_engine.draft_view(metadata)


def plan_summary(metadata: Mapping[str, Any]) -> dict[str, Any]:
    gate = plan_engine.review_gate(metadata)
    return {
        "version": gate.plan_version,
        "task_count": gate.task_count,
        "overload_consent": plan_engine.consent_status(metadata),
        "gate": gate.to_dict(),
    }


def intake_summary(metadata: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "tasks": intake.task_summaries(metadata),
        "missing_fields": intake.draft_missing_fields(metadata),
        "pending": intake.pending_view(metadata),
        "intake_submitted": intake.last_submission(metadata),
        "parked_tasks": sorted(intake.parked_task_ids(metadata)),
    }


def task_data(
    path: Path,
    metadata: Mapping[str, Any],
    *,
    task_id: str | None = None,
    question: Mapping[str, Any] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "path": str(path),
        "sprint": metadata.get("sprint"),
        "sprint_number": metadata.get("sprint_number"),
        "sprint_registered": metadata.get("sprint_registered"),
        "developer": metadata.get("developer"),
        "revision": metadata.get("revision"),
        "state": metadata.get("state"),
        "state_reason": metadata.get("state_reason"),
        "derived_state": model.derive_state(metadata.get("tasks") or [])[0],
        "planned_hours": metadata.get("planned_hours"),
        "capacity_status": metadata.get("capacity_status"),
        "capacity": capacity_summary(metadata),
        "plan": plan_summary(metadata),
        "pending": intake.pending_view(metadata),
        "question": question,
        "tasks": intake.task_summaries(metadata),
        "missing_fields": intake.draft_missing_fields(metadata),
        "parked_tasks": sorted(intake.parked_task_ids(metadata)),
        "intake_submitted": intake.last_submission(metadata),
    }
    if task_id is not None:
        task = intake.find_task(metadata, task_id)
        data["task"] = (
            intake.task_summary(task, developer=str(metadata.get("developer") or ""))
            if task
            else None
        )
    if extra:
        data.update(dict(extra))
    return data


def question_for(
    metadata: Mapping[str, Any], task_id: str | None = None
) -> dict[str, Any] | None:
    """The one open question, or ``None``. ``data.question`` mirrors pending."""
    view = intake.pending_view(metadata)
    if not view or view.get("action") != "intake_question" or not view.get("question"):
        return None
    return {
        "task_id": view.get("task_id"),
        "field": view.get("field"),
        "question": view.get("question"),
    }
