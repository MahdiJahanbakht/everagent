"""One reader for ``config.yaml``.

Capacity, dedup, writer, and faults each own a block of the same file. They used
to parse it privately, with inconsistent failure semantics: capacity raised,
dedup raised, the writer silently looked unconfigured, and faults silently fell
back to its defaults. A corrupted config must never look like a missing block
when a mutation depends on it, so every reader goes through this module and an
unreadable or malformed document raises ``INVALID_CONFIG``.

A missing file is still not an error: the config is optional and each caller's
documented defaults apply.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import yaml

from .errors import TaskError


class ConfigError(TaskError):
    """``config.yaml`` is unreadable or is not a YAML mapping."""

    code = "INVALID_CONFIG"
    reader = "operator"


def resolve(vault: Path, explicit: str | Path | None = None) -> Path | None:
    """Locate ``config.yaml``; delegates to the capacity path rules."""
    from . import capacity as capacity_engine

    return capacity_engine.resolve_config_path(Path(vault), explicit)


def read_document(path: str | Path) -> dict[str, Any]:
    """Read one known config path; absent is an empty document."""
    location = Path(path)
    if not location.is_file():
        return {}
    try:
        raw = yaml.safe_load(location.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise ConfigError(
            f"cannot read config {location}: {exc}",
            details={"path": str(location)},
        ) from exc
    except yaml.YAMLError as exc:
        raise ConfigError(
            f"config {location} is not valid YAML",
            details={"path": str(location)},
        ) from exc
    if not isinstance(raw, Mapping):
        raise ConfigError(
            f"config {location} must be a mapping",
            details={"path": str(location)},
        )
    return dict(raw)


def load(
    vault: Path, explicit: str | Path | None = None
) -> tuple[Path | None, dict[str, Any]]:
    """Resolve and read the config; ``(None, {})`` when no file exists."""
    path = resolve(vault, explicit)
    if path is None:
        return None, {}
    return path, read_document(path)
