"""``tasks write`` and ``tasks show`` — the scheduler-owned Jira writer.

``write`` is the one command that turns approved Draft tasks into Jira issues.
It processes tasks in numeric id order across every Draft in the sprint, keeps
one task's refusal from blocking the rest, and holds each Draft's record lock
for its own read-modify-write.

The command owns the feature switch, registry lookup, Draft/review file I/O,
persistence, and the envelope. Every D13 rule (consent, dedup, marker search,
attach, read-back, overview) lives in :mod:`tasklib.writer`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .. import envelope, feature, intake, locking, rbac
from .. import plan as plan_engine
from .. import writer
from ..errors import TaskError, UsageError
from . import capture
from . import draft as draft_commands
from . import review as review_commands

SKILL = "task-scheduler"
SPRINT_ROOT = "01_Sprints"
DRAFTS_FOLDER = "drafts"


def _draft_files(vault: Path, sprint_name: str) -> list[Path]:
    folder = Path(vault) / SPRINT_ROOT / sprint_name / DRAFTS_FOLDER
    if not folder.is_dir():
        return []
    return sorted(
        path
        for path in folder.glob("*.md")
        if path.is_file() and not path.name.startswith(".")
    )


def _record(vault: Path, sprint_name: str) -> dict[str, Any] | None:
    return review_commands.load_review(review_commands.review_path(vault, sprint_name))


def _eligible(task: Mapping[str, Any]) -> bool:
    """Approved (not already written), a queued post-approval action, or stale writing."""
    state = task.get("state")
    jira = task.get("jira") if isinstance(task.get("jira"), Mapping) else {}
    pending_action = jira.get("pending_action")
    if pending_action == "cancel":
        return jira.get("write_status") != "cancelled"
    if pending_action == "update":
        return True
    if state == "writing":
        return writer.writing_stale(task) and jira.get("write_status") in (
            "writing",
            "partial",
            None,
        )
    if state != "approved":
        return False
    if jira.get("write_status") == "written" and pending_action is None:
        return False
    return True


def _ordered_tasks(tasks: Any, *, task_id: str | None = None) -> list[dict[str, Any]]:
    selected = [
        task
        for task in tasks or []
        if isinstance(task, dict)
    ]
    selected.sort(key=plan_engine._suffix)
    if task_id is not None:
        selected = [task for task in selected if str(task.get("id")) == str(task_id)]
    return selected


def _counts(results: list[writer.TaskResult]) -> dict[str, int]:
    counts = {
        "written": 0,
        "partial": 0,
        "gated": 0,
        "blocked": 0,
        "failed": 0,
        "cancelled": 0,
        "skipped": 0,
    }
    for result in results:
        key = result.status if result.status in counts else "skipped"
        counts[key] += 1
    return counts


def write(
    vault: Path,
    *,
    sprint: str,
    task_id: str | None = None,
    late: bool = False,
    retries: int = 1,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
    checkpoint_commit: bool = True,
) -> envelope.Envelope:
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = writer.sprint_context(vault, sprint)
    guard = feature.guard(vault, context.name)
    if not guard["new_flow_owns"]:
        reason = (
            "below_cutover"
            if guard.get("mode") == "live"
            else "legacy_sprint_kickoff"
        )
        return envelope.ok(
            f"{context.name} is owned by the legacy sprint-kickoff path; "
            "the task writer skipped it",
            data={
                "sprint": context.name,
                "sprint_number": context.number,
                "late": late,
                "retries": retries,
                "results": [],
                "counts": _counts([]),
                "notifications": [],
                "stopped": None,
                "skipped": {
                    "reason": reason,
                    "owner": guard["owner"],
                    "cutover_sprint_number": guard.get("cutover_sprint_number"),
                    "mode": guard.get("mode"),
                },
            },
        )
    config = writer.load_config(vault, config_path)
    transport = writer.transport_for(env)
    record = _record(vault, context.name)

    files = _draft_files(vault, context.name)
    planned: list[tuple[Path, list[dict[str, Any]]]] = []
    for path in files:
        metadata, _body = draft_commands.load_draft(path)
        selected = _ordered_tasks(metadata.get("tasks"), task_id=task_id)
        if selected:
            planned.append((path, selected))

    if task_id is not None and not planned:
        raise TaskError(
            f"task {task_id!r} is not in any {context.name} Draft",
            code="TASK_NOT_FOUND",
            details={"sprint": context.name, "task_id": task_id},
        )

    results: list[writer.TaskResult] = []
    warnings: list[str] = []
    stopped: dict[str, Any] | None = None
    for path, _preview in planned:
        with locking.lock_for(path):
            metadata, _body = draft_commands.load_draft(path)
            tasks = _ordered_tasks(metadata.get("tasks"), task_id=task_id)
            if not tasks:
                continue

            def persist() -> None:
                capture.finish(metadata, actor=writer.ACTOR, material_change=False)
                draft_commands.save_draft(path, metadata)

            if late and not effective_dry_run:
                review = metadata.get("review")
                if not isinstance(review, dict):
                    review = {}
                    metadata["review"] = review
                review["late_consent"] = True

            for task in tasks:
                if not _eligible(task):
                    results.append(
                        writer.TaskResult(
                            task_id=str(task.get("id")),
                            developer=str(metadata.get("developer") or ""),
                            action=None,
                            status="skipped",
                            write_status=(task.get("jira") or {}).get("write_status"),
                            jira_key=(task.get("jira") or {}).get("key"),
                        )
                    )
                    continue
                try:
                    result = writer.write_task(
                        vault=vault,
                        sprint=context,
                        config=config,
                        metadata=metadata,
                        task=task,
                        record=record,
                        transport=transport,
                        dry_run=effective_dry_run,
                        late=late,
                        retries=retries,
                        persist=None if effective_dry_run else persist,
                        checkpoint_commit=checkpoint_commit,
                    )
                except Exception as exc:  # one task must never block the rest
                    result = writer.TaskResult(
                        task_id=str(task.get("id")),
                        developer=str(metadata.get("developer") or ""),
                        action=None,
                        status="failed",
                        write_status="failed",
                        warnings=[f"unexpected writer failure: {type(exc).__name__}"],
                    )
                results.append(result)
                if not effective_dry_run and late:
                    persist()
                if not effective_dry_run and result.error_class == writer.PERMISSION:
                    # A permission denial stops the endpoint for this run; the
                    # next tick probes it once and resumes without new consent.
                    stopped = {
                        "gate_reason": "permission",
                        "task_id": result.task_id,
                        "stopped": True,
                    }
                    break
            if stopped is not None:
                break

    notifications = [
        notification
        for result in results
        for notification in (result.notifications or [])
    ]
    if effective_dry_run:
        calls = [
            call
            for result in results
            for call in (result.planned_calls or [])
        ]
        return envelope.ok(
            f"dry run: would write {len(results)} task(s) to Jira · {context.name}",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": calls},
            data={
                "sprint": context.name,
                "sprint_number": context.number,
                "late": late,
                "retries": retries,
                "results": [result.to_data() for result in results],
                "counts": _counts(results),
                "notifications": notifications,
                "stopped": stopped,
            },
        )

    counts = _counts(results)
    for result in results:
        warnings.extend(result.warnings)
        if result.status in ("gated", "blocked", "failed", "partial"):
            warnings.append(
                f"{result.task_id}: {result.status}"
                + (f" ({result.gate_reason})" if result.gate_reason else "")
            )
    if stopped is not None:
        warnings.append(
            "a permission failure stopped the write run; the next run probes the endpoint"
        )
    return envelope.ok(
        f"Jira write for {context.name}: {counts['written']} written, "
        f"{counts['partial']} partial, {counts['gated']} gated, "
        f"{counts['blocked']} blocked, {counts['failed']} failed, "
        f"{counts['cancelled']} cancelled",
        data={
            "sprint": context.name,
            "sprint_number": context.number,
            "late": late,
            "retries": retries,
            "results": [result.to_data() for result in results],
            "counts": counts,
            "notifications": notifications,
            "stopped": stopped,
        },
        warnings=warnings,
    )


def _registered_sprints(vault: Path) -> list[str]:
    """Sprints the writer can act on: active and Scrum.

    A planned, completed, or Kanban sprint is not a preflight failure; the
    writer simply owns none of it (Kanban keeps the legacy path). The smoke
    reports what it could write, not a hard failure for every other sprint.
    """
    import yaml

    path = Path(vault) / SPRINT_ROOT / "sprint-registry.yaml"
    if not path.is_file():
        return []
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    names: list[str] = []
    for entry in raw.get("sprints") or []:
        if not isinstance(entry, Mapping) or not str(entry.get("name") or "").strip():
            continue
        if str(entry.get("status") or "").lower() != "active":
            continue
        if str(entry.get("method") or "scrum").lower() != "scrum":
            continue
        names.append(str(entry["name"]))
    return names


def write_all(
    vault: Path,
    *,
    dry_run: bool = True,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """One read-only pass over every registered sprint: the smoke in verify.sh.

    A write smoke must never write, so ``--all`` without ``--dry-run`` is a
    usage error. An empty registry is a clean no-op: the gate runs on the
    committed vault, which has no sprints.
    """
    if not dry_run:
        raise UsageError("--all is a dry-run smoke; add --dry-run")
    _state, _effective = feature.gate(vault, True)
    runs: list[dict[str, Any]] = []
    totals = {"written": 0, "partial": 0, "gated": 0, "blocked": 0, "failed": 0,
              "cancelled": 0, "skipped": 0}
    errors: list[dict[str, Any]] = []
    for name in _registered_sprints(vault):
        try:
            result = write(
                vault,
                sprint=name,
                dry_run=True,
                config_path=config_path,
                env=env,
                checkpoint_commit=False,
            )
        except TaskError as exc:
            errors.append({"sprint": name, "code": exc.code, "message": exc.message})
            runs.append({"sprint": name, "errors": [exc.code]})
            continue
        data = result.data or {}
        counts = data.get("counts") or {}
        for key in totals:
            totals[key] += int(counts.get(key) or 0)
        runs.append({"sprint": name, "counts": counts,
                     "results": data.get("results") or []})
    message = (
        f"dry run: {len(runs)} registered sprint(s), "
        f"{totals['gated']} gated, {totals['blocked']} blocked, "
        f"{totals['failed']} failed; nothing was written"
    )
    return envelope.ok(
        message,
        code="DRY_RUN",
        dry_run=True,
        details={"sprints": [run.get("sprint") for run in runs]},
        data={"sprints": runs, "counts": totals, "errors": errors},
        warnings=[f"{item['sprint']}: {item['code']}" for item in errors],
    )


def show(
    vault: Path,
    *,
    sprint: str,
    actor: str | None = None,
) -> envelope.Envelope:
    context = writer.sprint_context(vault, sprint)
    record = _record(vault, context.name)
    developers: list[dict[str, Any]] = []
    for path in _draft_files(vault, context.name):
        metadata, _body = draft_commands.load_draft(path)
        tasks = _ordered_tasks(metadata.get("tasks"))
        developers.append(
            {
                "developer": metadata.get("developer"),
                "state": metadata.get("state"),
                "tasks": [
                    {
                        "id": task.get("id"),
                        "state": task.get("state"),
                        "title": task.get("title"),
                        "assignee": task.get("assignee"),
                        "hours_needed": task.get("hours_needed"),
                        "dedup_status": task.get("dedup_status"),
                        "dedup_resolution": task.get("dedup_resolution"),
                        "manager_consent": task.get("manager_consent"),
                        "jira": dict(task.get("jira") or {}),
                    }
                    for task in tasks
                ],
            }
        )
    batches = [
        {
            "review_id": batch.get("review_id"),
            "developer": batch.get("developer"),
            "decision": batch.get("decision"),
            "plan_version": batch.get("plan_version"),
        }
        for batch in (record or {}).get("batches") or []
        if isinstance(batch, Mapping)
    ]
    return envelope.ok(
        f"Jira write state for {context.name}",
        data={
            "sprint": context.name,
            "sprint_number": context.number,
            "jira_sprint_id": context.jira_sprint_id,
            "status": context.status,
            "developers": developers,
            "batches": batches,
            "actor": actor,
        },
    )


# ── Post-approval edit and cancel (admin only, same writer) ──────────────────

POST_APPROVAL_FIELDS = (
    "title",
    "cause",
    "proposed_solution",
    "acceptance_criteria",
    "hours_needed",
)


def _find_task_draft(vault: Path, sprint_name: str, task_id: str):
    for path in _draft_files(vault, sprint_name):
        metadata, _body = draft_commands.load_draft(path)
        task = intake.find_task(metadata, task_id)
        if task is not None:
            return path, metadata, task
    return None, None, None


def _post_value(field: str, value: str, *, task_id: str):
    try:
        return intake.parse_field(field, value)
    except intake.FieldValueError as error:
        raise TaskError(
            intake.failure_message(error, task_id=task_id),
            code=error.code,
            details={
                "task_id": task_id,
                "field": field,
                "accepted": error.accepted,
                "value": error.value,
            },
        ) from error


def post_approve(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    task_id: str,
    field: str,
    value: str,
    base_revision: int | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """Admin-only post-approval edit: summary and managed block only."""
    admin_name = rbac.require_admin(admin, env)
    if field not in POST_APPROVAL_FIELDS:
        raise TaskError(
            f"{field!r} is not a post-approval editable field; only the summary and the "
            "managed description block can change",
            code="FIELD_NOT_EDITABLE",
            details={"field": field, "accepted": list(POST_APPROVAL_FIELDS)},
        )
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = writer.sprint_context(vault, sprint)
    guard = feature.guard(vault, context.name)
    if not guard["new_flow_owns"]:
        return envelope.ok(
            f"{context.name} is owned by the legacy sprint-kickoff path; "
            f"the post-approval edit of {task_id} was skipped",
            data={
                "sprint": context.name,
                "task_id": task_id,
                "skipped": {
                    "reason": "below_cutover"
                    if guard.get("mode") == "live"
                    else "legacy_sprint_kickoff",
                    "owner": guard["owner"],
                    "cutover_sprint_number": guard.get("cutover_sprint_number"),
                },
            },
        )
    config = writer.load_config(vault, config_path)
    transport = writer.transport_for(env)
    record = _record(vault, context.name)
    path, _metadata, _task = _find_task_draft(vault, context.name, task_id)
    if path is None:
        raise TaskError(
            f"task {task_id!r} is not in any {context.name} Draft",
            code="TASK_NOT_FOUND",
            details={"sprint": context.name, "task_id": task_id},
        )

    with locking.lock_for(path):
        metadata, _body = draft_commands.load_draft(path)
        task = intake.find_task(metadata, task_id)
        capture.check_base_revision(metadata, path, base_revision)
        jira = task.get("jira") if isinstance(task.get("jira"), dict) else {}
        if task.get("state") != "written" and not jira.get("written_at"):
            raise TaskError(
                f"task {task_id} has not been written yet; use review edit before approval",
                code="TASK_NOT_EDITABLE",
                details={"task_id": task_id, "state": task.get("state")},
            )
        previous = task.get(field)
        parsed = _post_value(field, value, task_id=task_id)
        task[field] = parsed
        if task.get("consent_source") in ("self_consent", "peer_override", "previous_sprint"):
            # A non-review consent is bound to the material content; the admin
            # edit re-issues that consent for the new content.
            task["consent_hash"] = plan_engine.task_hash(task)
        jira["pending_action"] = "update"
        jira["gate_reason"] = None
        capture.audit(
            metadata,
            actor=admin_name,
            role="manager",
            action="task.post_approval_edit",
            task_id=task_id,
            detail=f"field={field}",
        )
        capture.finish(metadata, actor=admin_name, material_change=False)

        def persist() -> None:
            capture.finish(metadata, actor=writer.ACTOR, material_change=False)
            draft_commands.save_draft(path, metadata)

        if effective_dry_run:
            return envelope.ok(
                f"dry run: would update the Jira summary and managed block for {task_id}",
                code="DRY_RUN",
                dry_run=True,
                details={
                    "planned": [
                        {
                            "action": "post_approval_update",
                            "path": str(path),
                            "task_id": task_id,
                            "field": field,
                            "jira_key": jira.get("key"),
                        }
                    ]
                },
                data={
                    "task_id": task_id,
                    "field": field,
                    "previous": previous,
                    "value": parsed,
                    "revision": metadata.get("revision"),
                },
            )

        draft_commands.save_draft(path, metadata)
        result = writer.write_task(
            vault=vault,
            sprint=context,
            config=config,
            metadata=metadata,
            task=task,
            record=record,
            transport=transport,
            dry_run=False,
            retries=1,
            persist=persist,
        )

    return envelope.ok(
        f"{task_id}: post-approval {field} update was "
        + ("written" if result.status == "written" else result.status),
        data={
            "task_id": task_id,
            "field": field,
            "previous": previous,
            "value": parsed,
            "revision": metadata.get("revision"),
            "result": result.to_data(),
            "notifications": result.notifications,
        },
        warnings=result.warnings,
    )


def cancel(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    task_id: str,
    reason: str,
    base_revision: int | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """Admin-only post-approval cancellation: transition or one marked comment."""
    admin_name = rbac.require_admin(admin, env)
    text = str(reason or "").strip()
    if not text:
        raise UsageError("--reason is required to cancel a task")
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = writer.sprint_context(vault, sprint)
    config = writer.load_config(vault, config_path)
    transport = writer.transport_for(env)
    record = _record(vault, context.name)
    path, _metadata, _task = _find_task_draft(vault, context.name, task_id)
    if path is None:
        raise TaskError(
            f"task {task_id!r} is not in any {context.name} Draft",
            code="TASK_NOT_FOUND",
            details={"sprint": context.name, "task_id": task_id},
        )

    with locking.lock_for(path):
        metadata, _body = draft_commands.load_draft(path)
        task = intake.find_task(metadata, task_id)
        capture.check_base_revision(metadata, path, base_revision)
        jira = task.get("jira") if isinstance(task.get("jira"), dict) else {}
        if task.get("state") == "cancelled" and jira.get("write_status") == "cancelled":
            return envelope.ok(
                f"{task_id} is already cancelled; nothing changed",
                data={
                    "task_id": task_id,
                    "status": "cancelled",
                    "already": True,
                    "revision": metadata.get("revision"),
                },
            )
        if task.get("state") not in ("approved", "written"):
            raise TaskError(
                f"task {task_id} is {task.get('state')}; post-approval cancel applies to "
                "an approved or written task",
                code="TASK_NOT_EDITABLE",
                details={"task_id": task_id, "state": task.get("state")},
            )
        jira["pending_action"] = "cancel"
        jira["cancel_reason"] = text
        task["state"] = "cancelled"
        capture.audit(
            metadata,
            actor=admin_name,
            role="manager",
            action="task.post_approval_cancel",
            task_id=task_id,
            detail="reason_recorded",
        )
        capture.finish(metadata, actor=admin_name, material_change=True)

        def persist() -> None:
            capture.finish(metadata, actor=writer.ACTOR, material_change=False)
            draft_commands.save_draft(path, metadata)

        if effective_dry_run:
            return envelope.ok(
                f"dry run: would cancel {task_id}",
                code="DRY_RUN",
                dry_run=True,
                details={
                    "planned": [
                        {
                            "action": "post_approval_cancel",
                            "path": str(path),
                            "task_id": task_id,
                            "jira_key": jira.get("key"),
                            "mode": "transition_or_comment" if jira.get("key") else "vault_only",
                        }
                    ]
                },
                data={"task_id": task_id, "revision": metadata.get("revision")},
            )

        draft_commands.save_draft(path, metadata)
        result = writer.write_task(
            vault=vault,
            sprint=context,
            config=config,
            metadata=metadata,
            task=task,
            record=record,
            transport=transport,
            dry_run=False,
            retries=1,
            persist=persist,
        )

    return envelope.ok(
        f"{task_id}: cancellation {result.status}",
        data={
            "task_id": task_id,
            "status": result.status,
            "jira_key": result.jira_key,
            "result": result.to_data(),
            "notifications": result.notifications,
            "revision": metadata.get("revision"),
        },
        warnings=result.warnings,
    )


__all__ = ("cancel", "post_approve", "show", "write")
