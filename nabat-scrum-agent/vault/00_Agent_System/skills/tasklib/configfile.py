"""One reader for ``config.yaml``.

Capacity, dedup, writer, faults, metrics, the scheduler and the commands all
read the same file through this module, so they cannot disagree about a block,
a type, a default or a failure. :mod:`tasklib.config_schema` owns the declarative
schema; this module owns locating the file, reading it, and turning it into the
fully validated :class:`config_schema.Effective` view.

A missing file is not an error: the config is optional and each knob's
documented default applies. An unreadable or malformed document raises
``INVALID_CONFIG``; a bad key inside ``nabat:`` raises the schema's code with the
key named. A v1 file (top-level blocks) is read for one release with a
deprecation warning, logged to stderr so no command needs to special-case it.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

import yaml

from . import config_schema, diagnostics
from .errors import TaskError

__all__ = (
    "ConfigError",
    "Effective",
    "expand_env",
    "load",
    "load_effective",
    "read_document",
    "read_effective",
    "resolve",
    "sprint_registry_path",
    "sprint_timezone_name",
)


class ConfigError(TaskError):
    """``config.yaml`` is unreadable or is not a YAML mapping."""

    code = "INVALID_CONFIG"
    reader = "operator"


Effective = config_schema.Effective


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


def load(vault: Path, explicit: str | Path | None = None) -> tuple[Path | None, dict[str, Any]]:
    """Resolve and read the raw config; ``(None, {})`` when no file exists."""
    path = resolve(vault, explicit)
    if path is None:
        return None, {}
    return path, read_document(path)


def read_effective(path: str | Path | None) -> Effective:
    """Validate one config path into every effective value."""
    if path is None:
        return config_schema.Effective(
            path=None,
            version=config_schema.CONFIG_VERSION,
            values=config_schema.defaults(),
            sources={entry.path: "default" for entry in config_schema.FIELDS},
            warnings=(),
        )
    document = read_document(path)
    effective = config_schema.validate(document)
    _log_deprecation(path, effective)
    return config_schema.Effective(
        path=Path(path),
        version=effective.version,
        values=effective.values,
        sources=effective.sources,
        warnings=effective.warnings,
        disabled=effective.disabled,
    )


def load_effective(
    vault: Path, explicit: str | Path | None = None
) -> Effective:
    """Resolve and validate the config; defaults when no file exists."""
    return read_effective(resolve(vault, explicit))


def _log_deprecation(path: Path, effective: Effective) -> None:
    for warning in effective.warnings:
        diagnostics.log("config.deprecated", level="warning", path=str(path),
                        warning=warning)


def expand_env(value: str) -> str:
    """Resolve a whole ``${VAR}`` reference the way Hermes expands config."""
    name = config_schema.env_reference(value)
    if not name:
        return value
    return os.environ.get(name, "").strip() or value


def sprint_timezone_name(
    vault: Path,
    requested: str | None = None,
    explicit: str | Path | None = None,
) -> str:
    """The one configured sprint timezone, with the operator override honoured."""
    name = (requested or "").strip()
    if not name:
        name = str(load_effective(vault, explicit).get("sprint.timezone") or "")
        name = expand_env(name)
    if not name:
        name = (os.environ.get("SPRINT_TIMEZONE") or config_schema.DEFAULT_TIMEZONE).strip()
    from zoneinfo import ZoneInfo

    try:
        ZoneInfo(name)
    except Exception as exc:  # noqa: BLE001 - any failure is an invalid zone
        from .errors import UsageError

        raise UsageError(
            f"unknown timezone {name!r}",
            details={"timezone": name, "error": str(exc)},
        ) from exc
    return name


def sprint_registry_path(
    vault: Path,
    explicit: str | Path | None = None,
    override: str | None = None,
) -> Path:
    """The one sprint-registry path; ``SPRINT_REGISTRY`` stays the override."""
    if override:
        return Path(override)
    configured = load_effective(vault, explicit).get("sprint.registry")
    if configured:
        candidate = Path(str(configured))
        return candidate if candidate.is_absolute() else Path(vault) / candidate
    return Path(vault) / "01_Sprints" / "sprint-registry.yaml"
