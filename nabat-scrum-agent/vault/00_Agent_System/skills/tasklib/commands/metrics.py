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

from .. import envelope, feature, metrics, model, rbac, writer
from ..errors import TaskError, UsageError

SKILL_SELF = "task-intake"
SKILL_SYNC = "task-scheduler"
SKILL_ADMIN = "task-approval"


class NotAuthorized(TaskError):
    code = "NOT_AUTHORIZED"


def _caller(actor: str | None) -> str:
    name = rbac.normalize(actor)
    if not name:
        raise NotAuthorized(
            "metrics needs the caller's Mattermost username",
            details={"actor": None},
        )
    return name


def _admin(actor: str | None, env: dict[str, str] | None) -> str:
    caller = _caller(actor)
    if not rbac.is_admin(caller, env):
        raise NotAuthorized(
            "manager metrics are admin-only; use my metrics for your own record",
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
            "my metrics only shows your own record; an admin uses metrics show",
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
        f"Metrics for {caller} · {current.get('sprint') or 'no sprint yet'}: "
        f"{current.get('events', 0)} event(s) this sprint; "
        "this view is private and is never posted to a team channel",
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
            "metrics sync is scheduler-owned; only the scheduler or an admin may run it",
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
            "some metrics events could not be replayed; the audit keeps them for the next run",
            details=result,
            warnings=warnings,
        )
    if effective_dry_run:
        return envelope.ok(
            "dry run: metrics sync planned the missing events and wrote nothing",
            code="DRY_RUN",
            dry_run=True,
            details=result,
            data=result,
            warnings=warnings,
        )
    appended = sum(int(value) for value in result["appended"].values())
    recovered = sum(int(value) for value in result["recovered"].values())
    return envelope.ok(
        f"Metrics sync: {appended} event(s) appended"
        + (f", {recovered} replayed after a failure" if recovered else ""),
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
            "metrics snapshot is scheduler-owned; only the scheduler or an admin may run it",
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
    warnings = list(state.warnings)
    if result.get("reason") == "zero_events":
        return envelope.ok(
            f"{name} has no metrics events, so no snapshot was written",
            data=result,
            warnings=warnings,
        )
    if effective_dry_run:
        return envelope.ok(
            f"dry run: would write the {name} metrics snapshot and wrote nothing",
            code="DRY_RUN",
            dry_run=True,
            details=result,
            data=result,
            warnings=warnings,
        )
    return envelope.ok(
        f"Wrote the immutable {name} metrics snapshot "
        f"({result.get('event_count')} event(s), jira {result.get('jira_read')})",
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
        f"Metrics for {data.get('developer')} · {len(data.get('sprints') or [])} sprint(s)",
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
        f"Sprint metrics for {data.get('sprint')} from the {data.get('source')} "
        f"({len(data.get('developers') or [])} developer(s))",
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
        f"Team metrics for {data.get('sprint')}: "
        f"{ratios.get('utilization_pct') if ratios.get('utilization_pct') is not None else '—'}% "
        f"utilization across {len(data.get('developers') or [])} developer(s)",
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
        f"Daily process metrics for {data.get('sprint')}: "
        f"{len(data.get('exceptions') or [])} crossed exception(s)",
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
            "metrics prune is scheduler-owned; only the scheduler or an admin may run it",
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
            f"dry run: prune would drop {sum(result['removed'].values())} event(s) "
            "and wrote nothing",
            code="DRY_RUN",
            dry_run=True,
            details=result,
            data=result,
            warnings=warnings,
        )
    dropped = sum(result["removed"].values())
    return envelope.ok(
        f"Pruned {dropped} event(s); the current sprint and the last "
        f"{result['retention_sprints']} closed sprints are kept",
        data=result,
        warnings=warnings,
    )
