"""``task add``, ``task list``, ``task edit``, and ``task cancel``.

One task at a time, one question at a time. The helper owns the id, the
canonical task shape, validation, the pending question, the derived state, the
audit entry, the revision, and the checkpoint. A validation error still keeps
every captured field: an invalid supplied value is asked again, never dropped.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from .. import (
    capacity as capacity_engine,
    checkpoint,
    configfile,
    dedup,
    envelope,
    feature,
    intake,
    language,
    locking,
    model,
    notify,
    peer as peer_engine,
    plan as plan_engine,
    rbac,
    refusals,
    writer,
)
from .. import adhoc as adhoc_engine
from ..errors import TaskError, Unauthorized, UsageError
from ..transports import mattermost
from . import capture
from . import capacity as capacity_commands
from . import draft as draft_commands


# ── shared helpers ──────────────────────────────────────────────────────────


def _parse_supplied(
    values: Mapping[str, Any],
    *,
    hours_per_day: float | None = None,
) -> tuple[dict[str, Any], dict[str, intake.FieldValueError]]:
    parsed: dict[str, Any] = {}
    invalid: dict[str, intake.FieldValueError] = {}
    for field, raw in values.items():
        if raw is None:
            continue
        if field == "acceptance_criteria" and isinstance(raw, (list, tuple)) and not raw:
            continue
        if field != "acceptance_criteria" and isinstance(raw, str) and not raw.strip():
            continue
        try:
            parsed[field] = intake.parse_field(field, raw, hours_per_day=hours_per_day)
        except intake.FieldValueError as exc:
            invalid[field] = exc
    return parsed, invalid


def _estimate_day(vault: Path, raw: Any, config_path: str | None = None) -> float | None:
    """Read the configured estimate day only when the phrase names a day unit."""
    if not intake.is_day_estimate(raw):
        return None
    return capacity_engine.estimate_hours_per_day(vault, config_path)


def _invalid_details(
    invalid: Mapping[str, intake.FieldValueError], task_id: str | None
) -> dict[str, Any]:
    if not invalid:
        return {"invalid_fields": [], "task_id": task_id}
    first = next(
        (field for field in intake.FIELD_ORDER if field in invalid),
        next(iter(invalid)),
    )
    error = invalid[first]
    return {
        "invalid_fields": [
            {
                "field": field,
                "code": invalid[field].code,
                "message": invalid[field].what_failed,
                "accepted": invalid[field].accepted,
                "value": invalid[field].value,
            }
            for field in intake.FIELD_ORDER
            if field in invalid
        ],
        "task_id": task_id,
        "field": first,
        "code": error.code,
        "accepted": error.accepted,
    }


def _add_question(metadata: dict[str, Any], task_id: str) -> dict[str, Any] | None:
    return capture.question_for(metadata, task_id)


# ── task add ────────────────────────────────────────────────────────────────


def add(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    actor: str | None = None,
    title: str | None = None,
    cause: str | None = None,
    proposed_solution: str | None = None,
    criteria: list[str] | None = None,
    hours: str | None = None,
    assignee: str | None = None,
    provisional: bool = False,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_ref, sprint_warnings = capture.sprint_for_capture(
        vault, sprint, provisional=provisional
    )
    assignee_name = capture.resolve_assignee(vault, assignee, developer=developer_name)
    warnings = list(state.warnings) + sprint_warnings

    sprint_status = capture.sprint_status(vault, sprint_ref.name)
    mid_sprint = sprint_status == "active"
    phase = adhoc_engine.MID_SPRINT if mid_sprint else adhoc_engine.SPRINT_START
    origin = (
        adhoc_engine.origin_for(creator=actor_name, developer=developer_name)
        if mid_sprint
        else None
    )
    if mid_sprint:
        warnings.append(
            language.failure(
                f"اسپرینت `{sprint_ref.name}` فعال است و این تسک کار میان‌اسپرینت است",
                "پیش از نوشتن، به بازبینی موردی مدیر نیاز دارد",
            )
        )

    values, invalid = _parse_supplied(
        {
            "title": title,
            "cause": cause,
            "proposed_solution": proposed_solution,
            "acceptance_criteria": criteria,
            "hours_needed": hours,
        },
        hours_per_day=_estimate_day(vault, hours),
    )
    path = draft_commands.draft_path(vault, sprint_ref.name, developer_name)
    at = model.now_iso()

    def apply(metadata: dict[str, Any]) -> str:
        tasks = metadata.get("tasks")
        if not isinstance(tasks, list):
            tasks = []
            metadata["tasks"] = tasks
        task_id = model.next_task_id(assignee_name, tasks)
        task = capture.new_task(
            task_id=task_id,
            creator=actor_name,
            assignee=assignee_name,
            developer=developer_name,
            at=at,
            title=values.get("title"),
            cause=values.get("cause"),
            proposed_solution=values.get("proposed_solution"),
            acceptance_criteria=values.get("acceptance_criteria"),
            hours_needed=values.get("hours_needed"),
            origin=origin,
            phase=phase,
        )
        tasks.append(task)
        capture.audit(
            metadata,
            actor=actor_name,
            role=identity.actor_role,
            action="task.added",
            task_id=task_id,
            detail=f"task added to {sprint_ref.name}",
        )
        intake.refresh_pending(metadata, at=at)
        if invalid:
            first = next(
                (field for field in intake.FIELD_ORDER if field in invalid),
                next(iter(invalid)),
            )
            current_pending = metadata.get("pending") or {}
            # A question already open for another task is preserved; the new
            # task's rejected value is reported but never replaces it.
            if current_pending.get("task_id") in (None, task_id):
                metadata["pending"] = intake.new_pending(task_id, first, at=at)
                for field, error in invalid.items():
                    metadata["pending"]["proposal"][field] = intake.proposal_value(
                        field, error.value
                    )
        elif not intake.missing_fields(task, developer_name) and dedup.settled(task):
            allowed, _why = model.transition_allowed("drafting", "ready", identity.actor_role)
            if allowed:
                task["state"] = "ready"
                task["updated_at"] = at
                task["updated_by"] = actor_name
                capture.audit(
                    metadata,
                    actor=actor_name,
                    role=identity.actor_role,
                    action="task.ready",
                    task_id=task_id,
                    detail="all required fields are present",
                )
                intake.refresh_pending(metadata, at=at)
        capture.finish(metadata, actor=actor_name, material_change=True)
        return task_id

    if effective_dry_run:
        metadata, _created, build_warnings = capture.load_or_build(
            vault, identity, sprint_ref, at=at
        )
        warnings.extend(build_warnings)
        task_id = apply(metadata)
        return envelope.ok(
            f"اجرای آزمایشی: {task_id} به {sprint_ref.name} اضافه می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "add_task",
                        "path": str(path),
                        "task_id": task_id,
                        "next_field": (metadata.get("pending") or {}).get("field"),
                        "next_revision": metadata.get("revision"),
                    }
                ],
                "invalid_fields": _invalid_details(invalid, task_id)["invalid_fields"]
                if invalid
                else [],
            },
            data=capture.task_data(
                path, metadata, task_id=task_id, question=_add_question(metadata, task_id)
            ),
            warnings=warnings,
        )

    with locking.lock_for(path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, created, build_warnings = capture.load_or_build(
            vault, identity, sprint_ref, at=at
        )
        warnings.extend(build_warnings)
        current = metadata.get("revision")
        expected = 0 if created else current
        if base_revision is not None and base_revision != expected:
            raise TaskError(
                language.failure(
                    "پیش‌نویس پس از مطالعه شما تغییر کرده است",
                    "آن را دوباره بخوانید و تکرار کنید",
                ),
                code="STALE_REVISION",
                details={
                    "path": str(path),
                    "base_revision": base_revision,
                    "current_revision": current,
                },
            )
        task_id = apply(metadata)
        capture.validate_and_save(path, metadata)

    stored_task = intake.find_task(metadata, task_id)
    if stored_task is not None and stored_task.get("state") == "ready":
        warnings.extend(
            checkpoint.checkpoint(
                vault, developer=developer_name, sprint=sprint_ref.name, event="task ready"
            )
        )

    question = _add_question(metadata, task_id)
    data = capture.task_data(path, metadata, task_id=task_id, question=question)
    if invalid:
        details = _invalid_details(invalid, task_id)
        first = details["field"]
        message = (
            f"تسک {task_id} ساخته شد، اما {intake.failure_message(invalid[first], task_id=task_id)}"
        )
        details.update(
            {
                "question": question,
                "pending": capture.intake_summary(metadata)["pending"],
                "revision": metadata.get("revision"),
            }
        )
        return envelope.failure(
            invalid[first].code, message, details=details, data=data, warnings=warnings
        )

    if question:
        next_line = (
            question["question"]
            if question["task_id"] == task_id
            else f"بعدی برای {question['task_id']}: {question['question']}"
        )
        message = f"{task_id} به {sprint_ref.name} اضافه شد؛ {next_line}"
    else:
        message = f"{task_id} به {sprint_ref.name} اضافه شد؛ تسک آماده است"
    echo = intake.estimate_confirmation(hours, values.get("hours_needed"))
    if echo:
        message = f"{echo}؛ {message}"
    return envelope.ok(message, data=data, warnings=warnings)


# ── task list ───────────────────────────────────────────────────────────────


def list_tasks(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    actor: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    metadata, _body = draft_commands.load_draft(path)
    data = capture.task_data(path, metadata)
    active = [task for task in data["tasks"] if task["state"] != "cancelled"]
    missing = data["missing_fields"]
    if not active:
        summary = "هنوز تسکی نیست"
    else:
        summary = (
            f"{len(active)} تسک: "
            + ", ".join(f"{task['id']} {task['state']}" for task in active)
        )
        if missing:
            summary += "؛ ناقص " + "; ".join(
                f"{task_id}: {', '.join(fields)}" for task_id, fields in missing.items()
            )
    return envelope.ok(
        f"{developer_name} · {sprint_name} در وضعیت {data['derived_state']} است — {summary}",
        data=data,
    )


# ── task edit ───────────────────────────────────────────────────────────────


_EDITABLE_STATES = ("drafting", "ready", "needs_refinement")


def _edit_value(
    vault: Path, field: str, raw: Any, *, developer: str, task_id: str
) -> Any:
    if field == "assignee":
        return capture.resolve_assignee(vault, raw, developer=developer)
    try:
        return intake.parse_field(
            field, raw, hours_per_day=_estimate_day(vault, raw)
        )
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


def _settle_state(
    metadata: dict[str, Any],
    task: dict[str, Any],
    *,
    actor: str,
    role: str,
) -> bool:
    """Move a task between drafting and ready after content changed."""
    developer = str(metadata.get("developer") or "")
    missing = intake.missing_fields(task, developer)
    became_ready = False
    if task["state"] in _EDITABLE_STATES:
        if missing:
            if task["state"] == "needs_refinement":
                if model.transition_allowed("needs_refinement", "drafting", role)[0]:
                    task["state"] = "drafting"
                    capture.audit(
                        metadata,
                        actor=actor,
                        role=role,
                        action="intake.resumed",
                        task_id=str(task["id"]),
                        detail="task reopened for drafting",
                    )
        elif (
            task["state"] == "drafting"
            and not intake.awaiting_assignee_confirmation(task)
            and dedup.settled(task)
        ):
            if model.transition_allowed("drafting", "ready", role)[0]:
                task["state"] = "ready"
                became_ready = True
                capture.audit(
                    metadata,
                    actor=actor,
                    role=role,
                    action="task.ready",
                    task_id=str(task["id"]),
                    detail="all required fields are present",
                )
        elif task["state"] == "needs_refinement":
            if not dedup.settled(task):
                return became_ready
            if model.transition_allowed("needs_refinement", "drafting", role)[0]:
                task["state"] = "drafting"
                if model.transition_allowed("drafting", "ready", role)[0]:
                    task["state"] = "ready"
                    became_ready = True
                    capture.audit(
                        metadata,
                        actor=actor,
                        role=role,
                        action="task.ready",
                        task_id=str(task["id"]),
                        detail="all required fields are present after refinement",
                    )
    task["updated_at"] = model.now_iso()
    task["updated_by"] = actor
    return became_ready


def _guard_editable(
    metadata: Mapping[str, Any],
    task: Mapping[str, Any],
    *,
    task_id: str,
    role: str,
) -> None:
    state = str(task.get("state") or "")
    if state == "cancelled":
        raise TaskError(
            language.failure(
                f"تسک `{task_id}` لغو شده و تغییر نمی‌کند",
                "اگر کار لازم است تسک تازه‌ای بسازید",
            ),
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "state": state},
        )
    if state not in _EDITABLE_STATES and role != "manager":
        raise TaskError(
            language.failure(
                f"تسک `{task_id}` در وضعیت `{state}` است",
                "از این وضعیت فقط مدیر می‌تواند آن را تغییر دهد",
            ),
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "state": state, "editable_states": list(_EDITABLE_STATES)},
        )
    if task.get("assignee") != metadata.get("developer"):
        raise TaskError(
            language.failure(
                f"تسک `{task_id}` به پیش‌نویس دیگری تعلق دارد",
                "تسک را از پیش‌نویس صاحبش ویرایش کنید",
            ),
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "assignee": task.get("assignee")},
        )


def edit(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    task_id: str,
    field: str,
    value: str,
    actor: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    if field not in intake.EDITABLE_FIELDS:
        raise UsageError(
            f"--field must be one of {', '.join(intake.EDITABLE_FIELDS)}, got {field!r}",
            details={"accepted": list(intake.EDITABLE_FIELDS)},
        )
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    warnings = list(state.warnings)
    now = model.now_iso()

    def apply(metadata: dict[str, Any], role: str) -> dict[str, Any]:
        task = intake.find_task(metadata, task_id)
        if task is None:
            raise TaskError(
                language.failure(
                    f"تسک `{task_id}` در این پیش‌نویس نیست",
                    "شناسه تسک را با `task list` بررسی کنید",
                ),
                code="TASK_NOT_FOUND",
                details={"task_id": task_id, "path": str(path)},
            )
        if task.get("origin") == "manager-assigned" and intake.awaiting_assignee_confirmation(task):
            if role == "developer":
                raise TaskError(
                    language.failure(
                        f"تسک `{task_id}` در انتظار تأیید شماست",
                        "به‌جای ویرایش، با `task request-change` تغییر بخواهید",
                    ),
                    code="TASK_NOT_EDITABLE",
                    details={
                        "task_id": task_id,
                        "state": task.get("state"),
                        "reason": "assignee_confirmation_pending",
                        "next_action": (
                            "task request-change --sprint "
                            f"{sprint_name} --developer {developer_name} --task-id {task_id} "
                            '--note "<what should change>"'
                        ),
                    },
                )
            if role == "manager" and actor_name != str(task.get("creator") or ""):
                raise Unauthorized(
                    language.failure(
                        f"این تسک را `{task.get('creator')}` ساخته است",
                        "پیش از تأیید مسئول، مدیر دیگری نمی‌تواند محتوایش را ویرایش کند؛ با سازنده هماهنگ کنید",
                    ),
                    code="UNAUTHORIZED",
                    details={
                        "task_id": task_id,
                        "actor": actor_name,
                        "creator": task.get("creator"),
                        "reason": "not_assigning_admin",
                    },
                )
        decision = model.check_task_editable(
            metadata,
            task_id,
            role=role,
            field_name=field,
            value=value,
            at=now,
            by=actor_name,
        )
        if not decision.allowed:
            deferred = metadata.get("deferred")
            if not isinstance(deferred, list):
                deferred = []
                metadata["deferred"] = deferred
            deferred.append(decision.deferred or {})
            capture.audit(
                metadata,
                actor=actor_name,
                role=role,
                action="task.deferred",
                task_id=task_id,
                detail=f"change to {field} deferred while the review batch is open",
            )
            capture.finish(metadata, actor=actor_name, material_change=False)
            return {"task": task, "became_ready": False, "frozen": decision}
        _guard_editable(metadata, task, task_id=task_id, role=role)
        parsed = _edit_value(vault, field, value, developer=developer_name, task_id=task_id)
        task[field] = parsed  # type: ignore[index]
        capture.audit(
            metadata,
            actor=actor_name,
            role=role,
            action="task.edited",
            task_id=task_id,
            detail=f"field={field}",
        )
        became_ready = _settle_state(metadata, task, actor=actor_name, role=role)
        intake.refresh_pending(metadata, at=now)
        capture.finish(metadata, actor=actor_name, material_change=True)
        return {
            "task": task,
            "became_ready": became_ready,
            "frozen": None,
            "parsed": parsed,
        }

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        outcome = apply(metadata, identity.actor_role)
        return envelope.ok(
            f"اجرای آزمایشی: {field} روی {task_id} تنظیم می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "edit_task" if outcome["frozen"] is None else "defer_edit",
                        "path": str(path),
                        "task_id": task_id,
                        "field": field,
                        "next_revision": metadata.get("revision"),
                        "task_state": outcome["task"].get("state"),
                    }
                ]
            },
            data=capture.task_data(path, metadata, task_id=task_id),
            warnings=warnings,
        )

    with locking.lock_for(path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, _body = draft_commands.load_draft(path)
        capture.check_base_revision(metadata, path, base_revision)
        outcome = apply(metadata, identity.actor_role)
        capture.validate_and_save(path, metadata)

    if outcome["frozen"] is not None:
        decision = outcome["frozen"]
        return envelope.failure(
            decision.code or "DRAFT_FROZEN",
            decision.message or "تسک تا وقتی دسته بازبینی باز است قفل است",
            details={
                "task_id": task_id,
                "field": field,
                "deferred": decision.deferred,
                "revision": metadata.get("revision"),
            },
            data=capture.task_data(path, metadata, task_id=task_id),
            warnings=warnings,
        )

    if outcome["became_ready"]:
        warnings.extend(
            checkpoint.checkpoint(
                vault, developer=developer_name, sprint=sprint_name, event="task ready"
            )
        )
    data = capture.task_data(
        path, metadata, task_id=task_id, question=capture.question_for(metadata, task_id)
    )
    if data["task"] and data["task"]["missing_fields"]:
        message = (
            f"{task_id} {field} به‌روزرسانی شد؛ ناقص: "
            + ", ".join(data["task"]["missing_fields"])
        )
    else:
        message = f"{task_id} {field} به‌روزرسانی شد"
    if outcome.get("parsed") is not None:
        echo = intake.estimate_confirmation(value, outcome["parsed"])
        if echo:
            message = f"{echo}؛ {message}"
    return envelope.ok(message, data=data, warnings=warnings)


# ── task cancel ─────────────────────────────────────────────────────────────


def cancel(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    task_id: str,
    reason: str,
    actor: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    if not str(reason or "").strip():
        raise UsageError("--reason is required to cancel a task")
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    warnings = list(state.warnings)
    now = model.now_iso()

    def apply(metadata: dict[str, Any], role: str) -> dict[str, Any]:
        task = intake.find_task(metadata, task_id)
        if task is None:
            raise TaskError(
                language.failure(
                    f"تسک `{task_id}` در این پیش‌نویس نیست",
                    "شناسه تسک را با `task list` بررسی کنید",
                ),
                code="TASK_NOT_FOUND",
                details={"task_id": task_id, "path": str(path)},
            )
        if task.get("state") == "cancelled":
            return {"task": task, "changed": False, "frozen": None}
        decision = model.check_task_editable(
            metadata,
            task_id,
            role=role,
            field_name="state",
            value="cancelled",
            at=now,
            by=actor_name,
        )
        if not decision.allowed:
            deferred = metadata.get("deferred")
            if not isinstance(deferred, list):
                deferred = []
                metadata["deferred"] = deferred
            deferred.append(decision.deferred or {})
            capture.audit(
                metadata,
                actor=actor_name,
                role=role,
                action="task.deferred",
                task_id=task_id,
                detail="cancel deferred while the review batch is open",
            )
            capture.finish(metadata, actor=actor_name, material_change=False)
            return {"task": task, "changed": False, "frozen": decision}
        allowed, why = model.transition_allowed(str(task.get("state")), "cancelled", role)
        if not allowed:
            raise TaskError(
                language.failure(
                    f"{why} (`{task_id}`)",
                    "وضعیت تسک را با `task list` ببینید و در صورت نیاز با مدیر هماهنگ کنید",
                ),
                code="TASK_NOT_EDITABLE",
                details={"task_id": task_id, "state": task.get("state")},
            )
        task["state"] = "cancelled"
        task["updated_at"] = now
        task["updated_by"] = actor_name
        capture.audit(
            metadata,
            actor=actor_name,
            role=role,
            action="task.cancelled",
            task_id=task_id,
            detail=str(reason).strip(),
        )
        intake.refresh_pending(metadata, at=now)
        capture.finish(metadata, actor=actor_name, material_change=True)
        return {"task": task, "changed": True, "frozen": None}

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        outcome = apply(metadata, identity.actor_role)
        return envelope.ok(
            f"اجرای آزمایشی: {task_id} لغو می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "cancel_task" if outcome["changed"] else "no_change",
                        "path": str(path),
                        "task_id": task_id,
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data=capture.task_data(path, metadata, task_id=task_id),
            warnings=warnings,
        )

    with locking.lock_for(path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, _body = draft_commands.load_draft(path)
        capture.check_base_revision(metadata, path, base_revision)
        outcome = apply(metadata, identity.actor_role)
        if outcome["changed"] or outcome["frozen"] is not None:
            capture.validate_and_save(path, metadata)

    if outcome["frozen"] is not None:
        decision = outcome["frozen"]
        return envelope.failure(
            decision.code or "DRAFT_FROZEN",
            decision.message or "تسک تا وقتی دسته بازبینی باز است قفل است",
            details={
                "task_id": task_id,
                "field": "state",
                "deferred": decision.deferred,
                "revision": metadata.get("revision"),
            },
            data=capture.task_data(path, metadata, task_id=task_id),
            warnings=warnings,
        )

    if outcome["changed"]:
        warnings.extend(
            checkpoint.checkpoint(
                vault, developer=developer_name, sprint=sprint_name, event="task cancelled"
            )
        )
        message = f"{task_id} لغو شد؛ ساعت برنامه‌ریزی‌شده اکنون {metadata.get('planned_hours')} است"
    else:
        warnings.append(
            language.failure(
                f"تسک `{task_id}` از قبل لغو شده بود",
                "چیزی تغییر نکرد؛ اگر کار لازم است تسک تازه‌ای بسازید",
            )
        )
        message = f"تسک {task_id} از قبل لغو شده است؛ پیش‌نویس بدون تغییر است"
    return envelope.ok(
        message,
        data=capture.task_data(path, metadata, task_id=task_id),
        warnings=warnings,
    )


# ── manager-assigned tasks ──────────────────────────────────────────────────

ASSIGNMENT_FIELDS = (
    "title",
    "cause",
    "proposed_solution",
    "acceptance_criteria",
    "hours_needed",
)


def _resolve_assignee_name(
    mapping: Mapping[str, Mapping[str, Any]], raw: str | None
) -> str:
    value = rbac.normalize(raw)
    if not value:
        raise UsageError(
            "--assignee is required",
            details={"accepted": "یک نام کاربری ثبت‌شده توسعه‌دهنده"},
        )
    if value in mapping:
        return value
    lowered = str(raw or "").strip().lower()
    for username, entry in mapping.items():
        if lowered in (
            str(entry.get("display_name") or "").lower(),
            str(entry.get("jira_username") or "").lower(),
        ):
            return username
    candidates = draft_commands._candidate_names(mapping, str(raw))
    problem = f"‹{raw}› در نگاشت تیم پیدا نشد"
    if candidates:
        problem += f" (نزدیک‌ترین‌ها: {', '.join(candidates)})"
    raise TaskError(
        language.failure(
            problem,
            "نام کاربری Mattermost خود را بررسی کنید یا به ادمین بگویید",
        ),
        code="UNKNOWN_ASSIGNEE",
        details={
            "assignee": str(raw),
            "candidates": candidates,
            "authority": "team-mapping.yaml",
        },
    )


def _content_key(task: Mapping[str, Any]) -> tuple[str, str, str, tuple[str, ...], float]:
    """The shared definition of "the same work" for a refusal."""
    return refusals.content_key(task)


def _declined_duplicate(
    metadata: Mapping[str, Any], candidate: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    """A pre-deploy refusal: the cancelled manager-assigned task in the Draft."""
    wanted = _content_key(candidate)
    for task in metadata.get("tasks") or []:
        if not isinstance(task, Mapping):
            continue
        if task.get("origin") != "manager-assigned" or task.get("state") != "cancelled":
            continue
        confirmation = task.get("assignee_confirmation")
        if not isinstance(confirmation, Mapping) or confirmation.get("state") != "declined":
            continue
        if _content_key(task) == wanted:
            return task
    return None


def _refused_before(
    vault: Path, sprint: str, assignee: str, candidate: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    """The one refusal ledger, either decline path, either order."""
    return refusals.find(
        vault,
        sprint=sprint,
        developer=assignee,
        key=refusals.content_key(candidate),
    )


def _moment(now_value: str | None, timezone_name: str) -> datetime:
    if now_value:
        try:
            value = datetime.fromisoformat(str(now_value))
        except ValueError as exc:
            raise UsageError(
                "--now must be an ISO 8601 timestamp",
                details={"accepted": "2026-12-02T10:00:00+03:30", "value": now_value},
            ) from exc
        if value.tzinfo is None:
            value = value.replace(tzinfo=ZoneInfo(timezone_name))
        return value
    return datetime.now(ZoneInfo(timezone_name))


def _holiday_dates(calendar: Any) -> list[date]:
    days: list[date] = []
    for entry in getattr(calendar, "team_holidays", None) or []:
        if not isinstance(entry, Mapping):
            continue
        try:
            days.append(date.fromisoformat(str(entry.get("date"))))
        except (TypeError, ValueError):
            continue
    return days


def _delivery(
    vault: Path,
    sprint_name: str,
    metadata: Mapping[str, Any] | None,
    entry: Mapping[str, Any] | None,
    *,
    now: datetime,
    timezone_name: str,
    config_path: str | Path | None,
) -> tuple[str, datetime]:
    """The preferred window and the first moment a DM may be sent."""
    window = peer_engine.preferred_window(entry)
    config = capacity_engine.load_config(
        capacity_engine.resolve_config_path(vault, config_path)
    )
    calendar = capacity_engine.load_calendar(vault, sprint_name)
    return window, peer_engine.delivery_moment(
        now,
        window=window,
        workdays=tuple(calendar.workdays or config.workdays),
        holidays=_holiday_dates(calendar),
        full_offs=peer_engine.declarations_off(metadata),
    )


def _hours_text(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    number = float(value)
    return f"{int(number)}h" if number.is_integer() else f"{number:g}h"


def _render_assignment_dm(
    task: Mapping[str, Any],
    *,
    sprint: str,
    admin_display: str,
    preview: Mapping[str, Any] | None,
) -> str:
    criteria = [
        str(item) for item in task.get("acceptance_criteria") or [] if str(item).strip()
    ]
    task_id = str(task.get("id"))
    developer = str(task.get("assignee"))
    lines = [
        f"تسک {task_id} از طرف {admin_display} به شما واگذار شد",
        f"از شما خواسته شده این کار را بر عهده بگیرید: {task.get('title')}",
        "",
        f"ساعت: {_hours_text(task.get('hours_needed'))}",
        "",
        "علت",
        str(task.get("cause") or "—"),
        "",
        "راه‌حل پیشنهادی",
        str(task.get("proposed_solution") or "—"),
        "",
        "معیارهای پذیرش",
    ]
    lines.extend(f"- {criterion}" for criterion in criteria)
    lines.extend(
        [
            "",
            peer_engine.render_capacity_preview(preview),
            "",
            "این تسک تا تأیید شما وارد Jira نمی‌شود. تأیید شما یعنی بررسی محتوا؛ ساخت "
            "تسک توسط مدیر همان تأیید است. این تأیید به اضافه‌بار رضایت نمی‌دهد.",
            "",
            f"تأیید: task confirm --sprint {sprint} --developer {developer} --task-id {task_id}",
            f'درخواست تغییر: task request-change --sprint {sprint} --developer {developer} '
            f'--task-id {task_id} --note "<what should change>"',
            f'رد: task decline --sprint {sprint} --developer {developer} '
            f'--task-id {task_id} --reason "<why>"',
            f"مرجع: nabat-assign/{task_id}",
        ]
    )
    return "\n".join(lines)


def _send_dm(
    vault: Path,
    sprint: str,
    recipient: str,
    text: str,
    *,
    sequence: str,
    warnings: list[str],
    what: str,
) -> bool:
    """One ledgered notice, so no first message is unrecorded.

    Delivery failures stay ``failed`` in the ledger for the next sweep; the
    command itself never rolls back. ``sequence`` names the logical event, so
    two notices of the same kind to one person do not collide.
    """
    now = datetime.fromisoformat(model.now_iso())
    result = notify.deliver_dm(
        vault,
        sprint=sprint,
        recipient=recipient,
        kind="task_notice",
        body=text,
        now=now,
        deadline=now + timedelta(days=1),
        transport=mattermost.transport_for(),
        sequence=sequence,
        payload={"action": "task_notice", "sprint": sprint},
    )
    status = str(result.get("status"))
    if status in ("sent", "recovered", "already_sent", "queued"):
        return True
    warnings.append(
        language.failure(
            f"the {what} DM to {recipient} failed ({result.get('error')})",
            "در دفتر اعلان ثبت شد و پویش بعدی دوباره تلاش می‌کند؛ "
            "این خطا را به مدیر سیستم بگویید",
            reader="operator",
        )
    )
    return False


def _assign_capacity(
    vault: Path,
    sprint_ref: Mapping[str, Any],
    metadata: dict[str, Any],
    *,
    actor: str,
    timezone_name: str,
    config_path: str | Path | None,
    warnings: list[str],
) -> None:
    sprint = {
        "name": sprint_ref["name"],
        "number": sprint_ref.get("number"),
        "start_date": sprint_ref["start_date"],
        "end_date": sprint_ref["end_date"],
        "method": sprint_ref.get("method") or "scrum",
    }
    config, result = capacity_commands._inputs(
        vault,
        sprint,
        metadata,
        config_path=config_path,
        timezone_name=timezone_name,
        actor=actor,
    )
    counts = result.snapshot["counts"]
    planned = result.snapshot["planned"]
    metadata["capacity_hours"] = counts["capacity_hours"]
    metadata["capacity_status"] = "computed"
    metadata["capacity_basis"] = capacity_commands._basis(result, config)
    metadata["planned_hours"] = planned["hours"]
    metadata["utilization_pct"] = planned["utilization_pct"]
    warnings.extend(capacity_commands._warning_messages(result))


def _target_metadata(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    metadata, _body = draft_commands.load_draft(path)
    return metadata


def assign(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    assignee: str,
    title: str | None = None,
    cause: str | None = None,
    proposed_solution: str | None = None,
    criteria: list[str] | None = None,
    hours: str | None = None,
    now_value: str | None = None,
    send: bool = True,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """A manager creates a task directly for one mapped developer.

    The task starts ``drafting`` with the manager's self-consent pending the
    assignee's confirmation. Only the assignee can confirm, request a change, or
    decline it; the creating admin is the only person who can edit its content
    before confirmation.
    """
    admin_name = rbac.require_admin(admin, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    mapping = draft_commands.load_team_mapping(vault)
    assignee_name = _resolve_assignee_name(mapping, assignee)
    sprint_ref = capacity_commands._resolve_sprint(vault, sprint)
    sprint_name = str(sprint_ref["name"])
    config_file = capacity_engine.resolve_config_path(vault, config_path)
    timezone_name = configfile.sprint_timezone_name(vault, None, config_file)
    now = _moment(now_value, timezone_name)

    if str(sprint_ref.get("status") or "").lower() == "completed" or now.date() >= sprint_ref["end_date"]:
        raise TaskError(
            language.failure(
                f"اسپرینت `{sprint_name}` بسته شده است",
                "پس از پایان اسپرینت تسک واگذار نمی‌شود؛ برای اسپرینت بعد برنامه بگیرید",
            ),
            code="REQUEST_AFTER_SPRINT_END",
            details={
                "sprint": sprint_name,
                "end_date": sprint_ref["end_date"].isoformat(),
                "now": now.date().isoformat(),
            },
        )

    values, invalid = _parse_supplied(
        {
            "title": title,
            "cause": cause,
            "proposed_solution": proposed_solution,
            "acceptance_criteria": criteria,
            "hours_needed": hours,
        },
        hours_per_day=_estimate_day(vault, hours),
    )
    if invalid:
        field = next(
            (name for name in intake.FIELD_ORDER if name in invalid),
            next(iter(invalid)),
        )
        error = invalid[field]
        raise TaskError(
            intake.failure_message(error, task_id="the assignment"),
            code=error.code,
            details={
                "field": field,
                "accepted": error.accepted,
                "value": error.value,
                "invalid_fields": [
                    {
                        "field": name,
                        "code": invalid[name].code,
                        "message": invalid[name].what_failed,
                        "accepted": invalid[name].accepted,
                        "value": invalid[name].value,
                    }
                    for name in intake.FIELD_ORDER
                    if name in invalid
                ],
            },
        )
    missing = [field for field in ASSIGNMENT_FIELDS if values.get(field) in (None, "", [])]
    if missing:
        raise TaskError(
            language.failure(
                "تسک واگذارشده پیش از ارسال باید محتوای کامل داشته باشد",
                "این فیلدها را کامل کنید: "
                + "، ".join(f"`{field}`" for field in missing),
            ),
            code="TASK_INCOMPLETE",
            details={"missing_fields": missing, "accepted": list(ASSIGNMENT_FIELDS)},
        )

    self_assigned = assignee_name == admin_name
    phase = peer_engine.phase_for(now, start_date=sprint_ref["start_date"])
    path = draft_commands.draft_path(vault, sprint_name, assignee_name)
    at = model.now_iso()
    warnings = list(state.warnings)
    sprint_target = draft_commands.SprintRef(
        name=sprint_name,
        number=sprint_ref.get("number") if isinstance(sprint_ref.get("number"), int) else None,
        registered=True,
    )

    def build(metadata: dict[str, Any]) -> str:
        tasks = metadata.get("tasks")
        if not isinstance(tasks, list):
            tasks = []
            metadata["tasks"] = tasks
        task_id = model.next_task_id(assignee_name, tasks)
        task = capture.new_task(
            task_id=task_id,
            creator=admin_name,
            assignee=assignee_name,
            developer=assignee_name,
            at=at,
            title=values.get("title"),
            cause=values.get("cause"),
            proposed_solution=values.get("proposed_solution"),
            acceptance_criteria=values.get("acceptance_criteria"),
            hours_needed=values.get("hours_needed"),
            origin="manager-assigned",
            phase=phase,
        )
        duplicate = _declined_duplicate(metadata, task)
        if duplicate is not None:
            raise TaskError(
                language.failure(
                    f"`{assignee_name}` همین کار را در {sprint_name} یک بار رد کرده است",
                    "برای این اسپرینت، کار برای او دوباره ساخته نمی‌شود؛ محتوا را تغییر دهید یا کس دیگری را انتخاب کنید",
                ),
                code="ASSIGNMENT_DECLINED",
                details={
                    "assignee": assignee_name,
                    "sprint": sprint_name,
                    "declined_task_id": duplicate.get("id"),
                    "reason": "assignee_declined",
                    "accepted": "محتوای متفاوت یا مسئول دیگر",
                },
            )
        refused = _refused_before(vault, sprint_name, assignee_name, task)
        if refused is not None:
            ref = str(refused.get("ref") or "")
            source = str(refused.get("source") or "")
            raise TaskError(
                language.failure(
                    "این همکار همین محتوا را در این اسپرینت یک بار رد کرده است",
                    "محتوای کار را واقعاً تغییر دهید یا آن را به کس دیگری بسپارید",
                ),
                code="ASSIGNMENT_DECLINED",
                details={
                    "assignee": assignee_name,
                    "sprint": sprint_name,
                    "declined_task_id": ref if source == "task_assign" else None,
                    "declined_request_id": ref if source == "peer_request" else None,
                    "refused_source": source,
                    "reason": "assignee_declined",
                    "accepted": "محتوای متفاوت یا مسئول دیگر",
                },
            )
        task["dedup_status"] = "clear"
        task["dedup_resolution"] = "new"
        task["dedup_resolved_by"] = admin_name
        task["dedup_resolved_at"] = at
        task["self_consented"] = True
        task["consent_source"] = "self_consent"
        task["manager_consent_by"] = admin_name
        if self_assigned:
            task["manager_consent"] = "approved"
            task["manager_consent_at"] = at
            task["assignee_confirmation"] = {"state": "confirmed", "at": at, "note": None}
            task["state"] = "approved"
            task["consent_hash"] = plan_engine.task_hash(task)
            action = "task.assigned_self"
            detail = "the manager assigned the task to themselves; creation is the confirmation"
        else:
            task["manager_consent"] = "pending"
            task["manager_consent_at"] = None
            task["assignee_confirmation"] = {"state": "pending", "at": None, "note": None}
            action = "task.assigned"
            detail = f"assigned by {admin_name}; waiting for the assignee's confirmation"
        tasks.append(task)
        capture.audit(
            metadata,
            actor=admin_name,
            role="manager",
            action=action,
            task_id=task_id,
            detail=detail,
        )
        intake.refresh_pending(metadata, at=at)
        capture.finish(metadata, actor=admin_name, material_change=True)
        _assign_capacity(
            vault,
            sprint_ref,
            metadata,
            actor=admin_name,
            timezone_name=timezone_name,
            config_path=config_path,
            warnings=warnings,
        )
        return task_id

    if effective_dry_run:
        metadata = _target_metadata(path)
        if metadata is None:
            metadata, _created, build_warnings = capture.load_or_build(
                vault,
                draft_commands.resolve_identity(vault, admin_name, assignee_name, env=env),
                sprint_target,
                at=at,
            )
            warnings.extend(build_warnings)
        else:
            metadata = dict(metadata)
        task_id = build(metadata)
        task = intake.find_task(metadata, task_id) or {}
        preview = peer_engine.projected_capacity(metadata, 0)
        return envelope.ok(
            f"اجرای آزمایشی: {task_id} به {assignee_name} · {sprint_name} واگذار می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "assign_task",
                        "path": str(path),
                        "task_id": task_id,
                        "assignee": assignee_name,
                        "state": task.get("state"),
                        "confirmation": (task.get("assignee_confirmation") or {}).get("state"),
                        "capacity": preview,
                        "dm_recipient": None if self_assigned else assignee_name,
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data={
                "path": str(path),
                "sprint": sprint_name,
                "task_id": task_id,
                "task": capture.task_data(path, metadata, task_id=task_id)["task"],
                "self_assigned": self_assigned,
            },
            warnings=warnings,
        )

    with locking.lock_for(path):
        identity = draft_commands.resolve_identity(vault, admin_name, assignee_name, env=env)
        metadata, created, build_warnings = capture.load_or_build(
            vault, identity, sprint_target, at=at
        )
        warnings.extend(build_warnings)
        expected = 0 if created else metadata.get("revision")
        if base_revision is not None and base_revision != expected:
            raise TaskError(
                language.failure(
                    "پیش‌نویس پس از مطالعه شما تغییر کرده است",
                    "آن را دوباره بخوانید و تکرار کنید",
                ),
                code="STALE_REVISION",
                details={
                    "path": str(path),
                    "base_revision": base_revision,
                    "current_revision": metadata.get("revision"),
                },
            )
        task_id = build(metadata)
        capture.validate_and_save(path, metadata)

    stored = intake.find_task(metadata, task_id) or {}
    preview = peer_engine.projected_capacity(metadata, 0)
    notification: dict[str, Any] = {"sent": False, "recipient": None, "delivery_at": None}
    if not self_assigned:
        entry = mapping.get(assignee_name)
        window, delivery = _delivery(
            vault,
            sprint_name,
            metadata,
            entry,
            now=now,
            timezone_name=timezone_name,
            config_path=config_path,
        )
        if send and delivery <= now:
            text = _render_assignment_dm(
                stored,
                sprint=sprint_name,
                admin_display=str((mapping.get(admin_name) or {}).get("display_name") or admin_name),
                preview=preview,
            )
            notification = {
                "sent": _send_dm(
                    vault,
                    sprint_name,
                    assignee_name,
                    text,
                    sequence=f"assign:{task_id}",
                    warnings=warnings,
                    what="task assignment",
                ),
                "recipient": assignee_name,
                "window": window,
                "delivery_at": delivery.replace(microsecond=0).isoformat(),
            }
        else:
            notification = {
                "sent": False,
                "recipient": assignee_name,
                "window": window,
                "delivery_at": delivery.replace(microsecond=0).isoformat(),
            }
            if send:
                warnings.append(
                    language.failure(
                        f"`{assignee_name}` بیرون از پنجره پیام خصوصی است",
                        "اعلان واگذاری برای "
                        f"{delivery.replace(microsecond=0).isoformat()} زمان‌بندی شد",
                    )
                )
        if send:
            manager_text = (
                f"تسک {task_id} به {assignee_name} واگذار شد: {stored.get('title')} "
                f"({_hours_text(stored.get('hours_needed'))}).\n"
                "از مسئول خواسته شد تأیید کند، تغییر بخواهد یا رد کند. "
                "تا تأیید مسئول هیچ ایشویی در Jira ساخته نمی‌شود."
            )
            _send_dm(
                vault,
                sprint_name,
                admin_name,
                manager_text,
                sequence=f"assign-manager:{task_id}",
                warnings=warnings,
                what="task assignment",
            )

    data = capture.task_data(
        path,
        metadata,
        task_id=task_id,
        question=capture.question_for(metadata, task_id),
        extra={
            "task_id": task_id,
            "self_assigned": self_assigned,
            "confirmation": stored.get("assignee_confirmation"),
            "capacity": preview,
            "notification": notification,
            "immediate_write": None,
        },
    )
    if isinstance(data.get("task"), dict):
        data["task"].update(
            {
                "origin": stored.get("origin"),
                "phase": stored.get("phase"),
                "manager_consent": stored.get("manager_consent"),
                "consent_source": stored.get("consent_source"),
                "confirmation": stored.get("assignee_confirmation"),
            }
        )
    return envelope.ok(
        f"{task_id} به {assignee_name} · {sprint_name} واگذار شد؛ "
        + ("ساخت همان تأیید است" if self_assigned else "در انتظار مسئول"),
        data=data,
        warnings=warnings,
    )


def decline(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    task_id: str,
    reason: str,
    actor: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """The assignee declines a manager-assigned task; it is cancelled for good."""
    text = str(reason or "").strip()
    if not text:
        raise UsageError("--reason is required to decline a task")
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    _assignee_identity(vault, actor_name, developer_name, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    warnings = list(state.warnings)
    now = model.now_iso()

    def apply(metadata: dict[str, Any]) -> dict[str, Any]:
        task = intake.find_task(metadata, task_id)
        if task is None:
            raise TaskError(
                language.failure(
                    f"تسک `{task_id}` در این پیش‌نویس نیست",
                    "شناسه تسک را با `task list` بررسی کنید",
                ),
                code="TASK_NOT_FOUND",
                details={"task_id": task_id, "path": str(path)},
            )
        _seeded_guard(task, task_id=task_id, developer=developer_name)
        confirmation = task.get("assignee_confirmation") or {}
        if confirmation.get("state") == "declined" and task.get("state") == "cancelled":
            return {"task": task, "already": True}
        allowed, why = model.transition_allowed(str(task.get("state")), "cancelled", "developer")
        if not allowed:
            raise TaskError(
                language.failure(
                    f"{why} (`{task_id}`)",
                    "وضعیت تسک را با `task list` ببینید و در صورت نیاز با مدیر هماهنگ کنید",
                ),
                code="TASK_NOT_EDITABLE",
                details={"task_id": task_id, "state": task.get("state")},
            )
        task["assignee_confirmation"] = {"state": "declined", "at": now, "note": text}
        task["state"] = "cancelled"
        task["updated_at"] = now
        task["updated_by"] = actor_name
        capture.audit(
            metadata,
            actor=actor_name,
            role="developer",
            action="task.declined",
            task_id=task_id,
            detail=f"assignee_declined: {text}",
        )
        intake.refresh_pending(metadata, at=now)
        capture.finish(metadata, actor=actor_name, material_change=True)
        if metadata.get("capacity_status") == "stale":
            _recompute_declined_capacity(vault, sprint_name, metadata, actor=actor_name, warnings=warnings)
        return {"task": task, "already": False}

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        outcome = apply(metadata)
        return envelope.ok(
            f"اجرای آزمایشی: {task_id} رد می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "decline_task",
                        "path": str(path),
                        "task_id": task_id,
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data=capture.task_data(path, metadata, task_id=task_id),
            warnings=warnings,
        )

    with locking.lock_for(path):
        _assignee_identity(vault, actor_name, developer_name, env)
        metadata, _body = draft_commands.load_draft(path)
        capture.check_base_revision(metadata, path, base_revision)
        outcome = apply(metadata)
        if not outcome["already"]:
            capture.validate_and_save(path, metadata)

    if outcome["already"]:
        warnings.append(
            language.failure(
                f"تسک `{task_id}` از قبل رد شده بود",
                "چیزی تغییر نکرد؛ با مدیر هماهنگ کنید",
            )
        )
    else:
        try:
            refusals.record(
                vault,
                sprint=sprint_name,
                developer=developer_name,
                source="task_assign",
                ref=task_id,
                content=outcome["task"],
                at=now,
            )
        except TaskError as exc:
            warnings.append(
                language.failure(
                    f"the refusal ledger was not written after the decline ({exc.message})",
                    "این خطا را به مدیر سیستم بگویید تا دفتر امتناع را بررسی کند",
                    reader="operator",
                )
            )
        creator = str(outcome["task"].get("creator") or "")
        if creator and creator != developer_name:
            _send_dm(
                vault,
                sprint_name,
                creator,
                f"{developer_name} تسک {task_id} را در {sprint_name} رد کرد: {text}\n"
                "تسک لغو شد و در این اسپرینت برای این مسئول دوباره ساخته نمی‌شود.",
                sequence=f"decline:{task_id}",
                warnings=warnings,
                what="task decline",
            )
    return envelope.ok(
        f"{developer_name} تسک {task_id} را رد کرد؛ با assignee_declined لغو شد",
        data=capture.task_data(path, metadata, task_id=task_id),
        warnings=warnings,
    )


def _recompute_declined_capacity(
    vault: Path,
    sprint_name: str,
    metadata: dict[str, Any],
    *,
    actor: str,
    warnings: list[str],
) -> None:
    try:
        sprint_ref = capacity_commands._resolve_sprint(vault, sprint_name)
        config_file = capacity_engine.resolve_config_path(vault, None)
        timezone_name = configfile.sprint_timezone_name(vault, None, config_file)
        _assign_capacity(
            vault,
            sprint_ref,
            metadata,
            actor=actor,
            timezone_name=timezone_name,
            config_path=None,
            warnings=warnings,
        )
    except TaskError as exc:  # the decline stands even if capacity cannot refresh
        warnings.append(
            language.failure(
                f"capacity was left stale after the decline: {exc.message}",
                "ظرفیت را با `capacity update` دوباره محاسبه کنید؛ این خطا را به مدیر سیستم بگویید",
                reader="operator",
            )
        )


# ── assignee confirmation (manager-assigned tasks) ──────────────────────────


_CONFIRMABLE_STATES = ("drafting", "ready")


def _assignee_identity(
    vault: Path, actor_name: str, developer_name: str, env: dict[str, str] | None
) -> draft_commands.Identity:
    """The sender is recognized first; only the assignee may confirm or object."""
    identity = draft_commands.resolve_identity(vault, actor_name, actor_name, env=env)
    if actor_name != developer_name:
        raise Unauthorized(
            language.failure(
                "فقط مسئول تسک می‌تواند آن را تأیید کند یا تغییر بخواهد",
                "این کار را به مسئول بسپارید یا با مدیر هماهنگ کنید",
            ),
            details={
                "reason": "not_the_assignee",
                "actor": actor_name,
                "developer": developer_name,
            },
        )
    return identity


def _seeded_guard(task: Mapping[str, Any], *, task_id: str, developer: str) -> None:
    if task.get("state") == "cancelled":
        raise TaskError(
            language.failure(
                f"تسک `{task_id}` لغو شده و تغییر نمی‌کند",
                "اگر کار لازم است تسک تازه‌ای بسازید",
            ),
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "state": "cancelled"},
        )
    if task.get("origin") != "manager-assigned":
        raise TaskError(
            language.failure(
                f"تسک `{task_id}` را مدیر نساخته و تأیید مسئول لازم ندارد",
                "برای تغییر آن از `task edit` استفاده کنید",
            ),
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "origin": task.get("origin")},
        )
    confirmation = task.get("assignee_confirmation")
    if not isinstance(confirmation, Mapping):
        raise TaskError(
            language.failure(
                f"برای تسک `{task_id}` رکورد تأیید ثبت نشده است",
                "با مدیر هماهنگ کنید تا تسک دوباره واگذار شود",
            ),
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id},
        )
    if task.get("state") not in _CONFIRMABLE_STATES:
        raise TaskError(
            language.failure(
                f"تسک `{task_id}` در وضعیت `{task.get('state')}` است",
                "تأیید در این وضعیت ممکن نیست؛ وضعیت را با `task list` ببینید",
            ),
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "state": task.get("state")},
        )
    if str(task.get("assignee")) != developer:
        raise TaskError(
            language.failure(
                f"تسک `{task_id}` به توسعه‌دهنده دیگری سپرده شده است",
                "با مدیر هماهنگ کنید",
            ),
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "assignee": task.get("assignee")},
        )


def _confirm_write(
    vault: Path,
    sprint_name: str,
    developer: str,
    task_id: str,
    *,
    warnings: list[str],
    config_path: str | None = None,
) -> dict[str, Any] | None:
    """Approve-then-write: the same writer the scheduler uses, in-process.

    It runs only when the vault sprint is active and already has a Jira sprint;
    otherwise the consent stands and the next scheduler write picks the task up.
    """
    context = writer.sprint_context(vault, sprint_name)
    if (
        context.status != "active"
        or not context.jira_sprint_id
        or context.migration_status in ("pending", "failed")
    ):
        return None
    path = draft_commands.draft_path(vault, sprint_name, developer)

    with locking.lock_for(path):
        metadata, _body = draft_commands.load_draft(path)
        task = intake.find_task(metadata, task_id)
        if task is None or task.get("state") != "approved":
            return None
        gate = plan_engine.review_gate(metadata)
        blocked = {
            plan_engine.GATE_OVERLOAD_UNCONSENTED,
            plan_engine.GATE_CONSENT_STALE,
            plan_engine.GATE_ZERO_CAPACITY,
        }
        if blocked & set(gate.reasons):
            jira = task.get("jira") if isinstance(task.get("jira"), dict) else {}
            jira["write_status"] = "gated"
            jira["gate_reason"] = "overload_consent_required"
            jira["last_error"] = "overload_consent_required"
            task["jira"] = jira
            capture.finish(metadata, actor=task.get("assignee") or developer, material_change=False)
            capture.validate_and_save(path, metadata)
            warnings.append(
                language.failure(
                    f"تسک `{task_id}` تأیید شد اما نوشتن آن گره خورده است",
                    "برنامه از ظرفیت بیشتر است و برای نسخه فعلی برنامه تأیید اضافه‌بار لازم دارد",
                )
            )
            return {"status": "gated", "gate_reason": "overload_consent_required"}
        config = writer.load_config(vault, config_path)
        transport = writer.transport_for()
        from . import review as review_commands

        record = review_commands.load_review(
            review_commands.review_path(vault, sprint_name)
        )

        def persist() -> None:
            capture.finish(metadata, actor=writer.ACTOR, material_change=False)
            draft_commands.save_draft(path, metadata)

        try:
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
        except Exception as exc:  # the approval must survive a writer fault
            warnings.append(
                language.failure(
                    f"تسک `{task_id}` تأیید شد اما نوشتن فوری ناموفق ماند "
                    f"({type(exc).__name__})",
                    "زمان‌بند دوباره تلاش می‌کند؛ اگر تکرار شد به مدیر سیستم بگویید",
                )
            )
            return {"status": "failed", "error_class": type(exc).__name__}
    return result.to_data()


def confirm(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    task_id: str,
    actor: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """The assignee confirms a manager-seeded task; it becomes ready when valid."""
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    _assignee_identity(vault, actor_name, developer_name, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    warnings = list(state.warnings)
    now = model.now_iso()

    def apply(metadata: dict[str, Any]) -> dict[str, Any]:
        task = intake.find_task(metadata, task_id)
        if task is None:
            raise TaskError(
                language.failure(
                    f"تسک `{task_id}` در این پیش‌نویس نیست",
                    "شناسه تسک را با `task list` بررسی کنید",
                ),
                code="TASK_NOT_FOUND",
                details={"task_id": task_id, "path": str(path)},
            )
        _seeded_guard(task, task_id=task_id, developer=developer_name)
        confirmation = task.get("assignee_confirmation") or {}
        self_consent = (
            task.get("manager_consent") == "pending"
            and task.get("consent_source") == "self_consent"
            and task.get("self_consented") is True
        )
        done_states = ("approved", "written") if self_consent else ("ready",)
        if confirmation.get("state") == "confirmed" and task.get("state") in done_states:
            return {
                "task": task,
                "already": True,
                "missing": [],
                "became_ready": False,
                "approved": self_consent,
            }
        missing = intake.missing_fields(task, developer_name)
        if missing:
            intake.refresh_pending(metadata, at=now)
            return {
                "task": task,
                "already": False,
                "missing": missing,
                "became_ready": False,
                "approved": False,
            }
        task["assignee_confirmation"] = {"state": "confirmed", "at": now, "note": None}
        capture.audit(
            metadata,
            actor=actor_name,
            role="developer",
            action="task.assignee_confirmed",
            task_id=task_id,
            detail="assignee confirmed the seeded content",
        )
        became_ready = False
        blocking = dedup.blocking_reasons(task)
        if blocking:
            raise TaskError(
                language.failure(
                    f"تسک `{task_id}` تا روشن نشدن تکراری‌زدایی آماده نمی‌شود "
                    f"({', '.join(blocking)})",
                    "تکراری‌زدایی را ببندید و دوباره تأیید کنید",
                ),
                code="DEDUP_REQUIRED",
                details={"task_id": task_id, "reasons": blocking},
            )
        if self_consent:
            # The manager's creation is the consent; confirming it completes the
            # self-consent and approves the task without opening a review batch.
            task["manager_consent"] = "approved"
            task["manager_consent_by"] = str(task.get("creator") or "")
            task["manager_consent_at"] = now
            task["consent_source"] = "self_consent"
            task["state"] = "approved"
            task["consent_hash"] = plan_engine.task_hash(task)
            capture.audit(
                metadata,
                actor=actor_name,
                role="developer",
                action="task.approved",
                task_id=task_id,
                detail="assignee confirmation completed the manager's self-consent",
            )
        elif task.get("state") == "drafting":
            allowed, why = model.transition_allowed("drafting", "ready", "developer")
            if not allowed:
                raise TaskError(
                    language.failure(
                        f"{why} (`{task_id}`)",
                        "محتوای تسک را با `task edit` کامل کنید و دوباره تأیید کنید",
                    ),
                    code="TASK_NOT_EDITABLE",
                    details={"task_id": task_id, "state": task.get("state")},
                )
            task["state"] = "ready"
            became_ready = True
            capture.audit(
                metadata,
                actor=actor_name,
                role="developer",
                action="task.ready",
                task_id=task_id,
                detail="assignee confirmed the content",
            )
        task["updated_at"] = now
        task["updated_by"] = actor_name
        intake.refresh_pending(metadata, at=now)
        capture.finish(metadata, actor=actor_name, material_change=False)
        return {
            "task": task,
            "already": False,
            "missing": [],
            "became_ready": became_ready,
            "approved": self_consent,
        }

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        outcome = apply(metadata)
        action = (
            "confirm_task"
            if not outcome["already"] and not outcome["missing"]
            else "no_change"
        )
        return envelope.ok(
            f"اجرای آزمایشی: عملیات {action} روی {task_id}",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": action,
                        "path": str(path),
                        "task_id": task_id,
                        "missing_fields": outcome["missing"],
                        "approve": outcome.get("approved", False),
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data=capture.task_data(path, metadata, task_id=task_id),
            warnings=warnings,
        )

    with locking.lock_for(path):
        _assignee_identity(vault, actor_name, developer_name, env)
        metadata, _body = draft_commands.load_draft(path)
        capture.check_base_revision(metadata, path, base_revision)
        outcome = apply(metadata)
        if not outcome["missing"] and not outcome["already"]:
            capture.validate_and_save(path, metadata)

    if outcome["missing"]:
        return envelope.failure(
            "TASK_INCOMPLETE",
            f"{task_id} هنوز به {', '.join(outcome['missing'])} نیاز دارد؛ پیش از تأیید آن را کامل کنید",
            details={
                "task_id": task_id,
                "missing_fields": outcome["missing"],
                "question": capture.question_for(metadata, task_id),
                "next_action": (
                    f"{outcome['missing'][0]} ناقص را با "
                    "`pending answer --value <value> --confirm` بفرستید"
                ),
                "revision": metadata.get("revision"),
            },
            data=capture.task_data(path, metadata, task_id=task_id),
            warnings=warnings,
        )

    if outcome["already"]:
        warnings.append(
            language.failure(
                f"تسک `{task_id}` از قبل تأیید شده بود",
                "چیزی تغییر نکرد",
            )
        )
        return envelope.ok(
            f"{task_id} از قبل تأیید شده و در وضعیت {outcome['task'].get('state')} است",
            data=capture.task_data(path, metadata, task_id=task_id),
            warnings=warnings,
        )

    write: dict[str, Any] | None = None
    if outcome.get("approved"):
        write = _confirm_write(vault, sprint_name, developer_name, task_id, warnings=warnings)
        metadata, _body = draft_commands.load_draft(path)
        stored = intake.find_task(metadata, task_id) or outcome["task"]
        data = capture.task_data(
            path,
            metadata,
            task_id=task_id,
            question=capture.question_for(metadata, task_id),
            extra={"write": write, "state": stored.get("state")},
        )
        gate = (stored.get("jira") or {}).get("gate_reason")
        message = (
            f"{developer_name} تسک {task_id} را تأیید کرد؛ تأیید شد"
            + (f" و به {gate} گره خورد" if gate else "")
        )
        if write is not None:
            message += f"؛ نوشتن فوری {write.get('status')}"
        return envelope.ok(message, data=data, warnings=warnings)

    if outcome["became_ready"]:
        warnings.extend(
            checkpoint.checkpoint(
                vault, developer=developer_name, sprint=sprint_name, event="task ready"
            )
        )
    return envelope.ok(
        f"{developer_name} تسک {task_id} را تأیید کرد؛ وضعیت {outcome['task'].get('state')}",
        data=capture.task_data(path, metadata, task_id=task_id),
        warnings=warnings,
    )


def request_change(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    task_id: str,
    note: str,
    actor: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """The assignee asks for a change; the task stays drafting for correction."""
    if not str(note or "").strip():
        raise UsageError("--note is required to request a change")
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    _assignee_identity(vault, actor_name, developer_name, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    warnings = list(state.warnings)
    now = model.now_iso()

    def apply(metadata: dict[str, Any]) -> dict[str, Any]:
        task = intake.find_task(metadata, task_id)
        if task is None:
            raise TaskError(
                language.failure(
                    f"تسک `{task_id}` در این پیش‌نویس نیست",
                    "شناسه تسک را با `task list` بررسی کنید",
                ),
                code="TASK_NOT_FOUND",
                details={"task_id": task_id, "path": str(path)},
            )
        _seeded_guard(task, task_id=task_id, developer=developer_name)
        confirmation = task.get("assignee_confirmation") or {}
        already = (
            confirmation.get("state") == "change_requested"
            and str(confirmation.get("note") or "") == str(note).strip()
            and task.get("state") == "drafting"
        )
        task["assignee_confirmation"] = {
            "state": "change_requested",
            "at": now,
            "note": str(note).strip(),
        }
        reopened = False
        if task.get("state") == "ready":
            allowed, why = model.transition_allowed("ready", "drafting", "developer")
            if not allowed:
                raise TaskError(
                    language.failure(
                        f"{why} (`{task_id}`)",
                        "وضعیت تسک را با `task list` ببینید و در صورت نیاز با مدیر هماهنگ کنید",
                    ),
                    code="TASK_NOT_EDITABLE",
                    details={"task_id": task_id, "state": task.get("state")},
                )
            task["state"] = "drafting"
            reopened = True
        task["updated_at"] = now
        task["updated_by"] = actor_name
        capture.audit(
            metadata,
            actor=actor_name,
            role="developer",
            action="task.change_requested",
            task_id=task_id,
            detail=str(note).strip(),
        )
        intake.refresh_pending(metadata, at=now)
        capture.finish(metadata, actor=actor_name, material_change=False)
        return {"task": task, "already": already, "reopened": reopened}

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        outcome = apply(metadata)
        return envelope.ok(
            f"اجرای آزمایشی: برای {task_id} درخواست تغییر ثبت می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "request_change",
                        "path": str(path),
                        "task_id": task_id,
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data=capture.task_data(path, metadata, task_id=task_id),
            warnings=warnings,
        )

    with locking.lock_for(path):
        _assignee_identity(vault, actor_name, developer_name, env)
        metadata, _body = draft_commands.load_draft(path)
        capture.check_base_revision(metadata, path, base_revision)
        outcome = apply(metadata)
        if not outcome["already"]:
            capture.validate_and_save(path, metadata)

    if outcome["already"]:
        warnings.append(
            language.failure(
                f"درخواست تغییر برای `{task_id}` از قبل ثبت شده بود",
                "چیزی تغییر نکرد",
            )
        )
    else:
        creator = str(outcome["task"].get("creator") or "")
        if creator and creator != developer_name:
            _send_dm(
                vault,
                sprint_name,
                creator,
                f"{developer_name} برای {task_id} در {sprint_name} درخواست تغییر داد: "
                f"{str(note).strip()}\n"
                "تسک در وضعیت drafting ماند؛ محتوایش را اصلاح کنید تا مسئول تأیید کند.",
                sequence=f"change-request:{task_id}",
                warnings=warnings,
                what="change request",
            )
    return envelope.ok(
        f"درخواست تغییر روی {task_id} ثبت شد؛ تا تأیید شما در drafting می‌ماند",
        data=capture.task_data(
            path, metadata, task_id=task_id, question=capture.question_for(metadata, task_id)
        ),
        warnings=warnings,
    )
