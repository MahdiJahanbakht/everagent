"""``submit``: the developer's readiness signal.

It validates the whole Draft, clears the pending question, records
``intake.submitted`` in the audit, and reports readiness plus the outstanding
issues. It never opens a review batch, sends a report, or writes to Jira; those
belong to the review flow (#26).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .. import checkpoint, dedup, envelope, feature, intake, locking, model, plan as plan_engine, rbac
from ..errors import TaskError
from . import capture
from . import draft as draft_commands

_GATE_HUMAN = {
    plan_engine.GATE_CAPACITY_PENDING: "capacity is not computed yet; run `capacity compute`",
    plan_engine.GATE_CAPACITY_UNCOMPUTED: "capacity is not computed yet; run `capacity compute`",
    plan_engine.GATE_CAPACITY_STALE: "capacity is stale; run `capacity compute` again",
    plan_engine.GATE_OVERLOAD_UNCONSENTED: (
        "the plan is over capacity; cut work or consent to the gap with `consent overload`"
    ),
    plan_engine.GATE_CONSENT_STALE: "the overload consent is stale; consent again",
    plan_engine.GATE_NO_TASKS: "there are no tasks to submit",
    plan_engine.GATE_ZERO_CAPACITY: "the sprint has zero capacity left and the plan has tasks",
}


def _outstanding(metadata: Mapping[str, Any]) -> list[dict[str, Any]]:
    developer = str(metadata.get("developer") or "")
    issues: list[dict[str, Any]] = []
    tasks = [
        task
        for task in metadata.get("tasks") or []
        if isinstance(task, Mapping) and task.get("state") != "cancelled"
    ]
    for task in tasks:
        task_id = str(task.get("id"))
        missing = intake.missing_fields(task, developer)
        blocking = dedup.blocking_reasons(task)
        for reason in blocking:
            issues.append(
                {
                    "code": reason,
                    "task_id": task_id,
                    "state": task.get("state"),
                    "reasons": blocking,
                    "message": (
                        f"{task_id} cannot reach ready until dedup is settled "
                        f"({reason})"
                    ),
                }
            )
        if missing or task.get("state") == "drafting":
            issues.append(
                {
                    "code": "task_incomplete",
                    "task_id": task_id,
                    "state": task.get("state"),
                    "missing_fields": missing,
                    "message": f"{task_id} still needs {', '.join(missing) or 'a final check'}",
                }
            )
    gate = plan_engine.review_gate(metadata)
    for reason in gate.reasons:
        if reason == plan_engine.GATE_NO_TASKS and tasks:
            continue
        issues.append({"code": reason, "message": _GATE_HUMAN.get(reason, reason)})
    if not metadata.get("sprint_registered"):
        issues.append(
            {
                "code": "sprint_not_registered",
                "message": "the sprint is provisional; register it before a manager review",
            }
        )
    return issues


def submit(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    actor: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    warnings = list(state.warnings)

    def apply(metadata: dict[str, Any], role: str) -> tuple[list[dict[str, Any]], Any]:
        report = model.validate_draft(metadata)
        if not report.valid:
            first = report.errors[0]
            raise TaskError(
                f"the Draft is not valid, so it cannot be submitted: {first.message}",
                code="DRAFT_INVALID",
                details={"path": str(path), **report.to_data()},
            )
        gate = plan_engine.review_gate(metadata)
        if plan_engine.GATE_ZERO_CAPACITY in gate.reasons:
            raise TaskError(
                "the sprint has zero capacity left and the plan has tasks; no consent can "
                "fix that, so nothing was submitted",
                code="REVIEW_BLOCKED",
                details={
                    "path": str(path),
                    "reasons": gate.reasons,
                    "gate": gate.to_dict(),
                    "message": _GATE_HUMAN[plan_engine.GATE_ZERO_CAPACITY],
                },
            )
        issues = _outstanding(metadata)
        ready = not issues
        intake.clear_pending(metadata)
        capture.audit(
            metadata,
            actor=actor_name,
            role=role,
            action="intake.submitted",
            detail="ready" if ready else "submitted with outstanding issues",
        )
        capture.finish(metadata, actor=actor_name, material_change=False)
        return issues, gate

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        issues, gate = apply(metadata, identity.actor_role)
        return envelope.ok(
            "dry run: would submit"
            + ("" if not issues else f" with {len(issues)} outstanding issue(s)"),
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "submit",
                        "path": str(path),
                        "ready": not issues,
                        "outstanding": issues,
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data=capture.task_data(path, metadata, extra={"ready": not issues, "outstanding": issues}),
            warnings=warnings,
        )

    with locking.lock_for(path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, _body = draft_commands.load_draft(path)
        capture.check_base_revision(metadata, path, base_revision)
        issues, gate = apply(metadata, identity.actor_role)
        capture.validate_and_save(path, metadata)

    warnings.extend(
        checkpoint.checkpoint(
            vault, developer=developer_name, sprint=sprint_name, event="submitted"
        )
    )
    ready = not issues
    data = capture.task_data(
        path,
        metadata,
        extra={
            "ready": ready,
            "outstanding": issues,
            "gate": gate.to_dict(),
            "review_batch_open": False,
        },
    )
    if ready:
        message = (
            f"Submitted {developer_name} · {sprint_name}: the plan is ready for review"
        )
    else:
        message = (
            f"Submitted {developer_name} · {sprint_name} with {len(issues)} outstanding "
            "issue(s); nothing was sent to a manager"
        )
    return envelope.ok(message, data=data, warnings=warnings)
