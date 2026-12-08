"""``scheduler tick`` and ``scheduler catch-up``.

The command is the cron entry point for the deterministic 00:05 lifecycle tick.
It owns the feature switch, the clock, the envelope, and the catch-up decision;
every step lives in :mod:`tasklib.tick`. It never approves, decides, or writes
Jira itself, and a dry run writes and sends nothing.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .. import envelope, feature, tick
from .. import scheduler as calendar

SKILL = "sprint-lifecycle"
SPRINT_ROOT = "01_Sprints"


def _now(vault: Path, now_value: str | None, config_path: str | None) -> datetime:
    zone = tick.sprint_timezone(vault, config_path)
    return calendar.parse_now(now_value, zone)


def _data(payload: Mapping[str, Any], *, ran: bool, decision: Mapping[str, Any] | None = None) -> dict[str, Any]:
    data = dict(payload)
    data["ran"] = ran
    if decision is not None:
        data["catch_up_decision"] = dict(decision)
    return data


def run(
    vault: Path,
    *,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    registry: str | None = None,
    env: Mapping[str, str] | None = None,
) -> envelope.Envelope:
    """Run one tick; the feature switch gates every write and send."""
    state, effective_dry_run = feature.gate(vault, dry_run)
    source = dict(env) if env is not None else dict(os.environ)
    now = _now(Path(vault), now_value, config_path)
    payload = tick.run(
        Path(vault),
        now=now,
        dry_run=effective_dry_run,
        config_path=config_path,
        env=source,
        registry=registry,
    )
    data = _data(payload, ran=not payload.get("locked"))
    if effective_dry_run:
        return envelope.ok(
            "dry run: the lifecycle tick is planned; nothing was written or sent",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": data},
            data={**data, "mode": state.mode},
        )
    if payload.get("locked"):
        return envelope.ok(
            "lifecycle tick skipped: another scheduler holds the global lock",
            data={**data, "mode": state.mode},
        )
    counts = {
        "transitions": len(data.get("registry", {}).get("transitions") or []),
        "carry_closed": len(data.get("carry_close") or []),
        "migrations": len(
            [
                item
                for item in data.get("migration") or []
                if item.get("status") == "migrated"
            ]
        ),
        "written": sum(
            int((item.get("counts") or {}).get("written") or 0)
            for item in data.get("writer") or []
        ),
        "imported": sum(
            len(item.get("imported") or []) for item in data.get("carry_import") or []
        ),
        "announcements": len(
            [
                item
                for item in data.get("announcements") or []
                if item.get("status") == "sent"
            ]
        ),
        "anomalies": len(data.get("anomalies") or []),
    }
    message = (
        f"lifecycle tick: {counts['transitions']} transition(s), "
        f"{counts['carry_closed']} carry close(s), "
        f"{counts['migrations']} migration(s), {counts['written']} written, "
        f"{counts['imported']} imported, {counts['announcements']} announcement(s), "
        f"{counts['anomalies']} anomaly(ies)"
    )
    return envelope.ok(
        message,
        data={**data, "mode": state.mode, "counts": counts},
        warnings=list(payload.get("warnings") or []),
    )


def catch_up(
    vault: Path,
    *,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    registry: str | None = None,
    reason: str | None = None,
    env: Mapping[str, str] | None = None,
) -> envelope.Envelope:
    """Run one tick only when the last tick is over 25 hours old.

    The startup invocation catches up a missing tick; the 09:00 sweep only
    catches up when a due sprint is still ``planned``. A second call is a
    no-op because the first one records the new ``last_tick_at``.
    """
    state, effective_dry_run = feature.gate(vault, dry_run)
    source = dict(env) if env is not None else dict(os.environ)
    path = Path(vault)
    now = _now(path, now_value, config_path)
    reg = tick.registry_path(path, config_path, registry)
    due, decision = tick.catch_up_decision(
        path,
        now=now,
        registry=reg,
        from_sweep=str(reason or "") == "sweep",
    )
    if not due:
        return envelope.ok(
            f"lifecycle catch-up not needed ({decision.get('reason')})",
            data={
                "ran": False,
                "reason": reason,
                "mode": state.mode,
                "catch_up_decision": decision,
                "state": tick.read_state(path),
            },
        )
    payload = tick.run(
        path,
        now=now,
        dry_run=effective_dry_run,
        config_path=config_path,
        env=source,
        registry=registry,
        catch_up=True,
    )
    data = _data(payload, ran=not payload.get("locked"), decision=decision)
    data["reason"] = reason
    if effective_dry_run:
        return envelope.ok(
            "dry run: the lifecycle catch-up is planned; nothing was written or sent",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": data},
            data={**data, "mode": state.mode},
        )
    if payload.get("locked"):
        return envelope.ok(
            "lifecycle catch-up skipped: another scheduler holds the global lock",
            data={**data, "mode": state.mode},
        )
    return envelope.ok(
        f"lifecycle catch-up ran ({decision.get('reason')})",
        data={**data, "mode": state.mode},
        warnings=list(payload.get("warnings") or []),
    )


def status(vault: Path, *, config_path: str | None = None) -> envelope.Envelope:
    from . import scheduler as scheduler_commands

    state = feature.read(vault)
    stored = tick.read_state(Path(vault))
    now = datetime.now(tick.sprint_timezone(Path(vault), config_path))
    stale = tick.is_stale(stored, now)
    ledger = scheduler_commands.status(Path(vault))
    data = dict(ledger.data)
    data.update(
        {
            "mode": state.mode,
            "source": state.source,
            "path": str(tick.state_path(Path(vault))),
            "stale": stale,
            "tick": stored,
        }
    )
    warnings = list(state.warnings) + list(ledger.warnings)
    return envelope.ok(
        f"lifecycle tick state: {stored.get('last_tick_result') or 'never run'} "
        f"(mode {state.mode}); reminder ledger: {len(data.get('sprints') or [])} sprint(s)",
        data=data,
        warnings=warnings,
    )


__all__ = ("catch_up", "run", "status")
