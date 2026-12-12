"""``adhoc request``: add mid-sprint work and open its ad-hoc review.

A task first created after the sprint is active is ``phase: mid-sprint``; a
self-authored one is ``origin: ad-hoc``. This command is the one developer-facing
path for that work: it classifies the creation, validates the content, computes
fresh capacity, creates the task ``ready``, and opens the per-developer ad-hoc
consent batch in one step. It never approves, never writes Jira, and never
records overload consent on the developer's behalf.

The pure classification lives in :mod:`tasklib.adhoc`; the batch, report, and
consent shape are the review surface in :mod:`tasklib.commands.review`.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Mapping

from .. import adhoc as adhoc_engine
from .. import capacity as capacity_engine
from .. import configfile
from .. import checkpoint, envelope, feature, intake, language, locking, model, rbac
from ..errors import TaskError, Unauthorized, UsageError
from . import capacity as capacity_commands
from . import capture
from . import draft as draft_commands
from . import review as review_commands
from . import task as task_commands

SKILL = "task-intake"


def _supplied(
    *,
    title: str | None,
    cause: str | None,
    proposed_solution: str | None,
    criteria: list[str] | None,
    hours: str | None,
    hours_per_day: float | None = None,
) -> tuple[dict[str, Any], dict[str, intake.FieldValueError]]:
    return task_commands._parse_supplied(
        {
            "title": title,
            "cause": cause,
            "proposed_solution": proposed_solution,
            "acceptance_criteria": criteria,
            "hours_needed": hours,
        },
        hours_per_day=hours_per_day,
    )


def _first_invalid(
    invalid: dict[str, intake.FieldValueError],
) -> tuple[str, intake.FieldValueError]:
    field = next(
        (name for name in intake.FIELD_ORDER if name in invalid),
        next(iter(invalid)),
    )
    return field, invalid[field]


def request(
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
    now_value: str | None = None,
    send: bool = True,
    base_revision: int | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    if not developer_name:
        raise UsageError("--developer must not be empty", details={"developer": developer})
    actor_name = rbac.normalize(actor) or developer_name
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    if actor_name != developer_name:
        raise Unauthorized(
            language.failure(
                "فقط توسعه‌دهنده می‌تواند کار میان‌اسپرینت خودش را اضافه کند",
                "برای کس دیگری، تسک را با `task assign` به‌صورت واگذاری مدیر بسازید "
                "تا از مسیر تأیید بگذرد",
            ),
            details={
                "reason": "not_self",
                "actor": actor_name,
                "developer": developer_name,
            },
        )
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_ref = capacity_commands._resolve_sprint(vault, sprint)
    sprint_name = str(sprint_ref["name"])
    config_file = capacity_engine.resolve_config_path(vault, config_path)
    timezone_name = configfile.sprint_timezone_name(vault, None, config_file)
    from zoneinfo import ZoneInfo

    timezone = ZoneInfo(timezone_name)
    now = review_commands.parse_now(now_value, timezone)
    classification = adhoc_engine.classification(
        now,
        start_date=sprint_ref["start_date"],
        developer=developer_name,
        creator=actor_name,
        status=str(sprint_ref.get("status") or ""),
    )
    if classification.get("sprint_status") in adhoc_engine.COMPLETED_STATUSES:
        raise TaskError(
            language.failure(
                f"اسپرینت `{sprint_name}` در وضعیت `{classification['sprint_status']}` بسته شده است",
                "کار میان‌اسپرینت به اسپرینت بسته اضافه نمی‌شود؛ برای اسپرینت بعد برنامه بگیرید",
            ),
            code="ADHOC_NOT_OPEN",
            details={
                "sprint": sprint_name,
                "developer": developer_name,
                "reason": "sprint_completed",
                "status": classification.get("sprint_status"),
            },
        )
    if not classification["adhoc"]:
        raise TaskError(
            language.failure(
                f"اسپرینت `{sprint_name}` هنوز داخل پنجره دریافت برنامه است "
                f"(تا {language.format_moment(classification['deadline'])})",
                "کار را با `task add` اضافه کنید نه با درخواست موردی",
            ),
            code="ADHOC_NOT_OPEN",
            details={
                "sprint": sprint_name,
                "developer": developer_name,
                "reason": "before_deadline",
                "deadline": classification["deadline"],
                "now": classification["now"],
                "status": classification.get("sprint_status"),
            },
        )

    values, invalid = _supplied(
        title=title,
        cause=cause,
        proposed_solution=proposed_solution,
        criteria=criteria,
        hours=hours,
        hours_per_day=(
            capacity_engine.estimate_hours_per_day(vault, config_path)
            if intake.is_day_estimate(hours)
            else None
        ),
    )
    if invalid:
        field, error = _first_invalid(invalid)
        raise TaskError(
            intake.failure_message(error, task_id=None),
            code=error.code,
            details={
                "field": field,
                "accepted": error.accepted,
                "value": error.value,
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
            },
        )

    sprint_target = draft_commands.SprintRef(
        name=sprint_name,
        number=sprint_ref.get("number")
        if isinstance(sprint_ref.get("number"), int)
        else None,
        registered=True,
    )
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    at = model.now_iso()
    warnings = list(state.warnings)

    def build(metadata: dict[str, Any]) -> str:
        tasks = metadata.get("tasks")
        if not isinstance(tasks, list):
            tasks = []
            metadata["tasks"] = tasks
        task_id = model.next_task_id(developer_name, tasks)
        task = capture.new_task(
            task_id=task_id,
            creator=actor_name,
            assignee=developer_name,
            developer=developer_name,
            at=at,
            title=values.get("title"),
            cause=values.get("cause"),
            proposed_solution=values.get("proposed_solution"),
            acceptance_criteria=values.get("acceptance_criteria"),
            hours_needed=values.get("hours_needed"),
            origin=adhoc_engine.ADHOC_ORIGIN,
            phase=adhoc_engine.MID_SPRINT,
        )
        missing = intake.missing_fields(task, developer_name)
        if missing:
            raise TaskError(
                language.failure(
                    f"تسک `{task_id}` برای ورود به بازبینی موردی کامل نیست",
                    "این فیلدها را کامل کنید: "
                    + "، ".join(f"`{field}`" for field in missing),
                ),
                code="TASK_INCOMPLETE",
                details={
                    "task_id": task_id,
                    "missing_fields": missing,
                    "classification": classification,
                },
            )
        task["state"] = "ready"
        task["updated_at"] = at
        task["updated_by"] = actor_name
        tasks.append(task)
        capture.audit(
            metadata,
            actor=actor_name,
            role="developer",
            action="adhoc.requested",
            task_id=task_id,
            detail="mid-sprint work added; opened the ad-hoc review",
        )
        capture.audit(
            metadata,
            actor=actor_name,
            role="developer",
            action="task.ready",
            task_id=task_id,
            detail="all required fields are present",
        )
        capture.finish(metadata, actor=actor_name, material_change=True)
        return task_id

    def recompute_capacity(metadata: dict[str, Any]) -> None:
        sprint = {
            "name": sprint_name,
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
            actor=actor_name,
        )
        counts = result.snapshot["counts"]
        planned = result.snapshot["planned"]
        metadata["capacity_hours"] = counts["capacity_hours"]
        metadata["capacity_status"] = "computed"
        metadata["capacity_basis"] = capacity_commands._basis(result, config)
        metadata["planned_hours"] = planned["hours"]
        metadata["utilization_pct"] = planned["utilization_pct"]
        warnings.extend(capacity_commands._warning_messages(result))

    if effective_dry_run:
        metadata, _created, build_warnings = capture.load_or_build(
            vault, identity, sprint_target, at=at
        )
        warnings.extend(build_warnings)
        task_id = build(metadata)
        recompute_capacity(metadata)
        opened = review_commands.open_adhoc(
            vault,
            sprint=sprint_name,
            actor=actor_name,
            developer=developer_name,
            task_ids=[task_id],
            now_value=now.isoformat(),
            send=send,
            dry_run=True,
            config_path=config_path,
            env=env,
            require_admin=False,
            preview=copy.deepcopy(metadata),
            allow_paused=True,
        )
        warnings.extend(opened.warnings)
        planned = list(opened.details.get("planned") or [])
        planned.insert(
            0,
            {
                "action": "add_adhoc_task",
                "path": str(path),
                "task_id": task_id,
                "origin": adhoc_engine.ADHOC_ORIGIN,
                "phase": adhoc_engine.MID_SPRINT,
                "classification": classification,
            },
        )
        return envelope.ok(
            f"اجرای آزمایشی: {task_id} اضافه و بازبینی موردی‌اش باز می‌شد · {sprint_name}",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": planned},
            data={
                **opened.data,
                "task_id": task_id,
                "classification": classification,
                "status": "planned",
                "dry_run": True,
            },
            warnings=warnings,
        )

    with locking.lock_for(path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, created, build_warnings = capture.load_or_build(
            vault, identity, sprint_target, at=at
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
        task_id = build(metadata)
        capture.validate_and_save(path, metadata)

    computed = capacity_commands.compute(
        vault,
        sprint=sprint_name,
        developer=developer_name,
        actor=actor_name,
        config_path=config_path,
        env=env,
    )
    warnings.extend(computed.warnings)
    opened = review_commands.open_adhoc(
        vault,
        sprint=sprint_name,
        actor=actor_name,
        developer=developer_name,
        task_ids=[task_id],
        now_value=now.isoformat(),
        send=send,
        dry_run=False,
        config_path=config_path,
        env=env,
        require_admin=False,
        allow_paused=True,
    )
    warnings.extend(opened.warnings)
    stored, _body = draft_commands.load_draft(path)
    data = capture.task_data(
        path,
        stored,
        task_id=task_id,
        extra={
            "task_id": task_id,
            "classification": classification,
            "review": opened.data.get("review"),
            "batch": opened.data.get("batch"),
            "report": opened.data.get("report"),
            "report_sha256": opened.data.get("report_sha256"),
            "sent": opened.data.get("sent"),
            "transport_status": opened.data.get("transport_status"),
            "notice": opened.data.get("notice"),
            "delivery": opened.data.get("delivery"),
            "paused": opened.data.get("paused"),
        },
    )
    if opened.ok:
        warnings.extend(
            checkpoint.checkpoint(
                vault, developer=developer_name, sprint=sprint_name, event="task ready"
            )
        )
        echo = intake.estimate_confirmation(hours, values.get("hours_needed"))
        paused = bool(opened.data.get("paused"))
        if paused:
            message = (
                f"{task_id} به‌عنوان کار میان‌اسپرینت در {sprint_name} ثبت شد؛ "
                "در انتظار تأیید اضافه‌بار شماست و تا آن زمان مدیر نمی‌تواند تصمیم بگیرد. "
                "با `consent overload` تأیید کنید"
            )
        else:
            message = (
                f"{task_id} به‌عنوان کار میان‌اسپرینت به {sprint_name} اضافه شد؛ "
                "بازبینی موردی‌اش باز شد"
            )
        message = "\n".join(
            [f"{echo}؛ {message}" if echo else message]
            + _notice_lines(opened.data, send=send)
        )
        return envelope.ok(
            message,
            data=data,
            warnings=warnings,
        )
    return envelope.failure(
        opened.code or "ADHOC_NOT_OPEN",
        _review_failure_message(
            opened, task_id=task_id, state=stored.get("state")
        ),
        details={**opened.details, "task_id": task_id, "task_created": True},
        data=data,
        warnings=warnings,
    )


def _review_failure_message(
    opened: envelope.Envelope, *, task_id: str, state: object
) -> str:
    """The created-task warning in the reader's own voice (ADR 0004).

    The task is already on disk, so the person must learn that and what to do
    next; an operator or agent diagnostic keeps its English and is framed or
    left plain as its reader requires.
    """
    if opened.reader == "operator":
        return language.failure(
            f"the ad-hoc review did not open after the task was created ({opened.message})",
            "وضعیت تسک را با `task list` بررسی کنید؛ این خطا را به مدیر سیستم بگویید",
            reader="operator",
        )
    if opened.reader == "agent":
        return (
            "the ad-hoc review did not open after the task was created: "
            f"{opened.message}"
        )
    return language.failure(
        f"کار `{task_id}` ساخته شد و در وضعیت `{state}` است",
        "بازبینی موردی باز نشد؛ وضعیت را با `task list` بررسی کنید و اگر لازم است "
        "با مدیر هماهنگ کنید",
    )


def _notice_lines(data: Mapping[str, Any], *, send: bool) -> list[str]:
    """What actually happened: the post time with permalink, then each admin."""
    notice = data.get("notice") if isinstance(data.get("notice"), Mapping) else {}
    lines: list[str] = []
    posted_at = notice.get("posted_at")
    permalink = notice.get("permalink")
    if notice.get("message_id") and posted_at:
        line = f"کانال مدیریت: {language.format_moment(posted_at)}"
        if permalink:
            line += f" · {permalink}"
        lines.append(line)
    elif send:
        lines.append("کانال مدیریت: ارسال نشد؛ هشدار را ببینید")
    else:
        lines.append("کانال مدیریت: با `--no-send` چیزی منتشر نشد")
    delivery = data.get("delivery") if isinstance(data.get("delivery"), Mapping) else {}
    for admin in sorted(delivery):
        state = delivery[admin] if isinstance(delivery[admin], Mapping) else {}
        status = str(state.get("status") or "")
        if status == "sent":
            lines.append(f"- {admin}: ارسال شد")
        elif status == "queued":
            lines.append(
                f"- {admin}: در نوبت {language.format_moment(state.get('due_at'))}"
            )
        elif status == "skipped":
            lines.append(f"- {admin}: ارسال نشد چون خود توسعه‌دهنده است")
        else:
            lines.append(f"- {admin}: ارسال نشد؛ هشدار را ببینید")
    return lines


__all__ = ("request",)
