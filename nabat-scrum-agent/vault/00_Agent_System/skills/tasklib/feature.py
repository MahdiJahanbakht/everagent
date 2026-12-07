"""The fail-closed feature switch.

The switch lives at ``01_Sprints/.task-feature.yaml`` and carries
``mode: off | dry_run | live``. Missing, unreadable, or unknown is **off**: a
broken switch never enables a mutation. Mutating commands call
:func:`ensure_enabled` and return ``FEATURE_DISABLED``; the switch itself is
changed only by the admin command ``feature mode``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from . import atomic, locking, manifest as manifest_module, rbac
from .errors import FeatureDisabled, UsageError
from .paths import feature_switch_path

MODES = ("off", "dry_run", "live")
HEADER = "# Task feature switch — written only by the admin command `tasklib feature mode`.\n"
HISTORY_LIMIT = 10


@dataclass(frozen=True)
class FeatureState:
    path: Path
    mode: str = "off"
    source: str = "missing"
    declared_mode: str | None = None
    reason: str | None = None
    exists: bool = False
    updated_at: str | None = None
    updated_by: str | None = None
    cutover_sprint_number: int | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def enabled(self) -> bool:
        return self.mode in ("dry_run", "live")

    def to_data(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "mode": self.mode,
            "source": self.source,
            "declared_mode": self.declared_mode,
            "reason": self.reason,
            "exists": self.exists,
            "updated_at": self.updated_at,
            "updated_by": self.updated_by,
            "cutover_sprint_number": self.cutover_sprint_number,
        }


def read(vault: Path, relative: str | None = None) -> FeatureState:
    relative = relative or manifest_module.api().feature_path()
    path = feature_switch_path(Path(vault), relative)
    if not path.exists():
        return FeatureState(path=path)

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return FeatureState(
            path=path,
            source="unreadable",
            reason=f"cannot read the switch: {exc}",
            exists=True,
            warnings=[f"feature switch is unreadable ({exc}); treating it as off"],
        )
    except yaml.YAMLError as exc:
        return FeatureState(
            path=path,
            source="invalid",
            reason=f"not valid YAML: {exc}",
            exists=True,
            warnings=["feature switch is not valid YAML; treating it as off"],
        )

    if not isinstance(raw, dict):
        return FeatureState(
            path=path,
            source="invalid",
            reason="the switch must be a mapping with a mode",
            exists=True,
            warnings=["feature switch is not a mapping; treating it as off"],
        )

    declared = raw.get("mode")
    common = {
        "path": path,
        "exists": True,
        "updated_at": _text(raw.get("updated_at")),
        "updated_by": _text(raw.get("updated_by")),
        "cutover_sprint_number": _integer(raw.get("cutover_sprint_number")),
    }
    if not isinstance(declared, str) or declared.strip() not in MODES:
        shown = None if declared is None else str(declared)
        return FeatureState(
            declared_mode=shown,
            source="unknown",
            reason=f"unknown mode {shown!r}; expected one of {', '.join(MODES)}",
            warnings=[f"feature switch mode {shown!r} is not recognised; treating it as off"],
            **common,
        )
    return FeatureState(
        mode=declared.strip(), declared_mode=declared.strip(), source="file", **common
    )


def ensure_enabled(vault: Path, relative: str | None = None) -> FeatureState:
    state = read(vault, relative)
    if state.mode not in ("dry_run", "live"):
        raise FeatureDisabled(
            "the task feature switch is off; this command writes nothing until an admin enables it"
            + (f" ({state.reason})" if state.reason else ""),
            details={
                "mode": state.mode,
                "source": state.source,
                "path": str(state.path),
                "declared_mode": state.declared_mode,
                "reason": state.reason,
            },
            warnings=state.warnings,
        )
    return state


def effective_dry_run(requested: bool, state: FeatureState) -> bool:
    """A dry-run switch forces every mutation into dry-run mode."""
    return bool(requested) or state.mode == "dry_run"


def gate(
    vault: Path, requested_dry_run: bool = False, relative: str | None = None
) -> tuple[FeatureState, bool]:
    """The one call a mutating command makes: enforce the switch, honour dry run."""
    state = ensure_enabled(vault, relative)
    return state, effective_dry_run(requested_dry_run, state)


def set_mode(
    vault: Path,
    *,
    mode: str,
    actor: str,
    reason: str = "",
    cutover_sprint_number: int | None = None,
    dry_run: bool = False,
    relative: str | None = None,
    env: dict[str, str] | None = None,
) -> tuple[FeatureState, dict[str, Any], list[str]]:
    """Admin-only switch change; audited inside the switch file.

    Exempt from the fail-closed check on purpose: this command *is* the switch.
    It still honors its own ``--dry-run``, but a ``dry_run`` mode never forces
    this command into dry-run — otherwise an admin could never leave it.
    """
    if mode not in MODES:
        raise UsageError(
            f"--mode must be one of {', '.join(MODES)}, got {mode!r}",
            details={"accepted": list(MODES)},
        )
    normalized_actor = rbac.require_admin(actor, env)

    previous = read(vault, relative)
    warnings = list(previous.warnings)

    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    history = _history(previous)
    document: dict[str, Any] = {
        "schema_version": 1,
        "mode": mode,
        "cutover_sprint_number": cutover_sprint_number,
        "reason": str(reason or ""),
        "updated_by": normalized_actor,
        "updated_at": now,
        "history": history,
    }
    plan = {
        "action": "write",
        "path": str(previous.path),
        "previous_mode": previous.mode,
        "mode": mode,
    }

    if dry_run:
        return previous, plan, warnings

    previous.path.parent.mkdir(parents=True, exist_ok=True)
    with locking.lock_for(previous.path):
        atomic.atomic_write_text(
            previous.path,
            HEADER
            + yaml.safe_dump(
                document, sort_keys=False, allow_unicode=True, default_flow_style=False
            ),
        )

    changed = FeatureState(
        path=previous.path,
        mode=mode,
        source="file",
        declared_mode=mode,
        exists=True,
        updated_at=now,
        updated_by=normalized_actor,
        cutover_sprint_number=cutover_sprint_number,
    )
    return changed, plan, warnings


def _history(previous: FeatureState) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    if previous.exists:
        try:
            raw = yaml.safe_load(previous.path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            raw = {}
        if isinstance(raw, dict) and isinstance(raw.get("history"), list):
            entries = [entry for entry in raw["history"] if isinstance(entry, dict)]
    if previous.exists and previous.declared_mode is not None:
        entries.append(
            {
                "mode": previous.declared_mode,
                "updated_at": previous.updated_at,
                "updated_by": previous.updated_by,
            }
        )
    return entries[-HISTORY_LIMIT:]


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _integer(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
