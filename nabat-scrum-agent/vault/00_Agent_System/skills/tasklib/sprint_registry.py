"""The tasklib-side bridge to the sprint registry owner.

The registry belongs to the sprint-lifecycle skill, which owns its schema,
normalisation, header and locking. This module only asks it questions and, for
one case, writes one field: an active sprint that predates the pinned baseline
gets its baseline recorded on the first capacity computation, so the forward
rule ("a sprint already active when this ships falls back once") does not leave
that sprint unfrozen for the rest of its life.

The import is deliberately lazy: ``sprint_state`` imports ``tasklib`` at module
load, so importing it eagerly from a tasklib module would close the cycle.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Mapping

from . import capacity, configfile

_STATE_DIR = Path(__file__).resolve().parents[1] / "sprint-lifecycle"


def _state() -> Any:
    if str(_STATE_DIR) not in sys.path:
        sys.path.insert(0, str(_STATE_DIR))
    import sprint_state  # noqa: PLC0415 - lazy on purpose, see module docstring

    return sprint_state


def registry_path(vault: Path, config_path: str | Path | None = None) -> Path:
    return configfile.sprint_registry_path(Path(vault), config_path)


def _find(entries: list[Mapping[str, Any]], sprint: str) -> Mapping[str, Any] | None:
    text = str(sprint or "").strip()
    if not text:
        return None
    for entry in entries:
        if str(entry.get("name") or "") == text:
            return entry
    if text.isdigit():
        for entry in entries:
            number = entry.get("number")
            if isinstance(number, int) and not isinstance(number, bool) and number == int(text):
                return entry
    lowered = text.lower()
    for entry in entries:
        if str(entry.get("name") or "").strip().lower() == lowered:
            return entry
    return None


def _configured_baseline(vault: Path, config_path: str | Path | None, actor: str) -> dict[str, Any]:
    path = configfile.resolve(Path(vault), config_path)
    config = capacity.load_config(path)
    return capacity.baseline_block(config, actor=actor)


def capacity_baseline(
    vault: Path,
    sprint: str,
    *,
    config_path: str | Path | None = None,
    actor: str = "system",
    pin_active: bool = True,
) -> dict[str, Any] | None:
    """The sprint's pinned baseline, pinning it first when the sprint is active.

    ``pin_active=False`` makes the call read-only, which is what a dry run
    needs: a preview must not write the recovery pin.

    Returns ``None`` when the registry has no such sprint, when the sprint is
    not active and has no pin (planning computes from live config), or when the
    registry itself is unreadable — capacity already owns the "unregistered"
    refusal, so this helper never turns a read problem into a second one.
    """
    path = registry_path(vault, config_path)
    if not path.is_file():
        return None
    module = _state()
    try:
        with module.lock_for(path):
            data = module.load(path)
            entry = _find(data.get("sprints") or [], sprint)
            if entry is None:
                return None
            block = entry.get("capacity_baseline")
            if isinstance(block, Mapping):
                return dict(block)
            if str(entry.get("status")) != "active" or not pin_active:
                return None
            block = _configured_baseline(vault, config_path, actor)
            entry["capacity_baseline"] = block
            module.save(path, data)
            return dict(block)
    except Exception:  # noqa: BLE001 - a registry problem never blocks a compute
        return None


def config_drift(
    vault: Path,
    *,
    config_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """The active sprint's pinned baseline against live config, if they differ."""
    path = registry_path(vault, config_path)
    if not path.is_file():
        return None
    module = _state()
    try:
        data = module.load(path)
    except Exception:  # noqa: BLE001 - config check reports config, not registry health
        return None
    active = next(
        (entry for entry in data.get("sprints") or [] if str(entry.get("status")) == "active"),
        None,
    )
    if active is None:
        return None
    pinned = capacity.baseline_config(active.get("capacity_baseline"))
    if pinned is None:
        return None
    live = capacity.load_config(configfile.resolve(Path(vault), config_path))
    fields = capacity.baseline_drift(live, pinned)
    if not fields:
        return None
    return {
        "sprint": str(active.get("name") or ""),
        "pinned_at": (active.get("capacity_baseline") or {}).get("pinned_at"),
        "fields": list(fields),
    }
