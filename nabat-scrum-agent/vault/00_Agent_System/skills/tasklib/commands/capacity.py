"""``capacity compute``, ``capacity declare``, and ``capacity remove``.

The math lives in :mod:`tasklib.capacity`; this module is the thin command layer
that resolves identity and the sprint, loads the calendar and the Draft, and
persists the result under the record lock. It owns no formula.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping

from .. import capacity as engine
from .. import checkpoint, diagnostics, envelope, feature, intake, language, locking, model, rbac
from ..errors import TaskError, UsageError


def _display_date(value: Any) -> str:
    """A team-facing date: Gregorian ISO with the Jalali date in parentheses."""
    try:
        return language.format_date(date.fromisoformat(str(value)))
    except (TypeError, ValueError):
        return str(value)
from . import draft as draft_commands

SKILL = "task-intake"
FORMULA = (
    "hours_per_day * (workdays - ceremony_days) "
    "- declared_off_hours - holiday_hours"
)


# ── Inputs ──────────────────────────────────────────────────────────────────


def _normalise_actor(actor: str | None, developer: str) -> str:
    return rbac.normalize(actor) or rbac.normalize(developer)


def _resolve_sprint(vault: Path, value: str) -> dict[str, Any]:
    """Match a registry sprint by name or number; refuse an unknown or Kanban one."""
    text = str(value or "").strip()
    if not text:
        raise UsageError("--sprint must not be empty", details={"accepted": "Sprint-12 or 12"})
    sprints = draft_commands._registry_sprints(vault) or []
    found: Mapping[str, Any] | None = None
    for sprint in sprints:
        name = str(sprint.get("name") or "")
        number = sprint.get("number")
        if text == name:
            found = sprint
            break
        if text.isdigit() and isinstance(number, int) and not isinstance(number, bool) and int(text) == number:
            found = sprint
            break
    if found is None:
        lowered = text.lower()
        for sprint in sprints:
            if str(sprint.get("name") or "").strip().lower() == lowered:
                found = sprint
                break
    if found is None:
        candidates = [
            {"name": str(sprint.get("name") or ""), "number": sprint.get("number")}
            for sprint in sprints
        ]
        raise engine.CapacityError(
            language.failure(
                f"اسپرینت `{text}` در رجیستری ثبت نشده است و تاریخ و ظرفیت ندارد",
                "نام اسپرینت را از کاندیدها بفرستید یا از مدیر بخواهید آن را ثبت کند",
            ),
            code="SPRINT_NOT_REGISTERED",
            details={"sprint": text, "candidates": candidates},
        )
    name = str(found.get("name") or "")
    try:
        draft_commands._safe_sprint_name(name)
        start = _date(found.get("start_date"), "start_date")
        end = _date(found.get("end_date"), "end_date")
    except (TaskError, engine.CapacityError) as exc:
        raise engine.CapacityError(
            language.failure(
                f"تاریخ‌های اسپرینت `{name}` در رجیستری معتبر نیست",
                "از مدیر بخواهید تاریخ شروع و پایان اسپرینت را اصلاح کند",
            ),
            code="SPRINT_NOT_REGISTERED",
            details={"sprint": name, "reason": "invalid_dates", "error": str(exc)},
        ) from exc
    method = str(found.get("method") or "scrum").strip().lower()
    if method != "scrum":
        raise engine.CapacityError(
            language.failure(
                f"اسپرینت `{name}` از روش `{method}` استفاده می‌کند و جریان تسک فقط "
                "اسپرینت‌های Scrum را برنامه‌ریزی می‌کند",
                "یک اسپرینت Scrum انتخاب کنید یا از مدیر بخواهید روش این اسپرینت را بررسی کند",
            ),
            code="SPRINT_NOT_SCRUM",
            details={"sprint": name, "method": method},
        )
    return {
        "name": name,
        "number": found.get("number"),
        "start_date": start,
        "end_date": end,
        "method": method,
        "origin": str(found.get("origin") or ""),
        "status": str(found.get("status") or ""),
    }


def _date(value: Any, field_name: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise engine.CapacityError(
            language.failure(
                f"{field_name} must be YYYY-MM-DD, got {value!r}",
                "این خطا را به مدیر سیستم بگویید تا تاریخ اسپرینت را در رجیستری اصلاح کند",
                reader="operator",
            ),
            code="INVALID_CONFIG",
            details={"field": field_name, "value": value},
        ) from exc


def _cli_date(
    value: str,
    flag: str,
    *,
    window: tuple[date, date] | None = None,
    code: str | None = None,
) -> date:
    """A date a person typed: ISO, slashed Gregorian, or Jalali, stored as ISO.

    ``window`` is the range this command owns for a year-less month-name date
    (the sprint window for a declared day off). With ``code`` the failure is a
    person-reader declaration refusal and keeps the parser's one Persian
    clarifying question; without it the failure is a malformed fixed clock.
    """
    try:
        return language.parse_date(str(value), window=window)
    except UsageError as exc:
        accepted = ["2026-12-08", "2026/12/08", "1405/09/17", "۱۹ آذر"]
        if code:
            raise engine.CapacityError(
                str(exc),
                code=code,
                details={"value": value, "accepted": accepted},
            ) from exc
        raise UsageError(
            f"{flag} must be a Gregorian or Jalali date, got {value!r}",
            details={"accepted": accepted, "value": value},
        ) from exc



def _inputs(
    vault: Path,
    sprint: Mapping[str, Any],
    metadata: Mapping[str, Any],
    *,
    config_path: str | Path | None,
    timezone_name: str,
    actor: str,
) -> tuple[engine.CapacityConfig, engine.CapacityResult]:
    path = engine.resolve_config_path(vault, config_path)
    config = engine.load_config(path)
    calendar = engine.load_calendar(vault, str(sprint["name"]))
    result = engine.compute_capacity(
        sprint=engine.SprintWindow(
            name=str(sprint["name"]),
            number=sprint.get("number"),
            start_date=sprint["start_date"],
            end_date=sprint["end_date"],
            timezone=timezone_name,
            method=str(sprint.get("method") or "scrum"),
            origin=str(sprint.get("origin") or ""),
        ),
        config=config,
        calendar=calendar,
        declarations=metadata.get("declared_days_off") or [],
        tasks=metadata.get("tasks") or [],
        consent=metadata.get("overload_consent") if isinstance(metadata.get("overload_consent"), Mapping) else None,
        computed_at=model.now_iso(),
        computed_by=actor,
    )
    return config, result


def _warning_messages(result: engine.CapacityResult) -> list[str]:
    return [item["message"] for item in result.warning_details]


def _basis(result: engine.CapacityResult, config: engine.CapacityConfig) -> dict[str, Any]:
    snapshot = result.snapshot
    counts = snapshot["counts"]
    calendar = snapshot["calendar"]
    personal = snapshot["personal_days_off"]
    holiday = calendar["team_holidays"]
    declared_off = sum(min(float(config.hours_per_day), float(item["hours"])) for item in personal)
    holiday_off = sum(min(float(config.hours_per_day), float(item["hours"])) for item in holiday)
    return {
        "workdays": counts["workdays"],
        "ceremony_days": counts["ceremony_days_used"],
        "hours_per_day": config.hours_per_day,
        "estimate_hours_per_day": config.estimate_hours_per_day,
        "declared_off_hours": engine._num(declared_off),
        "holiday_hours": engine._num(holiday_off),
        "formula": FORMULA,
        "snapshot": snapshot,
    }


def _audit(
    metadata: dict[str, Any],
    *,
    actor: str,
    role: str,
    action: str,
    detail: str,
    task_id: str | None = None,
) -> None:
    audit = metadata.get("audit")
    if not isinstance(audit, list):
        audit = []
        metadata["audit"] = audit
    audit.append(
        {
            "seq": len(audit) + 1,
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


def _validate(metadata: Mapping[str, Any], path: Path) -> None:
    report = model.validate_draft(metadata)
    if not report.valid:
        raise TaskError(
            language.failure(
                "این تغییر پیش‌نویس را نامعتبر می‌ساخت و چیزی نوشته نشد",
                "این خطا را به مدیر سیستم بگویید تا پیش‌نویس را بررسی کند",
            ),
            code="DRAFT_INVALID",
            details={"path": str(path), **report.to_data()},
        )


def _capacity_data(path: Path, metadata: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "path": str(path),
        "sprint": metadata.get("sprint"),
        "sprint_number": metadata.get("sprint_number"),
        "developer": metadata.get("developer"),
        "revision": metadata.get("revision"),
        "capacity_status": metadata.get("capacity_status"),
        "capacity": engine.draft_view(metadata),
    }
    data.update(extra)
    return data


# ── compute ─────────────────────────────────────────────────────────────────


def compute(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    actor: str | None = None,
    today: str | None = None,
    timezone_name: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = _normalise_actor(actor, developer_name)
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_ref = _resolve_sprint(vault, sprint)
    path = draft_commands.draft_path(vault, str(sprint_ref["name"]), developer_name)
    metadata, _body = draft_commands.load_draft(path)
    today_value = _cli_date(today, "--today") if today else None
    config_file = engine.resolve_config_path(vault, config_path)
    from .. import configfile
    timezone_name = configfile.sprint_timezone_name(vault, timezone_name, config_file)

    warnings = list(state.warnings)

    if effective_dry_run:
        config, result = _inputs(
            vault,
            sprint_ref,
            metadata,
            config_path=config_path,
            timezone_name=timezone_name,
            actor=actor_name,
        )
        warnings.extend(_warning_messages(result))
        return envelope.ok(
            f"اجرای آزمایشی: ظرفیت {developer_name} · {sprint_ref['name']} برابر "
            f"{result.snapshot['counts']['capacity_hours']}h می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "write_capacity",
                        "path": str(path),
                        "capacity_hours": result.snapshot["counts"]["capacity_hours"],
                        "planned_hours": result.snapshot["planned"]["hours"],
                        "capacity_status": "computed",
                        "next_revision": int(metadata.get("revision") or 0) + 1,
                    }
                ]
            },
            data=_capacity_data(
                path,
                metadata,
                snapshot=result.snapshot,
                plan_version_payload=result.plan_version_payload,
                warning_details=result.warning_details,
                today=today_value.isoformat() if today_value else None,
            ),
            warnings=warnings,
        )

    with locking.lock_for(path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, _body = draft_commands.load_draft(path)
        current = metadata.get("revision")
        if base_revision is not None and base_revision != current:
            raise TaskError(
                language.failure(
                    "پیش‌نویس پس از خواندن شما تغییر کرده است",
                    "آن را دوباره بخوانید و همین درخواست را تکرار کنید",
                ),
                code="STALE_REVISION",
                details={"path": str(path), "base_revision": base_revision, "current_revision": current},
            )
        config, result = _inputs(
            vault,
            sprint_ref,
            metadata,
            config_path=config_path,
            timezone_name=timezone_name,
            actor=actor_name,
        )
        counts = result.snapshot["counts"]
        planned = result.snapshot["planned"]
        metadata["capacity_hours"] = counts["capacity_hours"]
        metadata["capacity_status"] = "computed"
        metadata["capacity_basis"] = _basis(result, config)
        metadata["planned_hours"] = planned["hours"]
        metadata["utilization_pct"] = planned["utilization_pct"]
        _audit(
            metadata,
            actor=actor_name,
            role=identity.actor_role,
            action="capacity.computed",
            detail=(
                f"capacity {counts['capacity_hours']}h; planned {planned['hours']}h; "
                f"utilization {planned['utilization_pct']}; workdays {counts['workdays']}"
            ),
        )
        _finish(metadata, actor=actor_name)
        _validate(metadata, path)
        draft_commands.save_draft(path, metadata)

    diagnostics.log(
        "capacity.computed",
        path=str(path),
        sprint=str(sprint_ref["name"]),
        developer=developer_name,
        capacity=counts["capacity_hours"],
        planned=planned["hours"],
    )
    warnings.extend(_warning_messages(result))
    return envelope.ok(
        f"ظرفیت {developer_name} · {sprint_ref['name']}: {counts['capacity_hours']}h "
        f"({planned['hours']}h برنامه‌ریزی‌شده، بهره‌برداری {planned['utilization_pct']})",
        data=_capacity_data(
            path,
            metadata,
            snapshot=result.snapshot,
            plan_version_payload=result.plan_version_payload,
            warning_details=result.warning_details,
            today=today_value.isoformat() if today_value else None,
        ),
        warnings=warnings,
    )


# ── declare / remove ────────────────────────────────────────────────────────


def _declaration_hours(
    hours: float | str | None,
    *,
    day_hours: float,
) -> tuple[float, bool]:
    """Convert a leave amount to hours off the capacity day.

    A day phrase is converted at the *capacity* day (nine hours by default), not
    the eight-hour estimate day: a half-day of leave is 4.5h off. The boolean
    says a day unit was used, so the caller can explain the 4h/4.5h difference.
    """
    if hours is None:
        return float(day_hours), False
    if isinstance(hours, str) and intake.is_day_estimate(hours):
        try:
            return (
                float(
                    intake.parse_estimate(hours, hours_per_day=day_hours).hours
                ),
                True,
            )
        except intake.EstimateError as error:
            raise engine.CapacityError(
                language.failure(
                    str(error.what_failed),
                    "یک عدد ساعت با گام 0.5 یا یک شکل روز بفرستید",
                ),
                code="INVALID_DECLARATION",
                details={"hours": hours, "accepted": intake.ACCEPTED_HOURS},
            ) from error
    if isinstance(hours, bool) or not isinstance(hours, (int, float, str)):
        raise engine.CapacityError(
            language.failure(
                f"ساعت مرخصی باید عددی بین 0 و {day_hours:g} باشد",
                "یک عدد ساعت یا یک شکل روز بفرستید",
            ),
            code="INVALID_DECLARATION",
            details={"hours": hours},
        )
    try:
        value = float(hours)
    except (TypeError, ValueError) as exc:
        raise engine.CapacityError(
            language.failure(
                f"ساعت مرخصی باید عددی بین 0 و {day_hours:g} باشد",
                "یک عدد ساعت یا یک شکل روز بفرستید",
            ),
            code="INVALID_DECLARATION",
            details={"hours": hours},
        ) from exc
    if value <= 0 or value > day_hours:
        raise engine.CapacityError(
            language.failure(
                f"ساعت مرخصی باید بزرگ‌تر از 0 و حداکثر {day_hours:g} باشد",
                "عدد ساعت را اصلاح کنید",
            ),
            code="INVALID_DECLARATION",
            details={"hours": hours},
        )
    if abs(value / 0.5 - round(value / 0.5)) > 1e-9:
        raise engine.CapacityError(
            language.failure(
                "ساعت مرخصی باید مضربی از 0.5 باشد",
                "عدد ساعت را با گام 0.5 بفرستید",
            ),
            code="INVALID_DECLARATION",
            details={"hours": hours},
        )
    return value, False


def _declaration(
    *,
    hours: float | str | None,
    kind: str | None,
    date_value: date,
    reason: str | None,
    actor: str,
    developer: str,
    day_hours: float = engine.HOURS_PER_DAY,
) -> dict[str, Any]:
    value, _used_day_unit = _declaration_hours(hours, day_hours=day_hours)
    resolved_kind = (kind or ("full" if value >= day_hours else "partial")).strip().lower()
    if resolved_kind not in engine.DECLARATION_KINDS:
        raise UsageError(
            f"--kind must be one of {', '.join(engine.DECLARATION_KINDS)}",
            details={"kind": kind},
        )
    if resolved_kind == "full" and value < day_hours:
        raise engine.CapacityError(
            language.failure(
                f"مرخصی تمام‌روز {day_hours:g} ساعت است",
                "برای ساعت کمتر `--kind partial` را بفرستید",
            ),
            code="INVALID_DECLARATION",
            details={"hours": hours, "kind": resolved_kind},
        )
    if resolved_kind == "partial" and value >= day_hours:
        raise engine.CapacityError(
            language.failure(
                f"مرخصی پاره‌وقت باید کمتر از {day_hours:g} ساعت باشد",
                "برای مرخصی تمام‌روز `--kind` را حذف کنید",
            ),
            code="INVALID_DECLARATION",
            details={"hours": hours, "kind": resolved_kind},
        )
    return {
        "date": date_value.isoformat(),
        "hours": engine._num(value),
        "kind": resolved_kind,
        "reason": (reason or "").strip() or None,
        "source": "self" if rbac.normalize(actor) == rbac.normalize(developer) else "admin",
        "declared_at": model.now_iso(),
        "declared_by": actor,
    }


def _declaration_warnings(
    vault: Path,
    sprint: Mapping[str, Any],
    date_value: date,
    *,
    config_path: str | Path | None,
) -> tuple[list[str], list[dict[str, str]]]:
    config = engine.load_config(engine.resolve_config_path(vault, config_path))
    calendar = engine.load_calendar(vault, str(sprint["name"]))
    workdays = calendar.workdays or config.workdays
    if not (sprint["start_date"] <= date_value < sprint["end_date"]):
        message = f"روز مرخصی {date_value.isoformat()} بیرون از بازه اسپرینت است؛ نادیده گرفته می‌شود"
        return [message], [{"code": "declared_day_outside_window", "message": message}]
    if engine._weekday_name(date_value) not in workdays:
        message = f"روز مرخصی {date_value.isoformat()} در روز کاری نیست؛ نادیده گرفته می‌شود"
        return [message], [{"code": "declared_day_on_non_working_day", "message": message}]
    return [], []


def _leave_day_hint(hours: float, day_hours: float) -> str:
    """Explain why leave converts at the capacity day, not the estimate day."""
    leave = language.fa_digits(engine._num(hours))
    whole = language.fa_digits(engine._num(day_hours))
    return (
        f"{leave} ساعت از روز کاری {whole} ساعته کم شد؛ نیم‌روز کار در برآورد "
        "۴ ساعت است و نیم‌روز مرخصی ۴.۵ ساعت، چون مرخصی از روز ظرفیت کم می‌شود."
    )


def _stale_status(metadata: Mapping[str, Any]) -> str:
    if metadata.get("capacity_hours") is not None or metadata.get("capacity_status") in (
        "computed",
        "stale",
    ):
        return "stale"
    return "pending"


def declare(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    date_value: str,
    actor: str | None = None,
    hours: float | None = None,
    kind: str | None = None,
    reason: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = _normalise_actor(actor, developer_name)
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_ref = _resolve_sprint(vault, sprint)
    declared_date = _cli_date(
        date_value,
        "--date",
        window=(sprint_ref["start_date"], sprint_ref["end_date"]),
        code="INVALID_DECLARATION",
    )
    day_hours = float(
        engine.load_config(engine.resolve_config_path(vault, config_path)).hours_per_day
    )
    leave_hours, used_day_unit = _declaration_hours(hours, day_hours=day_hours)
    entry = _declaration(
        hours=leave_hours,
        kind=kind,
        date_value=declared_date,
        reason=reason,
        actor=actor_name,
        developer=developer_name,
        day_hours=day_hours,
    )
    path = draft_commands.draft_path(vault, str(sprint_ref["name"]), developer_name)
    warnings = list(state.warnings)
    if used_day_unit:
        warnings.append(_leave_day_hint(leave_hours, day_hours))
    warning_messages, warning_details = _declaration_warnings(
        vault, sprint_ref, declared_date, config_path=config_path
    )
    warnings.extend(warning_messages)

    def apply(metadata: dict[str, Any], role: str) -> None:
        declarations = [
            item
            for item in metadata.get("declared_days_off") or []
            if not (isinstance(item, Mapping) and str(item.get("date")) == declared_date.isoformat())
        ]
        declarations.append(entry)
        declarations.sort(key=lambda item: str(item.get("date")))
        metadata["declared_days_off"] = declarations
        metadata["capacity_status"] = _stale_status(metadata)
        _audit(
            metadata,
            actor=actor_name,
            role=role,
            action="capacity.declared",
            detail=(
                f"{entry['date']} {entry['hours']}h {entry['kind']}"
                + (f": {entry['reason']}" if entry.get("reason") else "")
            ),
        )
        _finish(metadata, actor=actor_name)

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        apply(metadata, identity.actor_role)
        _validate(metadata, path)
        return envelope.ok(
            f"اجرای آزمایشی: {entry['hours']}h مرخصی در {_display_date(entry['date'])} برای "
            f"{developer_name} ثبت می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "write_declaration",
                        "path": str(path),
                        "declaration": entry,
                        "capacity_status": metadata.get("capacity_status"),
                        "next_revision": metadata.get("revision"),
                    }
                ],
                "warning_details": warning_details,
            },
            data=_capacity_data(
                path,
                metadata,
                declared_days_off=metadata.get("declared_days_off"),
                warning_details=warning_details,
            ),
            warnings=warnings,
        )

    with locking.lock_for(path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, _body = draft_commands.load_draft(path)
        current = metadata.get("revision")
        if base_revision is not None and base_revision != current:
            raise TaskError(
                language.failure(
                    "پیش‌نویس پس از خواندن شما تغییر کرده است",
                    "آن را دوباره بخوانید و همین درخواست را تکرار کنید",
                ),
                code="STALE_REVISION",
                details={"path": str(path), "base_revision": base_revision, "current_revision": current},
            )
        apply(metadata, identity.actor_role)
        _validate(metadata, path)
        draft_commands.save_draft(path, metadata)

    diagnostics.log(
        "capacity.declared",
        path=str(path),
        date=entry["date"],
        hours=entry["hours"],
        actor=actor_name,
    )
    warnings.extend(
        checkpoint.checkpoint(
            vault,
            developer=developer_name,
            sprint=str(sprint_ref["name"]),
            event="declarations confirmed",
        )
    )
    return envelope.ok(
        f"{entry['hours']}h مرخصی برای {developer_name} در {_display_date(entry['date'])} ثبت شد؛ "
        f"وضعیت ظرفیت اکنون {metadata.get('capacity_status')} است",
        data=_capacity_data(
            path,
            metadata,
            declared_days_off=metadata.get("declared_days_off"),
            warning_details=warning_details,
        ),
        warnings=warnings,
    )


def remove(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    date_value: str,
    actor: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = _normalise_actor(actor, developer_name)
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_ref = _resolve_sprint(vault, sprint)
    declared_date = _cli_date(
        date_value,
        "--date",
        window=(sprint_ref["start_date"], sprint_ref["end_date"]),
        code="INVALID_DECLARATION",
    )
    path = draft_commands.draft_path(vault, str(sprint_ref["name"]), developer_name)
    warnings = list(state.warnings)

    def apply(metadata: dict[str, Any], role: str) -> int:
        declarations = list(metadata.get("declared_days_off") or [])
        remaining = [
            item
            for item in declarations
            if not (isinstance(item, Mapping) and str(item.get("date")) == declared_date.isoformat())
        ]
        removed = len(declarations) - len(remaining)
        metadata["declared_days_off"] = remaining
        if removed:
            metadata["capacity_status"] = _stale_status(metadata)
            _audit(
                metadata,
                actor=actor_name,
                role=role,
                action="capacity.undeclared",
                detail=f"{declared_date.isoformat()} declaration removed",
            )
            _finish(metadata, actor=actor_name)
        return removed

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        removed = apply(metadata, identity.actor_role)
        _validate(metadata, path)
        return envelope.ok(
            f"اجرای آزمایشی: اعلام روز مرخصی {_display_date(declared_date)} حذف می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "remove_declaration" if removed else "no_change",
                        "path": str(path),
                        "date": declared_date.isoformat(),
                        "capacity_status": metadata.get("capacity_status"),
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data=_capacity_data(path, metadata, declared_days_off=metadata.get("declared_days_off")),
            warnings=warnings,
        )

    with locking.lock_for(path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, _body = draft_commands.load_draft(path)
        current = metadata.get("revision")
        if base_revision is not None and base_revision != current:
            raise TaskError(
                language.failure(
                    "پیش‌نویس پس از خواندن شما تغییر کرده است",
                    "آن را دوباره بخوانید و همین درخواست را تکرار کنید",
                ),
                code="STALE_REVISION",
                details={"path": str(path), "base_revision": base_revision, "current_revision": current},
            )
        removed = apply(metadata, identity.actor_role)
        if not removed:
            warnings.append(f"اعلامی برای {declared_date.isoformat()} نیست؛ چیزی تغییر نکرد")
        else:
            _validate(metadata, path)
            draft_commands.save_draft(path, metadata)

    if removed:
        diagnostics.log(
            "capacity.undeclared",
            path=str(path),
            date=declared_date.isoformat(),
            actor=actor_name,
        )
        message = (
            f"اعلام روز مرخصی {_display_date(declared_date)} حذف شد؛ "
            f"وضعیت ظرفیت اکنون {metadata.get('capacity_status')} است"
        )
    else:
        message = f"اعلامی برای {_display_date(declared_date)} نیست؛ پیش‌نویس بدون تغییر است"
    return envelope.ok(
        message,
        data=_capacity_data(path, metadata, declared_days_off=metadata.get("declared_days_off")),
        warnings=warnings,
    )
