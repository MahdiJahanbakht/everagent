"""``config check`` — validate the one schema and print every effective value."""

from __future__ import annotations

from pathlib import Path

from .. import config_schema, configfile, envelope, sprint_registry

SKILL = "task-approval"


def check(
    vault: Path,
    *,
    config_path: str | None = None,
    as_json: bool = False,
) -> envelope.Envelope:
    path = configfile.resolve(Path(vault), config_path)
    effective = configfile.read_effective(path)
    data = effective.as_data()
    data["path"] = str(path) if path is not None else None
    data["timezone"] = configfile.expand_env(str(effective.get("sprint.timezone") or ""))
    data["json"] = bool(as_json)
    if as_json:
        document = configfile.read_document(path) if path is not None else {}
        data["document"] = {
            "config_version": document.get("config_version"),
            "nabat": document.get("nabat") or {},
        }
    warnings = list(effective.warnings)
    drift = sprint_registry.config_drift(Path(vault), config_path=config_path)
    data["capacity_drift"] = drift
    if drift:
        names = "، ".join(f"`{key}`" for key in drift["fields"])
        warnings.append(
            f"تنظیم ظرفیت ({names}) با مبنای اسپرینت فعال {drift['sprint']} تفاوت دارد؛ "
            "تغییر از اسپرینت بعدی اعمال می‌شود و ظرفیت این اسپرینت تغییر نمی‌کند"
        )
    message = (
        f"config is valid: {len(config_schema.FIELDS)} keys, "
        f"{len(config_schema.SCHEDULE_DEFAULTS)} cron jobs"
    )
    return envelope.ok(message, data=data, warnings=warnings)
