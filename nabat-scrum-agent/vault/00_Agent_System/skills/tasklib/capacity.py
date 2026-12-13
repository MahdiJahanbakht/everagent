"""Deterministic capacity and calendar math for one developer and one sprint.

This module keeps the calculator pure: it takes a sprint window, the
configured calendar, a developer's declarations, and their tasks, and returns a
capacity snapshot plus the material ``plan_version_payload`` that the review
flow will hash. Small loaders for ``config.yaml`` and a sprint's
``planning/calendar.yaml`` live at the top; the command layer handles the Draft
and every write.

The artifact contract is decision ticket #6 (capacity and calendar model). The
shape table, the per-date rule, the aggregate names, and the plan-version
payload here are its executable form.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import yaml

from . import config_schema, language
from .errors import TaskError

SCHEMA_VERSION = 1

# ── Fixed v1 defaults (config.yaml → nabat.capacity) ────────────────────────
# The values live in the one schema; these names stay for callers that import
# them. hours_per_day is a knob now (1–24), not a fixed 9.

DEFAULT_WORKDAYS = config_schema.DEFAULT_WORKDAYS
HOURS_PER_DAY = config_schema.DEFAULT_HOURS_PER_DAY
ESTIMATE_HOURS_PER_DAY = config_schema.DEFAULT_ESTIMATE_HOURS_PER_DAY
DEFAULT_CEREMONY_DAYS = config_schema.DEFAULT_CEREMONY_DAYS
TASK_HOURS_STEP = config_schema.DEFAULT_TASK_HOURS_STEP
UTILIZATION_DECIMALS = config_schema.DEFAULT_UTILIZATION_DECIMALS
DEFAULT_TIMEZONE = config_schema.DEFAULT_TIMEZONE

WEEKDAYS = config_schema.WEEKDAYS
FULL_WEEKDAY_NAMES = config_schema.FULL_WEEKDAY_NAMES

CALENDAR_RELATIVE = "01_Sprints/{sprint}/planning/calendar.yaml"
CONFIG_RELATIVE = "config.yaml"

DECLARATION_KINDS = ("full", "partial")


class CapacityError(TaskError):
    """A capacity rule violation carrying a manifest-shaped code.

    The class serves mixed audiences (operator config errors and person
    declarations), so the reader of the raised code comes from its manifest
    entry; this declaration marks the class itself, as every concrete class
    must.
    """

    reader = "operator"

    def __init__(
        self,
        message: str,
        *,
        code: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


def _operator(problem: str) -> str:
    """Frame an exact English operator diagnostic for the person who saw it."""
    return language.failure(
        problem,
        "این خطا را به مدیر سیستم بگویید تا مقدار را در `config.yaml` یا تقویم اسپرینت اصلاح کند",
        reader="operator",
    )


# ── Inputs ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CapacityConfig:
    """The ``capacity`` block of ``config.yaml``; absent keys use v1 defaults."""

    workdays: tuple[str, ...] = DEFAULT_WORKDAYS
    hours_per_day: float = HOURS_PER_DAY
    estimate_hours_per_day: float = ESTIMATE_HOURS_PER_DAY
    ceremony_days: int = DEFAULT_CEREMONY_DAYS
    task_hours_step: float = TASK_HOURS_STEP
    utilization_decimals: int = UTILIZATION_DECIMALS


@dataclass(frozen=True)
class SprintWindow:
    name: str
    number: int | None
    start_date: date
    end_date: date
    timezone: str = DEFAULT_TIMEZONE
    method: str = "scrum"
    origin: str = ""


@dataclass(frozen=True)
class CalendarInput:
    """One sprint's optional overrides, already read from ``calendar.yaml``."""

    workdays: tuple[str, ...] | None = None
    ceremony_days: int | None = None
    team_holidays: Sequence[Mapping[str, Any]] = ()
    source: str = "config-defaults"


