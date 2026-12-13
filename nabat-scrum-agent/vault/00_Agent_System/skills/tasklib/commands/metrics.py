"""``my metrics``, ``metrics sync``, and the manager read surface.

``my metrics`` is the developer's private self-view: only the caller's own
current-sprint counters, the last three sprints, and any recorded faults with
the path to correct them. It never shows another developer, a comparison, a
dismissed proposal, or an open proposal about the caller.

``metrics snapshot`` writes the immutable close snapshot once. ``metrics user``,
``metrics sprint``, ``metrics team``, and ``metrics daily`` are the admin-only
manager queries and report renders; ``metrics show`` is the historical alias of
``metrics user``. Ratios are computed when rendering, never stored.

``metrics sync`` replays missing events from Draft audits, review and carry
records, and the notification ledger. It is idempotent: every replay reuses the
deterministic event id and a duplicate is a no-op.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .. import envelope, feature, language, metrics, model, rbac, writer
from ..errors import TaskError, UsageError
from ..transports import mattermost

SKILL_SELF = "task-intake"
SKILL_SYNC = "task-scheduler"
SKILL_ADMIN = "task-approval"


class NotAuthorized(TaskError):
    code = "NOT_AUTHORIZED"
    reader = "person"


def _caller(actor: str | None) -> str:
    name = rbac.normalize(actor)
    if not name:
        raise NotAuthorized(
            language.failure(
                "برای اجرای `metrics` نام کاربری Mattermost شما لازم است",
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
                "نمای مدیریتی متریک‌ها فقط برای ادمین است",
                "برای رکورد خودتان `my metrics` را بزنید",
            ),
            details={"actor": caller, "authority": "MM_ADMIN_USERS"},
        )
    return caller


def _now_value(value: str | None) -> datetime:
    if value:
        try:
            moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError as exc:
            raise UsageError(
                "the --now value is not an ISO date-time",
                details={"now": value},
            ) from exc
        return moment
    return datetime.fromisoformat(model.now_iso())


def my_metrics(
    vault: Path,
    *,
    actor: str | None,
    developer: str | None = None,
    last: int = 3,
    include_events: bool = False,
    sprint: str | None = None,
) -> envelope.Envelope:
    caller = _caller(actor)
    target = rbac.normalize(developer) or caller
    if target != caller:
        raise NotAuthorized(
            language.failure(
                "`my metrics` فقط رکورد خودتان را نشان می‌دهد",
                "برای دیدن رکورد دیگری از `metrics show` استفاده کنید",
            ),
            details={"actor": caller, "requested": target},
        )
    data = metrics.self_view(
        vault,
        developer=caller,
        last=max(0, int(last)),
        include_events=include_events,
        sprint=metrics.resolve_sprint(vault, sprint) if sprint else None,
    )
    current = data.get("current") or {}
    return envelope.ok(
        f"متریک‌های {caller} · {current.get('sprint') or 'هنوز اسپرینتی نیست'}: "
        f"{current.get('events', 0)} رویداد در این اسپرینت؛ "
        "این نما خصوصی است و هرگز در کانال تیم منتشر نمی‌شود",
        data=data,
    )


def sync(
    vault: Path,
    *,
    actor: str | None = "scheduler",
    sprint: str | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    caller = rbac.normalize(actor) or "scheduler"
    if caller not in ("scheduler", "system") and not rbac.is_admin(caller, env):
        raise NotAuthorized(
            language.failure(
                "همگام‌سازی متریک در اختیار زمان‌بند است",
                "این فرمان را فقط زمان‌بند یا یک ادمین می‌تواند اجرا کند",
            ),
            details={"actor": caller, "authority": "scheduler|MM_ADMIN_USERS"},
        )
    state, effective_dry_run = feature.gate(vault, dry_run)
    result = metrics.sync(
        vault,
        sprint=metrics.resolve_sprint(vault, sprint) if sprint else None,
        dry_run=effective_dry_run,
    )
    warnings = list(state.warnings)
    if result["failures"]:
        return envelope.failure(
            "METRICS_SYNC_FAILED",
            language.failure(
                "some metrics events could not be replayed; the audit keeps them for the next run",
                "اجرای بعدی دوباره تلاش می‌کند؛ اگر تکرار شد به مدیر سیستم بگویید",
                reader="operator",
            ),
            details=result,
            warnings=warnings,
        )
    if effective_dry_run:
        return envelope.ok(
            "اجرای آزمایشی: همگام‌سازی متریک رویدادهای گم‌شده را برنامه‌ریزی کرد و چیزی ننوشت",
            code="DRY_RUN",
            dry_run=True,
            details=result,
            data=result,
            warnings=warnings,
        )
    appended = sum(int(value) for value in result["appended"].values())
    recovered = sum(int(value) for value in result["recovered"].values())
    return envelope.ok(
        f"همگام‌سازی متریک: {appended} رویداد افزوده شد"
        + (f"، {recovered} پس از خطا بازپخش شد" if recovered else ""),
        data=result,
        warnings=warnings,
    )


def show(
    vault: Path,
    *,
    actor: str | None,
    user: str,
    sprint: str | None = None,
    last: int = 3,
    include_events: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """Historical alias of ``metrics user``."""
    return user_query(
        vault,
        actor=actor,
        user=user,
        sprint=sprint,
        last=last,
        include_events=include_events,
        env=env,
    )


def snapshot(
    vault: Path,
    *,
    actor: str | None = "scheduler",
    sprint: str,
    now_value: str | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """Write one immutable close snapshot; scheduler-owned (admins may rehearse)."""
    caller = rbac.normalize(actor) or "scheduler"
    if caller not in ("scheduler", "system") and not rbac.is_admin(caller, env):
        raise NotAuthorized(
            language.failure(
                "نوشتن تصویر متریک در اختیار زمان‌بند است",
                "این فرمان را فقط زمان‌بند یا یک ادمین می‌تواند اجرا کند",
            ),
            details={"actor": caller, "authority": "scheduler|MM_ADMIN_USERS"},
        )
    state, effective_dry_run = feature.gate(vault, dry_run)
    name = metrics.resolve_sprint(vault, sprint) or str(sprint)
    moment = _now_value(now_value)
    transport = writer.transport_for(env)
    result = metrics.write_snapshot(
        vault,
        sprint=name,
        now=moment.isoformat(),
        transport=transport,
        dry_run=effective_dry_run,
    )
    warnings = list(state.warnings) + list(result.get("warnings") or [])
    if result.get("reason") == "zero_events":
        return envelope.ok(
            f"{name} رویداد متریکی ندارد، بنابراین تصویری نوشته نشد",
            data=result,
            warnings=warnings,
        )
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: تصویر متریک {name} نوشته می‌شد و چیزی نوشته نشد",
            code="DRY_RUN",
            dry_run=True,
            details=result,
            data=result,
            warnings=warnings,
        )
    return envelope.ok(
        f"تصویر تغییرناپذیر متریک {name} نوشته شد "
        f"({result.get('event_count')} رویداد، jira {result.get('jira_read')}، "
        f"gitlab {result.get('gitlab_read')})",
        data=result,
        warnings=warnings,
    )


def user_query(
    vault: Path,
    *,
    actor: str | None,
    user: str,
    sprint: str | None = None,
    last: int = 3,
    include_events: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """Admin-only per-developer view, snapshot first and log as fallback."""
    caller = _admin(actor, env)
    data = metrics.manager_user_view(
        vault,
        user=user,
        sprint=metrics.resolve_sprint(vault, sprint) if sprint else None,
        last=max(0, int(last)),
        include_events=include_events,
    )
    return envelope.ok(
        f"متریک‌های {data.get('developer')} · {len(data.get('sprints') or [])} اسپرینت",
        data=data,
    )


def sprint(
    vault: Path,
    *,
    actor: str | None,
    sprint: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """Admin-only team view of one sprint, snapshot first and log as fallback."""
    _admin(actor, env)
    data = metrics.team_view(vault, sprint=sprint)
    return envelope.ok(
        f"متریک‌های اسپرینت {data.get('sprint')} از {data.get('source')} "
        f"({len(data.get('developers') or [])} توسعه‌دهنده)",
        data=data,
    )


def team(
    vault: Path,
    *,
    actor: str | None,
    sprint: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """Admin-only team totals and the per-developer rows behind them."""
    _admin(actor, env)
    data = metrics.team_view(vault, sprint=sprint)
    ratios = data.get("team_ratios") or {}
    return envelope.ok(
        f"متریک‌های تیم برای {data.get('sprint')}: "
        f"{ratios.get('utilization_pct') if ratios.get('utilization_pct') is not None else '—'}% "
        f"بهره‌برداری در {len(data.get('developers') or [])} توسعه‌دهنده",
        data=data,
    )


def daily(
    vault: Path,
    *,
    actor: str | None,
    sprint: str | None = None,
    now_value: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """Admin-only daily-report section: totals, 48h deltas, crossed rows only."""
    _admin(actor, env)
    data = metrics.daily_section(
        vault, sprint=sprint, now=_now_value(now_value)
    )
    return envelope.ok(
        f"متریک‌های فرایند روزانه برای {data.get('sprint')}: "
        f"{len(data.get('exceptions') or [])} استثنای عبورکرده",
        data=data,
    )


def prune(
    vault: Path,
    *,
    actor: str | None = "scheduler",
    now_value: str | None = None,
    apply: bool = False,
    dry_run: bool = False,
    retention: int | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """Retention housekeeping: keep the current plus the last N closed sprints.

    Without ``--apply`` (or with ``--dry-run``) the command reports what would
    be dropped and writes nothing. Snapshots and the fault ledger are never in
    scope.
    """
    caller = rbac.normalize(actor) or "scheduler"
    if caller not in ("scheduler", "system") and not rbac.is_admin(caller, env):
        raise NotAuthorized(
            language.failure(
                "پاک‌سازی متریک در اختیار زمان‌بند است",
                "این فرمان را فقط زمان‌بند یا یک ادمین می‌تواند اجرا کند",
            ),
            details={"actor": caller, "authority": "scheduler|MM_ADMIN_USERS"},
        )
    state, effective_dry_run = feature.gate(vault, dry_run or not apply)
    moment = _now_value(now_value)
    result = metrics.prune(
        vault,
        now=moment.isoformat(),
        apply=not effective_dry_run,
        retention=retention,
    )
    warnings = list(state.warnings)
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: پاک‌سازی {sum(result['removed'].values())} رویداد را حذف می‌کرد "
            "و چیزی ننوشت",
            code="DRY_RUN",
            dry_run=True,
            details=result,
            data=result,
            warnings=warnings,
        )
    dropped = sum(result["removed"].values())
    return envelope.ok(
        f"{dropped} رویداد پاک شد؛ اسپرینت جاری و "
        f"{result['retention_sprints']} اسپرینت بستهٔ آخر نگه داشته می‌شوند",
        data=result,
        warnings=warnings,
    )


def digest(
    vault: Path,
    *,
    actor: str | None = "scheduler",
    sprint: str | None = None,
    now_value: str | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """Publish the town-square totals digest at the configured hour; loud, ledgered, no fallback.

    The team renderer receives totals only. A missing or unreachable team
    channel is a failure envelope with a ledger row, an admin DM and a retry on
    the next run; the management channel is never substituted.
    """
    caller = rbac.normalize(actor) or "scheduler"
    if caller not in ("scheduler", "system") and not rbac.is_admin(caller, env):
        raise NotAuthorized(
            language.failure(
                "ارسال خلاصه تیمی در اختیار زمان‌بند است",
                "این فرمان را فقط زمان‌بند یا یک ادمین می‌تواند اجرا کند",
            ),
            details={"actor": caller, "authority": "scheduler|MM_ADMIN_USERS"},
        )
    state, effective_dry_run = feature.gate(vault, dry_run)
    moment = _now_value(now_value)
    transport = mattermost.transport_for(dict(env) if env is not None else None)
    result = metrics.deliver_team_digest(
        vault,
        sprint=metrics.resolve_sprint(vault, sprint) if sprint else None,
        now=moment,
        transport=transport,
        env=dict(env) if env is not None else None,
        dry_run=effective_dry_run,
    )
    warnings = list(state.warnings)
    status = result.get("status")
    if status == "failed":
        return envelope.failure(
            "TEAM_CHANNEL_UNAVAILABLE",
            language.failure(
                f"the team digest could not be posted: {result.get('error')}",
                "عضویت ربات در کانال تیم و مقدار `MM_TEAM_CHANNEL` را بررسی کنید؛ "
                "ارسال بعدی دوباره تلاش می‌کند",
                reader="operator",
            ),
            details=result,
            warnings=warnings,
        )
    if status == "planned":
        return envelope.ok(
            "اجرای آزمایشی: خلاصه تیمی آماده شد و چیزی ارسال نشد",
            code="DRY_RUN",
            dry_run=True,
            details=result,
            data=result,
            warnings=warnings,
        )
    if status == "skipped":
        return envelope.ok(
            "خلاصه تیمی ارسال نشد",
            details={"reason": result.get("reason"), "sprint": result.get("sprint")},
            data=result,
            warnings=warnings,
        )
    if status == "already_sent":
        return envelope.ok(
            "خلاصه تیمی امروز پیش‌تر در کانال تیم منتشر شده است",
            details={"reason": "already_sent", "sprint": result.get("sprint")},
            data=result,
            warnings=warnings,
        )
    action = "بازپخش شد" if status == "adopted" else "منتشر شد"
    return envelope.ok(
        f"خلاصه تیمی اسپرینت {result.get('sprint')} در کانال تیم {action}",
        data=result,
        warnings=warnings,
    )
