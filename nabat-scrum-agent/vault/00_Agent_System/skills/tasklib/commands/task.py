"""``task add``, ``task list``, ``task edit``, and ``task cancel``.

One task at a time, one question at a time. The helper owns the id, the
canonical task shape, validation, the pending question, the derived state, the
audit entry, the revision, and the checkpoint. A validation error still keeps
every captured field: an invalid supplied value is asked again, never dropped.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .. import checkpoint, dedup, envelope, feature, intake, locking, model, rbac
from .. import adhoc as adhoc_engine
from ..errors import TaskError, Unauthorized, UsageError
from . import capture
from . import draft as draft_commands


# ── shared helpers ──────────────────────────────────────────────────────────


def _parse_supplied(
    values: Mapping[str, Any],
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
            parsed[field] = intake.parse_field(field, raw)
        except intake.FieldValueError as exc:
            invalid[field] = exc
    return parsed, invalid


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
            f"sprint {sprint_ref.name} is active: this task is mid-sprint work and needs an "
            "ad-hoc manager review before it can be written"
        )

    values, invalid = _parse_supplied(
        {
            "title": title,
            "cause": cause,
            "proposed_solution": proposed_solution,
            "acceptance_criteria": criteria,
            "hours_needed": hours,
        }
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
            f"dry run: would add {task_id} to {sprint_ref.name}",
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
                "the Draft changed since you read it; re-read it and retry",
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
            f"task {task_id} was created, but {intake.failure_message(invalid[first], task_id=task_id)}"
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
            else f"next for {question['task_id']}: {question['question']}"
        )
        message = f"Added {task_id} to {sprint_ref.name}; {next_line}"
    else:
        message = f"Added {task_id} to {sprint_ref.name}; the task is ready"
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
        summary = "no tasks yet"
    else:
        summary = (
            f"{len(active)} task(s): "
            + ", ".join(f"{task['id']} {task['state']}" for task in active)
        )
        if missing:
            summary += "; missing " + "; ".join(
                f"{task_id}: {', '.join(fields)}" for task_id, fields in missing.items()
            )
    return envelope.ok(
        f"{developer_name} · {sprint_name} is {data['derived_state']} — {summary}",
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
        return intake.parse_field(field, raw)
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
            f"task {task_id} is cancelled; nothing can change it",
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "state": state},
        )
    if state not in _EDITABLE_STATES and role != "manager":
        raise TaskError(
            f"task {task_id} is {state}; only an admin can change it from here",
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "state": state, "editable_states": list(_EDITABLE_STATES)},
        )
    if task.get("assignee") != metadata.get("developer"):
        raise TaskError(
            f"task {task_id} belongs to another Draft; it cannot be edited here",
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
                f"task {task_id!r} is not in this Draft",
                code="TASK_NOT_FOUND",
                details={"task_id": task_id, "path": str(path)},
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
        return {"task": task, "became_ready": became_ready, "frozen": None}

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        outcome = apply(metadata, identity.actor_role)
        return envelope.ok(
            f"dry run: would set {field} on {task_id}",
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
            decision.message or "the task is frozen while the review batch is open",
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
            f"Updated {task_id} {field}; missing: "
            + ", ".join(data["task"]["missing_fields"])
        )
    else:
        message = f"Updated {task_id} {field}"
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
                f"task {task_id!r} is not in this Draft",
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
                f"task {task_id} cannot be cancelled: {why}",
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
            f"dry run: would cancel {task_id}",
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
            decision.message or "the task is frozen while the review batch is open",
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
        message = f"Cancelled {task_id}; planned hours are now {metadata.get('planned_hours')}"
    else:
        warnings.append(f"task {task_id} was already cancelled; nothing changed")
        message = f"Task {task_id} is already cancelled; the Draft is unchanged"
    return envelope.ok(
        message,
        data=capture.task_data(path, metadata, task_id=task_id),
        warnings=warnings,
    )


# ── assignee confirmation (manager-seeded tasks) ────────────────────────────

_CONFIRMABLE_STATES = ("drafting", "ready")


def _assignee_identity(
    vault: Path, actor_name: str, developer_name: str, env: dict[str, str] | None
) -> draft_commands.Identity:
    """The sender is recognized first; only the assignee may confirm or object."""
    identity = draft_commands.resolve_identity(vault, actor_name, actor_name, env=env)
    if actor_name != developer_name:
        raise Unauthorized(
            "only the assignee can confirm or request a change to this task",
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
            f"task {task_id} is cancelled; nothing can change it",
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "state": "cancelled"},
        )
    if task.get("origin") != "manager-assigned":
        raise TaskError(
            f"task {task_id} was not seeded by a manager, so it needs no assignee confirmation",
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "origin": task.get("origin")},
        )
    confirmation = task.get("assignee_confirmation")
    if not isinstance(confirmation, Mapping):
        raise TaskError(
            f"task {task_id} has no confirmation record",
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id},
        )
    if task.get("state") not in _CONFIRMABLE_STATES:
        raise TaskError(
            f"task {task_id} is {task.get('state')}; it can no longer be confirmed here",
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "state": task.get("state")},
        )
    if str(task.get("assignee")) != developer:
        raise TaskError(
            f"task {task_id} is assigned to another developer",
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "assignee": task.get("assignee")},
        )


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
                f"task {task_id!r} is not in this Draft",
                code="TASK_NOT_FOUND",
                details={"task_id": task_id, "path": str(path)},
            )
        _seeded_guard(task, task_id=task_id, developer=developer_name)
        confirmation = task.get("assignee_confirmation") or {}
        if confirmation.get("state") == "confirmed" and task.get("state") == "ready":
            return {"task": task, "already": True, "missing": [], "became_ready": False}
        missing = intake.missing_fields(task, developer_name)
        if missing:
            intake.refresh_pending(metadata, at=now)
            return {"task": task, "already": False, "missing": missing, "became_ready": False}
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
                f"task {task_id} cannot become ready: dedup is not settled "
                f"({', '.join(blocking)})",
                code="DEDUP_REQUIRED",
                details={"task_id": task_id, "reasons": blocking},
            )
        if task.get("state") == "drafting":
            allowed, why = model.transition_allowed("drafting", "ready", "developer")
            if not allowed:
                raise TaskError(
                    f"task {task_id} cannot become ready: {why}",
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
            f"dry run: would {action.replace('_', ' ')} {task_id}",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": action,
                        "path": str(path),
                        "task_id": task_id,
                        "missing_fields": outcome["missing"],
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
            f"{task_id} still needs {', '.join(outcome['missing'])} before you can confirm it",
            details={
                "task_id": task_id,
                "missing_fields": outcome["missing"],
                "question": capture.question_for(metadata, task_id),
                "next_action": (
                    f"send the missing {outcome['missing'][0]} with `pending answer --value <value> --confirm`"
                ),
                "revision": metadata.get("revision"),
            },
            data=capture.task_data(path, metadata, task_id=task_id),
            warnings=warnings,
        )

    if outcome["already"]:
        warnings.append(f"task {task_id} was already confirmed; nothing changed")
        return envelope.ok(
            f"{task_id} is already confirmed and ready",
            data=capture.task_data(path, metadata, task_id=task_id),
            warnings=warnings,
        )

    if outcome["became_ready"]:
        warnings.extend(
            checkpoint.checkpoint(
                vault, developer=developer_name, sprint=sprint_name, event="task ready"
            )
        )
    return envelope.ok(
        f"{developer_name} confirmed {task_id}; it is {outcome['task'].get('state')}",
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
                f"task {task_id!r} is not in this Draft",
                code="TASK_NOT_FOUND",
                details={"task_id": task_id, "path": str(path)},
            )
        _seeded_guard(task, task_id=task_id, developer=developer_name)
        confirmation = task.get("assignee_confirmation") or {}
        if confirmation.get("state") == "change_requested" and task.get("state") == "drafting":
            return {"task": task, "already": True, "reopened": False}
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
                    f"task {task_id} cannot be reopened: {why}",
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
        return {"task": task, "already": False, "reopened": reopened}

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        outcome = apply(metadata)
        return envelope.ok(
            f"dry run: would request a change to {task_id}",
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
        warnings.append(f"task {task_id} already has a change request; nothing changed")
    return envelope.ok(
        f"recorded the change request on {task_id}; it stays drafting until you confirm",
        data=capture.task_data(
            path, metadata, task_id=task_id, question=capture.question_for(metadata, task_id)
        ),
        warnings=warnings,
    )
