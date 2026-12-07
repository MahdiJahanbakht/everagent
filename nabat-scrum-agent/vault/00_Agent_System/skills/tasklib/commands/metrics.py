"""``my metrics``, ``metrics sync``, and ``metrics show``.

``my metrics`` is the developer's private self-view: only the caller's own
current-sprint counters, the last three sprints, and any recorded faults with
the path to correct them. It never shows another developer, a comparison, a
dismissed proposal, or an open proposal about the caller.

``metrics sync`` replays missing events from Draft audits, review and carry
records, and the notification ledger. It is idempotent: every replay reuses the
deterministic event id and a duplicate is a no-op.

``metrics show`` is the admin-only view #39 builds manager queries on.
"""

from __future__ import annotations

from pathlib import Path

from .. import envelope, feature, metrics, rbac
from ..errors import TaskError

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
    caller = _caller(actor)
    if not rbac.is_admin(caller, env):
        raise NotAuthorized(
            "metrics show is admin-only; use my metrics for your own record",
            details={"actor": caller, "authority": "MM_ADMIN_USERS"},
        )
    data = metrics.admin_view(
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
