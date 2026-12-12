"""``faults propose``, ``faults pending``, ``faults decide``, ``faults correct``.

The daily report calls ``faults propose`` at 12:00 (no new cron). Proposing is
scheduler- or agent-owned; reading the pending list and deciding or correcting a
proposal is admin-only. The subject of a proposal is excluded from its decision
and its proposal DM, and no command ever posts to a team channel.
"""

from __future__ import annotations

from pathlib import Path

from .. import envelope, faults, feature, language, rbac
from ..errors import TaskError


class NotAuthorized(TaskError):
    code = "NOT_AUTHORIZED"
    reader = "person"


def _caller(actor: str | None) -> str:
    name = rbac.normalize(actor)
    if not name:
        raise NotAuthorized(
            language.failure(
                "برای اجرای `faults` نام کاربری Mattermost شما لازم است",
                "از حساب Mattermost خودتان اجرا کنید یا `--actor` را با نام کاربری بفرستید",
            ),
            details={"actor": None},
        )
    return name


def _admin(actor: str | None, env: dict[str, str] | None) -> str:
    caller = _caller(actor)
    if not rbac.is_admin(caller, env):
        raise NotAuthorized(
            language.failure(
                "پیشنهادهای ایراد فقط برای ادمین است",
                "برای رکورد خودتان `my metrics` را بزنید",
            ),
            details={"actor": caller, "authority": "MM_ADMIN_USERS"},
        )
    return caller


def _scheduler_or_admin(actor: str | None, env: dict[str, str] | None) -> str:
    caller = rbac.normalize(actor) or "scheduler"
    if caller in faults.AGENT_ROLES or rbac.is_admin(caller, env):
        return caller
    raise NotAuthorized(
        language.failure(
            "تشخیص ایراد در اختیار زمان‌بند یا عامل است",
            "فقط گزارش روزانه یا یک ادمین می‌تواند پیشنهاد بسازد",
        ),
        details={"actor": caller, "authority": "scheduler|agent|MM_ADMIN_USERS"},
    )


def propose(
    vault: Path,
    *,
    sprint: str,
    actor: str | None = "scheduler",
    now_value: str | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    caller = _scheduler_or_admin(actor, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    now = faults.parse_moment(now_value)
    result = faults.propose(
        vault,
        sprint=sprint,
        actor=caller,
        now=now,
        env=env,
        dry_run=effective_dry_run,
    )
    warnings = list(state.warnings) + list(result.get("warnings") or [])
    created = result.get("proposals") or []
    expired = result.get("expired") or []
    if effective_dry_run:
        return envelope.ok(
            "اجرای آزمایشی: تشخیص ایراد پیشنهادها را ساخت و چیزی ننوشت",
            code="DRY_RUN",
            dry_run=True,
            details=result,
            data=result,
            warnings=warnings,
        )
    message = (
        f"تشخیص ایراد برای {result['sprint']}: {len(created)} پیشنهاد تازه"
        + (f"، {len(expired)} منقضی" if expired else "")
    )
    return envelope.ok(message, data=result, warnings=warnings)


def pending(
    vault: Path,
    *,
    actor: str | None,
    now_value: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    _admin(actor, env)
    result = faults.pending(vault, now=faults.parse_moment(now_value) if now_value else None)
    return envelope.ok(
        f"{result['count']} پیشنهاد ایراد باز · فقط ادمین، هرگز در کانال تیم",
        data=result,
    )


def decide(
    vault: Path,
    *,
    proposal: str,
    decision: str,
    actor: str | None,
    severity: str | None = None,
    reason_code: str | None = None,
    now_value: str | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    caller = _admin(actor, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    now = faults.parse_moment(now_value)
    result = faults.decide(
        vault,
        proposal_id=proposal,
        decision=decision,
        actor=caller,
        now=now,
        severity=severity,
        reason_code=reason_code,
        dry_run=effective_dry_run,
    )
    warnings = list(state.warnings) + list(result.get("warnings") or [])
    if effective_dry_run:
        return envelope.ok(
            "اجرای آزمایشی: تصمیم ایراد بررسی شد و چیزی نوشته نشد",
            code="DRY_RUN",
            dry_run=True,
            details=result,
            data=result,
            warnings=warnings,
        )
    if decision == "record":
        message = (
            f"ایراد {result.get('severity')} برای {result['proposal_id']} ثبت شد؛ "
            "یک پیام مستقیم بی‌طرف برای توسعه‌دهنده فرستاده شد"
        )
    else:
        message = (
            f"{result['proposal_id']} رد شد؛ دفتر تغییر کرد، پیامی برای توسعه‌دهنده "
            f"فرستاده نشد، دوره خنک‌شدن تا {result.get('cooldown_until_sprint')}"
        )
    return envelope.ok(message, data=result, warnings=warnings)


def correct(
    vault: Path,
    *,
    proposal: str,
    actor: str | None,
    severity: str | None = None,
    retract: bool = False,
    reason_code: str | None = None,
    now_value: str | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    caller = _admin(actor, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    now = faults.parse_moment(now_value)
    result = faults.correct(
        vault,
        proposal_id=proposal,
        actor=caller,
        now=now,
        severity=severity,
        retract=retract,
        reason_code=reason_code,
        dry_run=effective_dry_run,
    )
    warnings = list(state.warnings)
    if result.get("warning"):
        warnings.append(str(result["warning"]))
    if effective_dry_run:
        return envelope.ok(
            "اجرای آزمایشی: اصلاح ایراد بررسی شد و چیزی نوشته نشد",
            code="DRY_RUN",
            dry_run=True,
            details=result,
            data=result,
            warnings=warnings,
        )
    if result.get("state") == "retracted":
        message = f"{result['proposal_id']} پس گرفته شد؛ تاریخچه و تصویر بسته‌شده دست‌نخورده‌اند"
    else:
        message = f"{result['proposal_id']} به شدت {result.get('severity')} اصلاح شد"
    return envelope.ok(message, data=result, warnings=warnings)