@dataclass
class CapacityResult:
    snapshot: dict[str, Any]
    plan_version_payload: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    warning_details: list[dict[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    status: str = "computed"

    @property
    def capacity_hours(self) -> float:
        return self.snapshot["counts"]["capacity_hours"]

    @property
    def planned_hours(self) -> float:
        return self.snapshot["planned"]["hours"]


class _WarningLog:
    """Machine codes for the contract plus human messages for the envelope."""

    def __init__(self) -> None:
        self.codes: list[str] = []
        self.details: list[dict[str, str]] = []

    def add(self, code: str, message: str) -> None:
        self.codes.append(code)
        self.details.append({"code": code, "message": message})



# ── Parsing helpers ─────────────────────────────────────────────────────────


def parse_workdays(value: Any) -> tuple[str, ...]:
    """Normalise a workweek to lowercase three-letter weekday names.

    The workweek is defined by names, never numbers: ``sat`` through ``fri``.
    An empty list is invalid — a zero-workday sprint comes from its dates.
    """
    if not isinstance(value, (list, tuple)) or not value:
        raise CapacityError(
            _operator("capacity.workdays must be a non-empty list of weekday names"),
            code="INVALID_WORKWEEK",
            details={"accepted": list(WEEKDAYS), "value": value},
        )
    names: list[str] = []
    for item in value:
        raw = str(item).strip().lower()
        name = FULL_WEEKDAY_NAMES.get(raw, raw)
        if name not in WEEKDAYS:
            raise CapacityError(
                _operator(f"{item!r} is not a weekday name"),
                code="INVALID_WORKWEEK",
                details={"accepted": list(WEEKDAYS), "value": item},
            )
        if name not in names:
            names.append(name)
    return tuple(names)


def parse_date(value: Any, *, code: str, field_name: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        if code == "INVALID_DECLARATION":
            message = language.failure(
                f"تاریخ `{field_name}` باید به شکل `YYYY-MM-DD` باشد",
                "تاریخ روز مرخصی را اصلاح کنید و دوباره بفرستید",
            )
        else:
            message = _operator(f"{field_name} must be YYYY-MM-DD, got {value!r}")
        raise CapacityError(
            message,
            code=code,
            details={"field": field_name, "value": value},
        ) from exc


def _hours(value: Any, *, code: str, field_name: str, maximum: float = HOURS_PER_DAY) -> float:
    person = code == "INVALID_DECLARATION"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        message = (
            language.failure(
                f"ساعت `{field_name}` باید عددی بین 0 و {maximum:g} باشد",
                "یک عدد درست در این بازه بفرستید",
            )
            if person
            else _operator(f"{field_name} must be a number between 0 and {maximum:g}")
        )
        raise CapacityError(
            message,
            code=code,
            details={"field": field_name, "value": value},
        )
    number = float(value)
    if number <= 0 or number > maximum:
        message = (
            language.failure(
                f"ساعت `{field_name}` باید بزرگ‌تر از 0 و حداکثر {maximum:g} باشد",
                "عدد ساعت روز مرخصی را اصلاح کنید",
            )
            if person
            else _operator(f"{field_name} must be greater than 0 and at most {maximum:g}")
        )
        raise CapacityError(
            message,
            code=code,
            details={"field": field_name, "value": value, "maximum": maximum},
        )
    return number


def _round_step(value: float, step: float = TASK_HOURS_STEP) -> float:
    if step <= 0:
        return round(float(value), 3)
    return round(round(float(value) / step) * step, 6)


def _num(value: float) -> int | float:
    """Render a whole hour total as an int and a half hour as a float."""
    number = _round_step(float(value))
    if float(number).is_integer():
        return int(number)
    return number


# ── Config and per-sprint calendar I/O ──────────────────────────────────────


def resolve_config_path(vault: Path, explicit: str | Path | None = None) -> Path | None:
    """Find ``config.yaml``: explicit, env, beside the vault, then the container."""
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise CapacityError(
                _operator(f"capacity config {path} does not exist"),
                code="INVALID_CONFIG",
                details={"path": str(path)},
            )
        return path
    candidates: list[Path] = []
    configured = os.environ.get("TASK_CONFIG") or os.environ.get("CONFIG_PATH")
    if configured:
        candidates.append(Path(configured).expanduser())
    candidates.append(Path(vault).parent / CONFIG_RELATIVE)
    candidates.append(Path("/app") / CONFIG_RELATIVE)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def load_config(path: Path | None) -> CapacityConfig:
    """Read the ``nabat.capacity`` block; an absent block or file means defaults."""
    if path is None:
        return CapacityConfig()
    from . import configfile

    return config_from_effective(configfile.read_effective(path))


def config_from_effective(effective: Any) -> CapacityConfig:
    """Build the typed capacity view from the one validated config reader."""
    return CapacityConfig(
        workdays=tuple(effective.get("capacity.workdays")),
        hours_per_day=float(effective.get("capacity.hours_per_day")),
        estimate_hours_per_day=float(effective.get("capacity.estimate_hours_per_day")),
        ceremony_days=int(effective.get("capacity.ceremony_days")),
        task_hours_step=float(effective.get("capacity.task_hours_step")),
        utilization_decimals=int(effective.get("capacity.utilization_decimals")),
    )


def estimate_hours_per_day(vault: Path, config_path: str | Path | None = None) -> float:
    """The configured estimate day, read only when a phrase names a day unit."""
    return load_config(resolve_config_path(Path(vault), config_path)).estimate_hours_per_day


def config_from_mapping(block: Any) -> CapacityConfig:
    """Read a bare ``capacity:`` mapping (tests and legacy callers)."""
    defaults = CapacityConfig()
    if block is None:
        return defaults
    if not isinstance(block, Mapping):
        raise CapacityError(
            _operator("capacity must be a mapping"),
            code="INVALID_CONFIG",
            details={"accepted": ["workdays", "hours_per_day", "ceremony_days"]},
        )
    workdays = defaults.workdays
    if "workdays" in block and block.get("workdays") is not None:
        workdays = parse_workdays(block.get("workdays"))

    hours = block.get("hours_per_day", defaults.hours_per_day)
    if isinstance(hours, bool) or not isinstance(hours, (int, float)):
        raise CapacityError(
            _operator("capacity.hours_per_day must be a number between 1 and 24"),
            code="INVALID_HOURS_PER_DAY",
            details={"value": hours},
        )
    if not 1 <= float(hours) <= 24:
        raise CapacityError(
            _operator("capacity.hours_per_day must be between 1 and 24"),
            code="INVALID_HOURS_PER_DAY",
            details={"value": hours},
        )

    estimate = block.get("estimate_hours_per_day", defaults.estimate_hours_per_day)
    if isinstance(estimate, bool) or not isinstance(estimate, (int, float)):
        raise CapacityError(
            _operator("capacity.estimate_hours_per_day must be a positive multiple of 0.5"),
            code="INVALID_ESTIMATE_HOURS_PER_DAY",
            details={"value": estimate},
        )
    if float(estimate) <= 0 or abs(round(float(estimate) * 2) - float(estimate) * 2) > 1e-9:
        raise CapacityError(
            _operator("capacity.estimate_hours_per_day must be a positive multiple of 0.5"),
            code="INVALID_ESTIMATE_HOURS_PER_DAY",
            details={"value": estimate},
        )
    if float(estimate) > float(hours):
        raise CapacityError(
            _operator("capacity.estimate_hours_per_day must be at most capacity.hours_per_day"),
            code="INVALID_ESTIMATE_HOURS_PER_DAY",
            details={"value": estimate, "hours_per_day": hours},
        )

    ceremony = block.get("ceremony_days", defaults.ceremony_days)
    if isinstance(ceremony, bool) or not isinstance(ceremony, int) or ceremony < 0:
        raise CapacityError(
            _operator("capacity.ceremony_days must be a non-negative integer"),
            code="INVALID_CONFIG",
            details={"value": ceremony},
        )

    step = block.get("task_hours_step", defaults.task_hours_step)
    if isinstance(step, bool) or not isinstance(step, (int, float)) or float(step) <= 0:
        raise CapacityError(
            _operator("capacity.task_hours_step must be a positive number"),
            code="INVALID_CONFIG",
            details={"value": step},
        )

    decimals = block.get("utilization_decimals", defaults.utilization_decimals)
    if isinstance(decimals, bool) or not isinstance(decimals, int) or decimals < 0:
        raise CapacityError(
            _operator("capacity.utilization_decimals must be a non-negative integer"),
            code="INVALID_CONFIG",
            details={"value": decimals},
        )

    return CapacityConfig(
        workdays=workdays,
        hours_per_day=float(hours),
        estimate_hours_per_day=float(estimate),
        ceremony_days=ceremony,
        task_hours_step=float(step),
        utilization_decimals=decimals,
    )


# ── Sprint baseline (D8 story 19) ──────────────────────────────────────────
#
# The capacity family is a ``next sprint`` reload class. The registry pins the
# values in force when a sprint becomes active; the active sprint computes from
# that pin, and a differing config warns and applies at the next sprint start.
# Display-only decimals are not pinned because they cannot change capacity.

BASELINE_FIELDS = (
    "workdays",
    "hours_per_day",
    "ceremony_days",
    "task_hours_step",
    "estimate_hours_per_day",
)


def baseline_block(
    config: CapacityConfig,
    *,
    actor: str,
    at: str | None = None,
) -> dict[str, Any]:
    """The registry record for one sprint's frozen capacity baseline."""
    moment = at or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    return {
        "pinned_at": moment,
        "pinned_by": str(actor or "system"),
        "workdays": list(config.workdays),
        "hours_per_day": config.hours_per_day,
        "ceremony_days": config.ceremony_days,
        "task_hours_step": config.task_hours_step,
        "estimate_hours_per_day": config.estimate_hours_per_day,
    }


def baseline_config(block: Mapping[str, Any] | None) -> CapacityConfig | None:
    """Read a pinned baseline; ``None`` when it is absent or malformed.

    A malformed pin is treated as absent so the owner can recover by pinning
    again; it never silently becomes a different, partly-default baseline.
    """
    if not isinstance(block, Mapping):
        return None
    if any(key not in block for key in BASELINE_FIELDS):
        return None
    try:
        return config_from_mapping({key: block[key] for key in BASELINE_FIELDS})
    except TaskError:
        return None


def baseline_drift(
    config: CapacityConfig,
    pinned: CapacityConfig | None,
) -> tuple[str, ...]:
    """The pinned fields whose live config differs, in declaration order."""
    if pinned is None:
        return ()
    differing: list[str] = []
    for key in BASELINE_FIELDS:
        live = tuple(config.workdays) if key == "workdays" else getattr(config, key)
        frozen = tuple(pinned.workdays) if key == "workdays" else getattr(pinned, key)
        if live != frozen:
            differing.append(key)
    return tuple(differing)


def calendar_path(vault: Path, sprint_name: str) -> Path:
    return Path(vault) / CALENDAR_RELATIVE.format(sprint=sprint_name)


def load_calendar(vault: Path, sprint_name: str) -> CalendarInput:
    """Read an optional ``planning/calendar.yaml`` for one sprint."""
    path = calendar_path(vault, sprint_name)
    if not path.is_file():
        return CalendarInput()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise CapacityError(
            _operator(f"cannot read {path}: {exc}"),
            code="INVALID_CALENDAR",
            details={"path": str(path)},
        ) from exc
    except yaml.YAMLError as exc:
        raise CapacityError(
            _operator(f"{path} is not valid YAML: {exc}"),
            code="INVALID_CALENDAR",
            details={"path": str(path)},
        ) from exc
    if not isinstance(raw, Mapping):
        raise CapacityError(
            _operator(f"{path} must be a mapping"),
            code="INVALID_CALENDAR",
            details={"path": str(path)},
        )
    schema = raw.get("schema_version")
    if schema is not None and schema != SCHEMA_VERSION:
        raise CapacityError(
            _operator(f"{path} declares schema_version {schema!r}, expected {SCHEMA_VERSION}"),
            code="INVALID_CALENDAR",
            details={"path": str(path), "schema_version": schema},
        )

    workdays = None
    if raw.get("workdays") is not None:
        workdays = parse_workdays(raw.get("workdays"))

    ceremony_days = None
    if raw.get("ceremony_days") is not None:
        value = raw.get("ceremony_days")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise CapacityError(
                _operator("calendar.ceremony_days must be a non-negative integer"),
                code="INVALID_CALENDAR",
                details={"path": str(path), "value": value},
            )
        ceremony_days = value

    holidays = raw.get("team_holidays") or []
    if not isinstance(holidays, list) or any(
        not isinstance(entry, Mapping) for entry in holidays
    ):
        raise CapacityError(
            _operator("calendar.team_holidays must be a list of mappings"),
            code="INVALID_CALENDAR",
            details={"path": str(path)},
        )

    return CalendarInput(
        workdays=workdays,
        ceremony_days=ceremony_days,
        team_holidays=tuple(holidays),
        source="planning/calendar.yaml",
    )


# ── The calculator ──────────────────────────────────────────────────────────


def _team_holidays(
    entries: Iterable[Mapping[str, Any]],
    *,
    workday_names: Sequence[str],
    start: date,
    end: date,
    warnings: _WarningLog,
    day_hours: float = HOURS_PER_DAY,
) -> tuple[dict[date, float], list[dict[str, Any]]]:
    applied: dict[date, float] = {}
    audit: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise CapacityError(
                _operator("each team holiday must be a mapping with a date"),
                code="INVALID_CALENDAR",
                details={"value": entry},
            )
        holiday = parse_date(entry.get("date"), code="INVALID_CALENDAR", field_name="team_holidays.date")
        hours = _hours(
            entry.get("hours", day_hours),
            code="INVALID_CALENDAR",
            field_name="team_holidays.hours",
            maximum=day_hours,
        )
        if not (start <= holiday <= end) or _weekday_name(holiday) not in workday_names:
            warnings.add(
                "team_holiday_on_non_working_day",
                f"تعطیلی تیمی {holiday.isoformat()} بیرون از بازه اسپرینت یا در روز غیرکاری است؛ نادیده گرفته شد",
            )
            continue
        applied[holiday] = min(day_hours, applied.get(holiday, 0.0) + hours)
        audit.append(
            {
                "date": holiday.isoformat(),
                "hours": _num(hours),
                "name": str(entry.get("reason") or entry.get("name") or "").strip() or None,
            }
        )
    audit.sort(key=lambda item: item["date"])
    return applied, audit


def team_off_totals(
    entries: Iterable[Mapping[str, Any]],
    *,
    hours_per_day: float,
    start: date | None = None,
    end: date | None = None,
    workdays: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Declared team-off hours and days, clipped exactly like the calculator.

    One date is summed once and capped at a full day, so a duplicate entry can
    never deduct twice. An entry outside the window or on a non-working day is
    not part of this sprint's declared team off, matching ``_team_holidays``.
    """
    day_hours = float(hours_per_day)
    buckets: dict[date, float] = {}
    if day_hours <= 0:
        return {"hours": 0, "days": 0, "dates": []}
    for entry in entries or []:
        if not isinstance(entry, Mapping):
            continue
        day = parse_date(entry.get("date"), code="INVALID_CALENDAR", field_name="team_holidays.date")
        if start is not None and end is not None and not (start <= day <= end):
            continue
        if workdays is not None and _weekday_name(day) not in workdays:
            continue
        raw = entry.get("hours", day_hours)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or float(raw) <= 0:
            continue
        buckets[day] = min(day_hours, buckets.get(day, 0.0) + float(raw))
    total = sum(buckets.values())
    return {
        "hours": _num(total),
        "days": _num(round(total / day_hours, 2)),
        "dates": [day.isoformat() for day in sorted(buckets)],
    }


def _declarations(
    entries: Iterable[Mapping[str, Any]],
    *,
    workday_names: Sequence[str],
    start: date,
    end: date,
    warnings: _WarningLog,
    day_hours: float = HOURS_PER_DAY,
) -> tuple[dict[date, float], list[dict[str, Any]]]:
    applied: dict[date, float] = {}
    seen: set[date] = set()
    personal: list[dict[str, Any]] = []
    for entry in entries or []:
        if not isinstance(entry, Mapping):
            raise CapacityError(
                "هر روز مرخصی اعلام‌شده باید تاریخ و ساعت داشته باشد",
                code="INVALID_DECLARATION",
                details={"value": entry},
            )
        declared = parse_date(
            entry.get("date"), code="INVALID_DECLARATION", field_name="declared_days_off.date"
        )
        hours = _hours(
            entry.get("hours", day_hours),
            code="INVALID_DECLARATION",
            field_name="declared_days_off.hours",
            maximum=day_hours,
        )
        if not (start <= declared <= end):
            warnings.add(
                "declared_day_outside_window",
                f"روز مرخصی {declared.isoformat()} بیرون از بازه اسپرینت است؛ نادیده گرفته شد",
            )
            continue
        if _weekday_name(declared) not in workday_names:
            warnings.add(
                "declared_day_on_non_working_day",
                f"روز مرخصی {declared.isoformat()} در روز کاری نیست؛ نادیده گرفته شد",
            )
            continue
        if declared in seen:
            warnings.add(
                "duplicate_declaration",
                f"بیش از یک اعلام روز مرخصی برای {declared.isoformat()} هست؛ ساعت‌ها با هم جمع و محدود شدند",
            )
        seen.add(declared)
        applied[declared] = applied.get(declared, 0.0) + hours
        personal.append({"date": declared.isoformat(), "hours": _num(hours)})
    personal.sort(key=lambda item: item["date"])
    return applied, personal


def _weekday_name(value: date) -> str:
    return WEEKDAYS[value.weekday()]


def _iter_dates(start: date, end: date) -> Iterable[date]:
    """Every calendar day in the sprint, both ends included."""
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def _planned(tasks: Iterable[Mapping[str, Any]]) -> tuple[int, float]:
    count = 0
    hours = 0.0
    for task in tasks or []:
        if not isinstance(task, Mapping):
            continue
        if task.get("state") == "cancelled":
            continue
        count += 1
        value = task.get("hours_needed")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if value > 0:
            hours += float(value)
    return count, hours


def compute_capacity(
    *,
    sprint: SprintWindow,
    config: CapacityConfig | None = None,
    calendar: CalendarInput | None = None,
    declarations: Sequence[Mapping[str, Any]] = (),
    tasks: Sequence[Mapping[str, Any]] = (),
    consent: Mapping[str, Any] | None = None,
    computed_at: str | None = None,
    computed_by: str = "agent",
) -> CapacityResult:
    """Compute one developer's capacity snapshot and plan-version payload."""
    config = config or CapacityConfig()
    calendar = calendar or CalendarInput()

    if not 1 <= float(config.hours_per_day) <= 24:
        raise CapacityError(
            _operator("capacity.hours_per_day must be between 1 and 24"),
            code="INVALID_HOURS_PER_DAY",
            details={"value": config.hours_per_day},
        )
    estimate_day = float(config.estimate_hours_per_day)
    if (
        estimate_day <= 0
        or abs(round(estimate_day * 2) - estimate_day * 2) > 1e-9
        or estimate_day > float(config.hours_per_day)
    ):
        raise CapacityError(
            _operator(
            "capacity.estimate_hours_per_day must be a positive 0.5 multiple no "
            "greater than hours_per_day"
        ),
            code="INVALID_ESTIMATE_HOURS_PER_DAY",
            details={
                "value": config.estimate_hours_per_day,
                "hours_per_day": config.hours_per_day,
            },
        )
    if config.ceremony_days < 0:
        raise CapacityError(
            _operator("capacity.ceremony_days must be a non-negative integer"),
            code="INVALID_CONFIG",
            details={"value": config.ceremony_days},
        )

    workday_names = calendar.workdays or config.workdays
    ceremony_days = (
        calendar.ceremony_days if calendar.ceremony_days is not None else config.ceremony_days
    )
    start, end = sprint.start_date, sprint.end_date
    warnings = _WarningLog()

    workdays = [day for day in _iter_dates(start, end) if _weekday_name(day) in workday_names]
    holiday_hours, holiday_audit = _team_holidays(
        calendar.team_holidays,
        workday_names=workday_names,
        start=start,
        end=end,
        warnings=warnings,
        day_hours=float(config.hours_per_day),
    )
    personal_hours, personal_audit = _declarations(
        declarations,
        workday_names=workday_names,
        start=start,
        end=end,
        warnings=warnings,
        day_hours=float(config.hours_per_day),
    )

    ceremony_dates = [
        day for day in workdays if holiday_hours.get(day, 0.0) <= 0
    ][:ceremony_days]
    if ceremony_days and (
        len(ceremony_dates) >= len(workdays) or len(ceremony_dates) < ceremony_days
    ):
        warnings.add(
            "ceremony_exceeds_workdays",
            f"اسپرینت {len(workdays)} روز کاری دارد اما {ceremony_days} "
            "روز مراسم رزرو شده است؛ ظرفیتی برای تحویل پیش از مراسم نمی‌ماند",
        )

    ceremony_set = set(ceremony_dates)
    gross = len(workdays) * float(config.hours_per_day)
    capacity = 0.0
    full_off_days = 0
    partial_off_hours = 0.0
    per_day: list[dict[str, Any]] = []
    for day in workdays:
        holiday = holiday_hours.get(day, 0.0)
        personal = personal_hours.get(day, 0.0)
        day_hours = float(config.hours_per_day)
        off = min(day_hours, holiday + personal)
        ceremony = day_hours if day in ceremony_set else 0.0
        available = max(0.0, day_hours - off - ceremony)
        capacity += available
        if off >= day_hours:
            full_off_days += 1
        elif off > 0:
            partial_off_hours += off
        per_day.append(
            {
                "date": day.isoformat(),
                "workday": True,
                "off_hours": _num(off),
                "ceremony_hours": _num(ceremony),
                "available_hours": _num(available),
            }
        )

    capacity = _round_step(capacity, config.task_hours_step)
    blocked = _round_step(gross - capacity, config.task_hours_step)
    task_count, planned = _planned(tasks)
    planned = _round_step(planned, config.task_hours_step)
    headroom = _round_step(capacity - planned, config.task_hours_step)
    gap = _round_step(max(0.0, planned - capacity), config.task_hours_step)
    overload = planned > capacity
    utilization = (
        round(planned / capacity * 100, config.utilization_decimals)
        if capacity > 0
        else None
    )

    if capacity <= 0:
        warnings.add(
            "zero_capacity",
            "ظرفیت اسپرینت پس از تعطیلی‌ها و زمان مراسم صفر است",
        )
    if capacity <= 0 and planned > 0:
        warnings.add(
            "capacity_zero_with_tasks",
            "تسک برنامه‌ریزی‌شده دارد اما ظرفیت صفر است؛ تأیید اضافه‌بار این را حل نمی‌کند",
        )

    consent = _normalise_consent(consent)
    computed_at = computed_at or datetime.now().astimezone().replace(microsecond=0).isoformat()

    counts = {
        "workdays": len(workdays),
        "gross_hours": _num(gross),
        "full_off_days": full_off_days,
        "partial_off_hours": _num(partial_off_hours),
        "ceremony_days_used": len(ceremony_dates),
        "blocked_hours": _num(blocked),
        "capacity_hours": _num(capacity),
    }
    planned_block = {
        "task_count": task_count,
        "hours": _num(planned),
        "headroom_hours": _num(headroom),
        "utilization_pct": utilization,
        "overload": overload,
        "gap_hours": _num(gap),
    }
    calendar_block = {
        "source": calendar.source,
        "workdays": list(workday_names),
        "hours_per_day": _num(config.hours_per_day),
        "estimate_hours_per_day": _num(config.estimate_hours_per_day),
        "ceremony_days": ceremony_days,
        "ceremony_dates": [day.isoformat() for day in ceremony_dates],
        "team_holidays": holiday_audit,
    }
    sprint_block = {
        "name": sprint.name,
        "number": sprint.number,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "timezone": sprint.timezone,
        "method": sprint.method,
        "origin": sprint.origin,
    }

    snapshot = {
        "schema_version": SCHEMA_VERSION,
        "sprint": sprint_block,
        "calendar": calendar_block,
        "personal_days_off": personal_audit,
        "counts": counts,
        "planned": planned_block,
        "overload_consent": consent,
        "computed_at": computed_at,
        "computed_by": computed_by,
        "per_day": per_day,
    }

    payload = plan_payload_from_snapshot(snapshot)

    return CapacityResult(
        snapshot=snapshot,
        plan_version_payload=payload,
        warnings=warnings.codes,
        warning_details=warnings.details,
        errors=[],
        status="computed",
    )


def plan_payload_from_snapshot(
    snapshot: Mapping[str, Any], *, planned_hours: float | None = None
) -> dict[str, Any]:
    """The material capacity payload the plan version hashes.

    The stored snapshot is the source of truth; ``computed_at/by``, ``per_day``
    and the consent record are presentation or workflow fields and never enter
    the payload. ``planned_hours`` lets a batch hash only its own tasks: the
    capacity hours and calendar stay the same, while the planned total and the
    overload decision describe the passed tasks.
    """
    sprint = snapshot.get("sprint") if isinstance(snapshot.get("sprint"), Mapping) else {}
    calendar = snapshot.get("calendar") if isinstance(snapshot.get("calendar"), Mapping) else {}
    counts = snapshot.get("counts") if isinstance(snapshot.get("counts"), Mapping) else {}
    planned = snapshot.get("planned") if isinstance(snapshot.get("planned"), Mapping) else {}
    personal = snapshot.get("personal_days_off") or []
    holidays = calendar.get("team_holidays") or []

    if planned_hours is None:
        planned_total = planned.get("hours")
        overload_required = planned.get("overload")
        gap_hours = planned.get("gap_hours")
    else:
        planned_total = _num(planned_hours)
        capacity_hours = counts.get("capacity_hours")
        if isinstance(capacity_hours, (int, float)) and not isinstance(capacity_hours, bool):
            overload_required = float(planned_hours) > float(capacity_hours)
            gap_hours = _num(max(0.0, float(planned_hours) - float(capacity_hours)))
        else:
            overload_required = None
            gap_hours = 0

    return {
        "sprint": {
            "name": sprint.get("name"),
            "number": sprint.get("number"),
            "start_date": sprint.get("start_date"),
            "end_date": sprint.get("end_date"),
            "timezone": sprint.get("timezone"),
            "method": sprint.get("method"),
        },
        "calendar": {
            "workdays": list(calendar.get("workdays") or []),
            "hours_per_day": calendar.get("hours_per_day"),
            "ceremony_days": calendar.get("ceremony_days"),
            "ceremony_dates": list(calendar.get("ceremony_dates") or []),
            "team_holidays": [
                {"date": item.get("date"), "hours": item.get("hours")}
                for item in holidays
                if isinstance(item, Mapping)
            ],
        },
        "personal_days_off": [
            {"date": item.get("date"), "hours": item.get("hours")}
            for item in personal
            if isinstance(item, Mapping)
        ],
        "capacity": {
            "workdays": counts.get("workdays"),
            "gross_hours": counts.get("gross_hours"),
            "blocked_hours": counts.get("blocked_hours"),
            "capacity_hours": counts.get("capacity_hours"),
        },
        "planned_hours": planned_total,
        "overload": {"required": overload_required, "gap_hours": gap_hours},
    }


def _normalise_consent(value: Mapping[str, Any] | None) -> dict[str, Any]:
    source = value if isinstance(value, Mapping) else {}
    gap = source.get("gap_hours") or 0
    try:
        gap_hours = _num(float(gap))
    except (TypeError, ValueError):
        gap_hours = 0
    return {
        "consented": bool(source.get("consented") is True),
        "consented_by": source.get("consented_by"),
        "consented_at": source.get("consented_at"),
        "gap_hours": gap_hours,
        "plan_version": source.get("plan_version"),
        "note": source.get("note"),
    }


def _basis_snapshot(metadata: Mapping[str, Any]) -> Mapping[str, Any]:
    basis = metadata.get("capacity_basis")
    snapshot = basis.get("snapshot") if isinstance(basis, Mapping) else None
    return snapshot if isinstance(snapshot, Mapping) else {}


def draft_view(metadata: Mapping[str, Any]) -> dict[str, Any] | None:
    """The capacity block ``draft show`` renders when a snapshot exists."""
    status = metadata.get("capacity_status")
    capacity_hours = metadata.get("capacity_hours")
    if status not in ("computed", "stale") or capacity_hours is None:
        return None
    planned = metadata.get("planned_hours")
    planned_hours = float(planned) if isinstance(planned, (int, float)) else 0.0
    capacity_value = float(capacity_hours)
    headroom = _round_step(capacity_value - planned_hours)
    overload = planned_hours > capacity_value
    calendar = _basis_snapshot(metadata).get("calendar")
    ceremony_dates = list(calendar.get("ceremony_dates") or []) if isinstance(calendar, Mapping) else []
    return {
        "status": status,
        "capacity_hours": _num(capacity_value),
        "planned_hours": _num(planned_hours),
        "utilization_pct": metadata.get("utilization_pct"),
        "headroom_hours": _num(headroom),
        "overload": overload,
        "gap_hours": _num(max(0.0, planned_hours - capacity_value)),
        "ceremony_dates": ceremony_dates,
    }
