"""``feature show`` and the admin-only ``feature mode``."""

from __future__ import annotations

from pathlib import Path

from .. import diagnostics, envelope, feature

SKILL = "task-approval"


def show(vault: Path) -> envelope.Envelope:
    state = feature.read(vault)
    return envelope.ok(
        f"feature mode is {state.mode} ({state.source})",
        data=state.to_data(),
        warnings=state.warnings,
    )


def guard(vault: Path, *, sprint: str) -> envelope.Envelope:
    data = feature.guard(vault, sprint)
    owner = data["owner"]
    if owner == "task-flow":
        message = f"{data['sprint_name']} is owned by the new task flow"
    elif owner == "sprint-kickoff":
        message = f"{data['sprint_name']} is owned by the legacy sprint-kickoff path"
    else:
        message = f"{data['sprint_name']} is not owned by either path"
    return envelope.ok(
        message,
        data=data,
        warnings=list(data.get("warnings") or []),
    )


def mode(
    vault: Path,
    *,
    mode: str,
    actor: str,
    reason: str = "",
    cutover_sprint_number: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    previous, plan, warnings = feature.set_mode(
        vault,
        mode=mode,
        actor=actor,
        reason=reason,
        cutover_sprint_number=cutover_sprint_number,
        dry_run=dry_run,
        env=env,
    )
    if dry_run:
        return envelope.ok(
            f"dry run: would set the feature mode to {mode}",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": [plan]},
            data=previous.to_data(),
            warnings=warnings,
        )

    state = feature.read(vault)
    diagnostics.log(
        "feature.mode",
        actor=state.updated_by,
        previous_mode=plan["previous_mode"],
        mode=state.mode,
    )
    return envelope.ok(
        f"feature mode is now {state.mode}",
        data=dict(state.to_data(), previous_mode=plan["previous_mode"]),
        warnings=warnings,
    )
