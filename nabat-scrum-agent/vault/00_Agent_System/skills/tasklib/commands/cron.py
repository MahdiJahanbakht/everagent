"""``cron reconcile`` — make Hermes' managed jobs match ``nabat.schedules``."""

from __future__ import annotations

from pathlib import Path

from .. import configfile, cron, envelope

SKILL = "task-scheduler"


def reconcile(
    vault: Path,
    *,
    config_path: str | None = None,
    dry_run: bool = False,
    model: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    effective = configfile.load_effective(Path(vault), config_path)
    result = cron.reconcile(effective.schedules(), dry_run=dry_run, env=env, model=model)
    warnings = list(effective.warnings)
    data = dict(result, warnings=warnings)
    if dry_run:
        planned = len(result["created"]) + len(result["updated"]) + len(result["removed"])
        return envelope.ok(
            f"dry run: {planned} cron change(s) planned",
            code="DRY_RUN",
            dry_run=True,
            data=data,
            warnings=warnings,
        )
    message = (
        f"cron reconciled: {len(result['created'])} created, "
        f"{len(result['updated'])} updated, {len(result['removed'])} removed, "
        f"{len(result['unchanged'])} unchanged"
    )
    if result.get("model"):
        target = result["model"]
        if result.get("provider"):
            target += f"/{result['provider']}"
        message += f", {len(result.get('pinned', []))} pinned to {target}"
    return envelope.ok(message, data=data, warnings=warnings)
