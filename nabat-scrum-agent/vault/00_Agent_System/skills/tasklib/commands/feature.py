"""``feature show`` and the admin-only ``feature mode``."""

from __future__ import annotations

from pathlib import Path

from .. import diagnostics, envelope, feature

SKILL = "task-approval"


def show(vault: Path) -> envelope.Envelope:
    state = feature.read(vault)
    return envelope.ok(
        f"کلید ویژگی روی {state.mode} است ({state.source})",
        data=state.to_data(),
        warnings=state.warnings,
    )


def guard(vault: Path, *, sprint: str) -> envelope.Envelope:
    data = feature.guard(vault, sprint)
    owner = data["owner"]
    if owner == "task-flow":
        message = f"{data['sprint_name']} در اختیار جریان تسک جدید است"
    elif owner == "sprint-kickoff":
        message = f"{data['sprint_name']} در اختیار مسیر قدیمی sprint-kickoff است"
    else:
        message = f"{data['sprint_name']} در اختیار هیچ‌کدام از دو مسیر نیست"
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
            f"اجرای آزمایشی: کلید ویژگی روی {mode} تنظیم می‌شود",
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
        f"کلید ویژگی اکنون {state.mode} است",
        data=dict(state.to_data(), previous_mode=plan["previous_mode"]),
        warnings=warnings,
    )
