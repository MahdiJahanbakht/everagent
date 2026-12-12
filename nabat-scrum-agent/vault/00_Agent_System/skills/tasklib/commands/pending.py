"""``pending show`` and ``pending answer``: the one open intake question.

The helper owns the question, the unconfirmed proposal, the failed-attempt
count, parking after two bad answers, and the single re-ask after a 24-hour
expiry. A reply that only proposes a value never reaches the task: it waits in
``pending.proposal`` until the sender confirms it.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .. import checkpoint, dedup, envelope, feature, intake, locking, model, rbac
from .. import capacity as capacity_engine
from ..errors import TaskError
from . import capture
from . import draft as draft_commands


def _no_pending(metadata: Mapping[str, Any], *, why: str, task_id: str | None = None) -> TaskError:
    view = intake.pending_view(metadata)
    details: dict[str, Any] = {
        "reason": why,
        "pending": view,
        "parked_tasks": sorted(intake.parked_task_ids(metadata)),
    }
    if view and view.get("task_id"):
        details["current_task"] = view.get("task_id")
        details["field"] = view.get("field")
    if view and view.get("parked"):
        details["next_action"] = (
            f"وقتی آماده بودید `task edit --task-id {view.get('task_id')} --field "
            f"{view.get('field')} --value <value>` را بفرستید"
        )
    elif task_id:
        details["next_action"] = f"این را بفرستید: `task edit --task-id {task_id} --field <field> --value <value>`"
    else:
        details["next_action"] = "یک تسک را با `task add` شروع کنید"
    return TaskError(
        why,
        code="NO_PENDING",
        details=details,
    )


def show(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    actor: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    metadata, _body = draft_commands.load_draft(path)
    view = intake.pending_view(metadata)
    data: dict[str, Any] = {
        "path": str(path),
        "sprint": metadata.get("sprint"),
        "developer": metadata.get("developer"),
        "revision": metadata.get("revision"),
        "state": metadata.get("state"),
        "derived_state": model.derive_state(metadata.get("tasks") or [])[0],
        "pending": view,
        "questions": intake.draft_missing_fields(metadata),
    }
    if view is None:
        return envelope.ok(
            "پرسش بازی وجود ندارد؛ یک تسک اضافه کنید یا پیش‌نویس را ارسال کنید",
            data=data,
        )
    if view["parked"]:
        message = (
            f"پرسش {view['field']} پس از {view['attempts']} پاسخ نامعتبر متوقف شده است؛ "
            f"وقتی آماده بودید `task edit --task-id {view['task_id']} --field {view['field']} "
            "--value <value>` را بفرستید"
        )
    elif view["expired"]:
        message = (
            f"پرسش {view['field']} هنوز باز است؛ عجله‌ای نیست — "
            f"{view['question']}"
        )
    else:
        message = view["question"] or f"پرسش {view['field']}"
    return envelope.ok(message, data=data)


def answer(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    value: str | None = None,
    confirm: bool = False,
    task_id: str | None = None,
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

    def apply(metadata: dict[str, Any], role: str) -> dict[str, Any]:
        now = model.now_iso()
        pending = metadata.get("pending")
        if not isinstance(pending, dict):
            pending = intake.empty_pending()
            metadata["pending"] = pending

        reasked = False
        if intake.expired(pending, now=datetime.now().astimezone()):
            expired_task = str(pending.get("task_id") or "")
            expired_field = str(pending.get("field") or "")
            if expired_field and not intake.already_reasked(metadata, expired_task, expired_field):
                intake.reask(pending, at=now)
                capture.audit(
                    metadata,
                    actor=actor_name,
                    role=role,
                    action="intake.reasked",
                    task_id=expired_task,
                    detail=f"field={expired_field} re-asked after expiry",
                )
                reasked = True

        if pending.get("action") != "intake_question":
            raise _no_pending(metadata, why="there is no open question to answer")

        target = str(pending.get("task_id") or "")
        if task_id is not None and str(task_id) != target:
            raise _no_pending(
                metadata,
                why=f"the open question is for {target!r}, not {task_id!r}",
                task_id=str(task_id),
            )
        task = intake.find_task(metadata, target)
        if task is None:
            raise TaskError(
                f"the open question points at {target!r}, which is not in this Draft",
                code="TASK_NOT_FOUND",
                details={"task_id": target, "path": str(path)},
            )
        field = str(pending.get("field") or "")
        if field not in intake.FIELD_ORDER:
            raise _no_pending(metadata, why="the open question has no recognized field")

        raw = value
        if raw is None and not confirm:
            # A resume turn: the caller only wants the open question (re-asked
            # once if it expired). Nothing is written unless a re-ask happened.
            if reasked:
                capture.finish(metadata, actor=actor_name, material_change=False)
            return {"outcome": "resume", "task": task, "field": field, "reasked": reasked}

        if raw is None:
            proposal = pending.get("proposal") or {}
            if proposal.get(field) is None:
                raise TaskError(
                    f"there is no proposal for {field!r} to confirm; send a value",
                    code="INVALID_VALUE",
                    details={"field": field, "task_id": target, "question": pending.get("question")},
                )
            raw = intake.proposal_text(field, proposal.get(field))

        hours_per_day = (
            capacity_engine.estimate_hours_per_day(vault)
            if intake.is_day_estimate(raw)
            else None
        )

        if not confirm:
            pending["proposal"][field] = intake.proposal_value(
                field, raw, hours_per_day=hours_per_day
            )
            capture.audit(
                metadata,
                actor=actor_name,
                role=role,
                action="intake.proposal_saved",
                task_id=target,
                detail=f"field={field}",
            )
            capture.finish(metadata, actor=actor_name, material_change=False)
            return {
                "outcome": "proposal",
                "task": task,
                "field": field,
                "value": raw,
                "reasked": reasked,
            }

        try:
            parsed = intake.parse_field(field, raw, hours_per_day=hours_per_day)
        except intake.FieldValueError as error:
            pending["attempts"] = int(pending.get("attempts") or 0) + 1
            pending["proposal"][field] = intake.proposal_value(field, error.value)
            capture.audit(
                metadata,
                actor=actor_name,
                role=role,
                action="intake.attempt_failed",
                task_id=target,
                detail=f"field={field} code={error.code} attempts={pending['attempts']}",
            )
            parked = pending["attempts"] >= intake.MAX_ATTEMPTS
            if parked:
                pending["action"] = None
                pending["question"] = None
                pending["expires_at"] = None
                capture.audit(
                    metadata,
                    actor=actor_name,
                    role=role,
                    action="intake.parked",
                    task_id=target,
                    detail=(
                        f"field={field} after {pending['attempts']} invalid answers; "
                        "the task is kept and no further question is asked"
                    ),
                )
            capture.finish(metadata, actor=actor_name, material_change=False)
            return {
                "outcome": "invalid",
                "task": task,
                "field": field,
                "error": error,
                "attempts": pending["attempts"],
                "parked": parked,
                "reasked": reasked,
            }

        task[field] = parsed  # type: ignore[index]
        task["updated_at"] = now
        task["updated_by"] = actor_name
        pending["proposal"][field] = [] if field == "acceptance_criteria" else None
        capture.audit(
            metadata,
            actor=actor_name,
            role=role,
            action="intake.answered",
            task_id=target,
            detail=f"field={field}",
        )
        became_ready = False
        if (
            task.get("state") == "drafting"
            and not intake.missing_fields(task, developer_name)
            and not intake.awaiting_assignee_confirmation(task)
            and dedup.settled(task)
        ):
            allowed, _why = model.transition_allowed("drafting", "ready", role)
            if allowed:
                task["state"] = "ready"
                task["updated_at"] = now
                task["updated_by"] = actor_name
                became_ready = True
                capture.audit(
                    metadata,
                    actor=actor_name,
                    role=role,
                    action="task.ready",
                    task_id=target,
                    detail="all required fields are present",
                )
        intake.refresh_pending(metadata, at=now)
        capture.finish(metadata, actor=actor_name, material_change=True)
        return {
            "outcome": "answered",
            "task": task,
            "field": field,
            "value": parsed,
            "raw": raw,
            "became_ready": became_ready,
            "reasked": reasked,
        }

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        result = apply(metadata, identity.actor_role)
        return envelope.ok(
            f"اجرای آزمایشی: به پرسش {result.get('field')} پاسخ داده می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": f"answer_{result.get('outcome')}",
                        "path": str(path),
                        "task_id": (metadata.get("pending") or {}).get("task_id"),
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data=capture.task_data(
                path,
                metadata,
                task_id=str(result["task"].get("id")),
                question=capture.question_for(metadata, str(result["task"].get("id"))),
            ),
            warnings=warnings,
        )

    with locking.lock_for(path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, _body = draft_commands.load_draft(path)
        capture.check_base_revision(metadata, path, base_revision)
        result = apply(metadata, identity.actor_role)
        wrote = result["outcome"] != "resume" or result.get("reasked")
        if wrote:
            capture.validate_and_save(path, metadata)

    target = str(result["task"].get("id"))
    question = capture.question_for(metadata, target)
    data = capture.task_data(path, metadata, task_id=target, question=question)

    if result["outcome"] == "resume":
        if result.get("reasked"):
            warnings.append("the question expired; it was re-asked once without blame")
        view = data["pending"]
        message = (
            f"پرسش {result['field']} هنوز باز است؛ عجله‌ای نیست — {intake.QUESTION[result['field']]}"
            if view and view.get("expired") is False
            else f"پرسش {result['field']} هنوز باز است"
        )
        return envelope.ok(message, data=data, warnings=warnings)

    if result["outcome"] == "proposal":
        return envelope.ok(
            f"{result['field']} پیشنهادی شما به‌صورت تأییدنشده ذخیره شد؛ با "
            "`pending answer --confirm` تأییدش کنید یا مقدار اصلاح‌شده بفرستید",
            data=data,
            warnings=warnings,
        )

    if result["outcome"] == "invalid":
        error: intake.FieldValueError = result["error"]
        details = {
            "task_id": target,
            "field": result["field"],
            "code": error.code,
            "accepted": error.accepted,
            "value": error.value,
            "attempts": result["attempts"],
            "parked": result["parked"],
            "question": question,
            "pending": data["pending"],
            "revision": metadata.get("revision"),
        }
        if result["parked"]:
            details["next_action"] = (
                f"وقتی آماده بودید `task edit --task-id {target} --field {result['field']} "
                "--value <value>` را بفرستید"
            )
        else:
            details["next_action"] = "دوباره پاسخ را همراه `--confirm` بفرستید"
        message = intake.failure_message(error, task_id=target)
        if result["parked"]:
            message = (
                f"{message} تسک همچنان ذخیره مانده است؛ تا وقتی آن را ویرایش نکنید "
                f"درباره {result['field']} نمی‌پرسَم."
            )
        return envelope.failure(
            error.code, message, details=details, data=data, warnings=warnings
        )

    if result.get("reasked"):
        warnings.append("the question expired; it was re-asked once without blame")
    if result["became_ready"]:
        warnings.extend(
            checkpoint.checkpoint(
                vault, developer=developer_name, sprint=sprint_name, event="task ready"
            )
        )
        message = f"{result['field']} ذخیره شد؛ {target} آماده است"
    else:
        message = f"{result['field']} روی {target} ذخیره شد"
    echo = intake.estimate_confirmation(result.get("raw"), result.get("value"))
    if echo:
        message = f"{echo}؛ {message}"
        if question:
            message += f"؛ بعدی: {question['question']}"
    return envelope.ok(
        message,
        data=capture.task_data(path, metadata, task_id=target, question=question),
        warnings=warnings,
    )
