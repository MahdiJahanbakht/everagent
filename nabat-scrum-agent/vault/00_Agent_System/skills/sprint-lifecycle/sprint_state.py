#!/usr/bin/env python3
"""Sprint lifecycle registry for Nabat-Scrum-Agent.

The registry is the single source of truth for sprint numbers, dates, and
status. Mutations go through this CLI so date math and transition rules stay
deterministic; the agent only composes messages.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import yaml

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python 3.9+ ships zoneinfo
    ZoneInfo = None  # type: ignore[assignment]

# The shared runtime lives beside this skill. Importing it here is the one
# bootstrap this helper needs: the CLI takes the record lock around a
# read-modify-write and every write is atomic.
SKILLS_DIR = Path(__file__).resolve().parents[1]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import capacity as capacity_engine  # noqa: E402
from tasklib import configfile, language  # noqa: E402
from tasklib import sprint_window  # noqa: E402
from tasklib.atomic import atomic_write_text  # noqa: E402
from tasklib.errors import TaskError  # noqa: E402
from tasklib.locking import lock_for  # noqa: E402


DEFAULT_REGISTRY = (
    Path(__file__).resolve().parents[3] / "01_Sprints" / "sprint-registry.yaml"
)
DEFAULT_TIMEZONE = "Asia/Tehran"
STATUSES = ("planned", "active", "completed")
METHODS = ("scrum", "kanban")
DEFAULT_METHOD = "scrum"
DONE_STATUSES = {"done", "completed", "closed", "resolved", "cancelled", "canceled"}
# A rollover sprint is 14 calendar days, both ends inclusive (Tue → Mon).
ROLLOVER_DAYS = sprint_window.ROLLOVER_DAYS
MUTATING_COMMANDS = {
    "create",
    "start",
    "end",
    "update",
    "tick",
    "mark-announced",
    "attach-jira",
}
HEADER = "# Sprint registry — managed by the sprint-lifecycle skill. Mutate via its helper.\n"


class SprintError(Exception):
    """A validation or lookup error the agent should relay to the admin."""


# ── Dates and values ─────────────────────────────────────────────────────────


def _date(value: Any, field: str, *, today: date | None = None) -> date:
    """A date argument or stored value, normalised to a Gregorian ``date``.

    Person input may be ISO, slashed Gregorian, Jalali numeric, or a Persian
    month-name date; a year-less month name resolves around ``today`` for this
    command. Stored registry values are full ISO and pass through unchanged.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return language.parse_date(str(value), today=today)
    except TaskError as exc:
        raise SprintError(f"{field}: {exc}") from exc


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(microsecond=0).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _today(args: argparse.Namespace) -> date:
    if getattr(args, "today", None):
        return _date(args.today, "--today")
    tz_name = (
        getattr(args, "timezone", None)
        or os.environ.get("SPRINT_TIMEZONE")
        or DEFAULT_TIMEZONE
    ).strip()
    if tz_name.upper() == "UTC":
        return datetime.now(timezone.utc).date()
    if ZoneInfo is None:
        raise SprintError("zoneinfo is unavailable; use UTC or install tzdata")
    try:
        zone = ZoneInfo(tz_name)
    except Exception as exc:
        raise SprintError(f"unknown timezone {tz_name!r}") from exc
    return datetime.now(zone).date()


def _actor(args: argparse.Namespace) -> str:
    return str(getattr(args, "actor", None) or "unknown").strip().lstrip("@") or "unknown"


def _capacity_baseline(registry: Path, actor: str) -> dict:
    """The capacity values in force when a sprint becomes active (D8 story 19)."""
    vault = Path(registry).parent.parent
    config = capacity_engine.load_config(configfile.resolve(vault))
    return capacity_engine.baseline_block(config, actor=actor)


# ── Registry I/O ─────────────────────────────────────────────────────────────


def _normalise(sprint: dict) -> dict:
    if not isinstance(sprint, dict):
        raise SprintError("each sprint must be a mapping")
    try:
        number = int(sprint["number"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SprintError("each sprint needs an integer number") from exc
    if number < 1:
        raise SprintError(f"sprint number must be positive, got {number}")

    sprint["number"] = number
    sprint["name"] = str(sprint.get("name") or f"Sprint-{number}")
    sprint["goal"] = str(sprint.get("goal") or "")
    for key in ("start_date", "end_date"):
        if key not in sprint:
            raise SprintError(f"sprint {number} is missing {key}")
        sprint[key] = _date(sprint[key], key).isoformat()

    status = str(sprint.get("status") or "planned")
    if status not in STATUSES:
        raise SprintError(f"sprint {number} has unknown status {status!r}")
    sprint["status"] = status

    method = str(sprint.get("method") or DEFAULT_METHOD).lower()
    if method not in METHODS:
        raise SprintError(f"sprint {number} has unknown method {method!r}")
    sprint["method"] = method

    for key in ("created_at", "started_at", "ended_at", "updated_at"):
        sprint[key] = _iso(sprint.get(key))
    sprint["created_by"] = str(sprint.get("created_by") or "")
    sprint["updated_by"] = str(sprint.get("updated_by") or "")

    announcements = sprint.get("announcements")
    if not isinstance(announcements, dict):
        announcements = {}
    sprint["announcements"] = {
        "start": bool(announcements.get("start", False)),
        "end": bool(announcements.get("end", False)),
    }
    sprint["jira_sprint_id"] = str(sprint.get("jira_sprint_id") or "") or None
    sprint["origin"] = str(sprint.get("origin") or "")
    sprint["carried_from"] = str(sprint.get("carried_from") or "")
    baseline = sprint.get("capacity_baseline")
    if baseline is not None:
        if not isinstance(baseline, dict):
            raise SprintError(f"sprint {number} has a non-mapping capacity_baseline")
        sprint["capacity_baseline"] = baseline
    carried = sprint.get("carried_task_keys") or []
    if isinstance(carried, str):
        carried = [part.strip() for part in carried.split(",") if part.strip()]
    sprint["carried_task_keys"] = [str(key) for key in carried]
    return sprint


def load(path: Path) -> dict:
    if not path.exists():
        return {"version": 1, "sprints": []}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise SprintError(f"registry is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("sprints"), list):
        raise SprintError("registry must be a mapping with a sprints list")

    raw["version"] = int(raw.get("version", 1))
    raw["sprints"] = [_normalise(item) for item in raw["sprints"]]

    seen: set[int] = set()
    for sprint in raw["sprints"]:
        if sprint["number"] in seen:
            raise SprintError(f"duplicate sprint number {sprint['number']}")
        seen.add(sprint["number"])
    return raw


def save(path: Path, data: dict) -> None:
    payload = yaml.safe_dump(
        data, sort_keys=False, allow_unicode=True, default_flow_style=False
    )
    with lock_for(path):
        atomic_write_text(path, HEADER + payload)


def get_sprint(data: dict, number: int) -> dict:
    for sprint in data["sprints"]:
        if sprint["number"] == number:
            return sprint
    raise SprintError(f"sprint {number} not found")


def _next_number(data: dict) -> int:
    return max((sprint["number"] for sprint in data["sprints"]), default=0) + 1


def _jira_pending(sprint: dict) -> dict | None:
    """Describe the Jira sync a scrum sprint still needs, if any.

    Any non-completed scrum sprint without an attached Jira sprint needs one:
    a planned sprint gets a future Jira sprint, an active one is created and
    started on the board. Completed sprints are historical and skipped.
    """
    if sprint.get("method") != "scrum":
        return None
    if sprint.get("jira_sprint_id"):
        return None
    if sprint.get("status") not in ("planned", "active"):
        return None
    return {
        "number": sprint["number"],
        "name": sprint["name"],
        "method": sprint["method"],
        "status": sprint["status"],
        "activate": sprint["status"] == "active",
        "start_date": sprint["start_date"],
        "end_date": sprint["end_date"],
        "goal": sprint["goal"],
        "carried_from": sprint.get("carried_from") or "",
        "carried_task_keys": sprint.get("carried_task_keys") or [],
    }


def _active(data: dict, exclude: int | None = None) -> dict | None:
    return next(
        (
            sprint
            for sprint in data["sprints"]
            if sprint["status"] == "active" and sprint["number"] != exclude
        ),
        None,
    )


def _check_overlap(
    data: dict, start: date, end: date, exclude: int | None = None
) -> None:
    for sprint in data["sprints"]:
        if sprint["number"] == exclude or sprint["status"] == "completed":
            continue
        other_start = _date(sprint["start_date"], "start_date")
        other_end = _date(sprint["end_date"], "end_date")
        if sprint_window.overlaps(start, end, other_start, other_end):
            raise SprintError(
                "dates overlap "
                f"{sprint['name']} (#{sprint['number']}, "
                f"{sprint['start_date']} → {sprint['end_date']})"
            )


def _increment_name(name: str, new_number: int, existing: set[str]) -> str:
    match = re.match(r"^(.*?)(\d+)$", name)
    if match:
        prefix, digits = match.groups()
        candidate = f"{prefix}{int(digits) + 1:0{len(digits)}d}"
    else:
        candidate = f"{name}-{new_number}"
    if candidate not in existing:
        return candidate

    fallback = f"Sprint-{new_number}"
    if fallback not in existing:
        return fallback
    counter = 2
    while f"{fallback}-{counter}" in existing:
        counter += 1
    return f"{fallback}-{counter}"


def _other_non_completed(data: dict, exclude: int) -> dict | None:
    return next(
        (
            sprint
            for sprint in data["sprints"]
            if sprint["number"] != exclude and sprint["status"] != "completed"
        ),
        None,
    )


def _parse_task_table(text: str) -> tuple[str, str, list[str], int] | None:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        canonical = [language.OVERVIEW_ALIASES.get(cell.lower(), cell.lower()) for cell in cells]
        if "key" not in canonical or "status" not in canonical:
            continue

        key_index = canonical.index("key")
        status_index = canonical.index("status")
        separator = ""
        if index + 1 < len(lines) and re.fullmatch(
            r"[|\-: ]+", lines[index + 1].strip()
        ):
            separator = lines[index + 1]

        rows: list[str] = []
        cursor = index + 2 if separator else index + 1
        while cursor < len(lines) and lines[cursor].strip().startswith("|"):
            row = lines[cursor]
            row_cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
            if len(row_cells) > max(key_index, status_index):
                status_key = re.sub(r"[^a-z]", "", row_cells[status_index].lower())
                if status_key not in DONE_STATUSES:
                    rows.append(row)
            cursor += 1
        return line, separator, rows, key_index
    return None


def _extract_keys(header: str, rows: list[str], key_index: int) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()
    for row in rows:
        cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
        if len(cells) <= key_index:
            continue
        for key in re.findall(r"[A-Za-z][A-Za-z0-9_]*-\d+", cells[key_index]):
            if key not in seen:
                seen.add(key)
                keys.append(key)
    return keys


def _localize_overview_header(header: str) -> str:
    """Rewrite a known overview header in Persian; unknown cells stay as-is."""
    cells = [cell.strip() for cell in header.strip().strip("|").split("|")]
    translated = [
        language.OVERVIEW_COLUMNS.get(
            language.OVERVIEW_ALIASES.get(cell.lower(), cell.lower()), cell
        )
        for cell in cells
    ]
    return "| " + " | ".join(translated) + " |"


def _carry_vault_tasks(
    args: argparse.Namespace, old: dict, new: dict
) -> list[str]:
    sprint_root = args.registry.parent
    new_dir = sprint_root / new["name"]
    new_dir.mkdir(parents=True, exist_ok=True)

    clarifications = new_dir / "01_Daily_Clarifications.md"
    if not clarifications.exists():
        atomic_write_text(
            clarifications,
            f"{language.HEADINGS['daily_clarifications']} {new['name']}\n\n"
            "> پاسخ توسعه‌دهندگان به پیام‌های مستقیمِ حسابرسی، به ترتیب زمان اینجا ثبت می‌شود.\n\n"
            "---\n\n"
            "<!-- ورودی‌ها را مهارت nightly-audit-and-ping اضافه می‌کند -->\n",
        )

    new_overview = new_dir / "00_Sprint_Overview.md"
    if new_overview.exists():
        parsed = _parse_task_table(new_overview.read_text(encoding="utf-8"))
        return _extract_keys(parsed[0], parsed[2], parsed[3]) if parsed else []

    header = "| # | کلید | عنوان | مسئول | ساعت | وضعیت |"
    separator = "|---|-----|-------|----------|-------|--------|"
    rows: list[str] = []
    key_index = 1
    old_overview = sprint_root / old["name"] / "00_Sprint_Overview.md"
    if old_overview.exists():
        parsed = _parse_task_table(old_overview.read_text(encoding="utf-8"))
        if parsed:
            header, separator, rows, key_index = parsed
            header = _localize_overview_header(header)

    goal = new.get("goal") or "—"
    content = [
        f"# {new['name']}",
        "",
        f"**اسپرینت:** #{new['number']}",
        f"**هدف:** {goal}",
        f"**بازه:** {new['start_date']} → {new['end_date']}",
        "",
        f"{language.HEADINGS['carried_over']} {old['name']}",
        "",
    ]
    if rows:
        content.append(header)
        if separator:
            content.append(separator)
        content.extend(rows)
    else:
        content.append("تسک ناتمامی منتقل نشد.")
    content.extend(
        [
            "",
            language.HEADINGS["notes"],
            "",
            "این اسپرینت خودکار ساخته شد چون اسپرینت بعدی زمان‌بندی نشده بود. هدف را بازبینی و کارها را دوباره تخصیص دهید.",
            "",
        ]
    )
    atomic_write_text(new_overview, "\n".join(content))
    return _extract_keys(header, rows, key_index)


# ── Commands ─────────────────────────────────────────────────────────────────


def cmd_create(args: argparse.Namespace, data: dict) -> dict:
    today = _today(args)
    start = _date(args.start, "--start", today=today)
    end = _date(args.end, "--end", today=today)
    method = str(getattr(args, "method", None) or DEFAULT_METHOD).lower()
    if method not in METHODS:
        raise SprintError(f"method must be one of {METHODS}, got {method!r}")
    if end < start:
        raise SprintError("--end must be on or after --start")
    if today > end:
        raise SprintError(
            f"--end {end} must be today or later; a new sprint closes at 00:05 "
            "on the day after its end date"
        )

    _check_overlap(data, start, end)
    number = _next_number(data)
    status = "active" if start <= today <= end else "planned"
    if status == "active":
        other = _active(data)
        if other:
            raise SprintError(
                f"{other['name']} (#{other['number']}) is still active; end it first"
            )

    now = _now()
    actor = _actor(args)
    sprint = {
        "number": number,
        "name": (args.name or "").strip() or f"Sprint-{number}",
        "goal": args.goal or "",
        "method": method,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "status": status,
        "created_by": actor,
        "created_at": now,
        "updated_by": actor,
        "updated_at": now,
        "started_at": now if status == "active" else None,
        "ended_at": None,
        "announcements": {"start": False, "end": False},
        "jira_sprint_id": None,
        "origin": "",
        "carried_from": "",
        "carried_task_keys": [],
    }
    if status == "active":
        sprint["capacity_baseline"] = _capacity_baseline(args.registry, actor)
    data["sprints"].append(sprint)
    save(args.registry, data)
    return {
        "action": "created",
        "today": today.isoformat(),
        "sprint": sprint,
        "pending_jira_migration": _jira_pending(sprint),
    }


def cmd_start(args: argparse.Namespace, data: dict) -> dict:
    sprint = get_sprint(data, args.number)
    today = _today(args)
    start = _date(sprint["start_date"], "start_date")
    end = _date(sprint["end_date"], "end_date")

    if sprint["status"] != "planned":
        raise SprintError(
            f"sprint {sprint['number']} is {sprint['status']}; only a planned sprint can start"
        )
    if today < start:
        raise SprintError(
            f"sprint {sprint['number']} starts on {start}; "
            "update its start date first to start early"
        )
    if today > end:
        raise SprintError(
            f"sprint {sprint['number']}'s window ended on {end}; create a new sprint"
        )

    other = _active(data, exclude=sprint["number"])
    if other:
        raise SprintError(
            f"{other['name']} (#{other['number']}) is still active; end it first"
        )

    now = _now()
    sprint["status"] = "active"
    sprint["started_at"] = now
    sprint["updated_at"] = now
    sprint["updated_by"] = _actor(args)
    sprint["announcements"]["start"] = False
    sprint["capacity_baseline"] = _capacity_baseline(args.registry, _actor(args))
    save(args.registry, data)
    return {
        "action": "started",
        "today": today.isoformat(),
        "sprint": sprint,
        "pending_jira_migration": _jira_pending(sprint),
    }


def cmd_end(args: argparse.Namespace, data: dict) -> dict:
    sprint = get_sprint(data, args.number)
    today = _today(args)

    if sprint["status"] != "active":
        raise SprintError(
            f"sprint {sprint['number']} is {sprint['status']}; only an active sprint can end"
        )

    now = _now()
    sprint["status"] = "completed"
    sprint["ended_at"] = now
    sprint["updated_at"] = now
    sprint["updated_by"] = _actor(args)
    sprint["announcements"]["end"] = False
    save(args.registry, data)
    return {
        "action": "ended",
        "today": today.isoformat(),
        "ended_early": today < _date(sprint["end_date"], "end_date"),
        "sprint": sprint,
    }


def cmd_update(args: argparse.Namespace, data: dict) -> dict:
    sprint = get_sprint(data, args.number)
    today = _today(args)
    changes: dict[str, Any] = {}
    dates_changed = False

    if args.name is not None:
        name = args.name.strip()
        if not name:
            raise SprintError("--name cannot be empty")
        changes["name"] = name
    if args.goal is not None:
        changes["goal"] = args.goal
    if getattr(args, "method", None) is not None:
        method = str(args.method).lower()
        if method not in METHODS:
            raise SprintError(f"method must be one of {METHODS}, got {method!r}")
        if sprint["status"] == "completed":
            raise SprintError(
                f"sprint {sprint['number']} is completed; its method is historical"
            )
        if sprint.get("jira_sprint_id"):
            raise SprintError(
                "cannot change method after a Jira sprint is attached; "
                "create a new sprint instead"
            )
        changes["method"] = method

    start = _date(sprint["start_date"], "start_date")
    end = _date(sprint["end_date"], "end_date")
    if args.start is not None or args.end is not None:
        dates_changed = True
        if sprint["status"] == "completed":
            raise SprintError(
                f"sprint {sprint['number']} is completed; its dates are historical"
            )
        start = _date(args.start, "--start", today=today) if args.start is not None else start
        end = _date(args.end, "--end", today=today) if args.end is not None else end
        if end < start:
            raise SprintError("--end must be on or after --start")
        if today > end and (args.end is not None or sprint["status"] == "planned"):
            raise SprintError(
                f"the sprint's end date {end} must be today or later; use the end command"
            )
        if sprint["status"] == "active" and start > today:
            raise SprintError("an active sprint's start date cannot be after today")
        _check_overlap(data, start, end, exclude=sprint["number"])
        changes["start_date"] = start.isoformat()
        changes["end_date"] = end.isoformat()

    if not changes:
        raise SprintError("nothing to update; pass --name, --goal, --start, or --end")

    sprint.update(changes)
    transitioned_to = None
    if dates_changed and sprint["status"] == "planned" and start <= today <= end:
        other = _active(data, exclude=sprint["number"])
        if other:
            raise SprintError(
                f"cannot activate: {other['name']} (#{other['number']}) is still active"
            )
        now = _now()
        sprint["status"] = "active"
        sprint["started_at"] = now
        sprint["announcements"]["start"] = False
        sprint["capacity_baseline"] = _capacity_baseline(
            args.registry, _actor(args)
        )
        transitioned_to = "active"

    now = _now()
    sprint["updated_at"] = now
    sprint["updated_by"] = _actor(args)
    save(args.registry, data)
    return {
        "action": "updated",
        "today": today.isoformat(),
        "transitioned_to": transitioned_to,
        "sprint": sprint,
        "pending_jira_migration": _jira_pending(sprint),
    }


def cmd_list(args: argparse.Namespace, data: dict) -> dict:
    today = _today(args)
    return {
        "today": today.isoformat(),
        "next_number": _next_number(data),
        "sprints": sorted(data["sprints"], key=lambda item: item["number"]),
    }


def cmd_status(args: argparse.Namespace, data: dict) -> dict:
    sprint = get_sprint(data, args.number)
    today = _today(args)
    start = _date(sprint["start_date"], "start_date")
    end = _date(sprint["end_date"], "end_date")
    result: dict[str, Any] = {
        "today": today.isoformat(),
        "sprint": sprint,
    }
    if sprint["status"] == "planned":
        result["days_until_start"] = (start - today).days
    elif sprint["status"] == "active":
        result["days_remaining"] = sprint_window.days_remaining(end, today)
    return result


def cmd_tick(args: argparse.Namespace, data: dict) -> dict:
    today = _today(args)
    now = _now()
    transitions: list[dict] = []
    anomalies: list[dict] = []
    rollovers: list[dict] = []
    completed_now: list[dict] = []

    # Complete overdue active sprints first, so a due planned sprint can start
    # in the same tick without a transient two-active state.
    for sprint in sorted(data["sprints"], key=lambda item: item["number"]):
        if sprint["status"] != "active":
            continue
        end = _date(sprint["end_date"], "end_date")
        if sprint_window.is_complete(end, today):
            sprint["status"] = "completed"
            sprint["ended_at"] = now
            sprint["updated_at"] = now
            sprint["updated_by"] = "scheduler"
            sprint["announcements"]["end"] = False
            completed_now.append(sprint)
            transitions.append(
                {
                    "number": sprint["number"],
                    "name": sprint["name"],
                    "from": "active",
                    "to": "completed",
                    "reason": "end_date_passed",
                }
            )

    for sprint in sorted(data["sprints"], key=lambda item: item["number"]):
        if sprint["status"] != "planned":
            continue
        start = _date(sprint["start_date"], "start_date")
        end = _date(sprint["end_date"], "end_date")
        if sprint_window.is_complete(end, today):
            anomalies.append(
                {
                    "number": sprint["number"],
                    "name": sprint["name"],
                    "type": "missed_window",
                    "window": f"{sprint['start_date']} → {sprint['end_date']}",
                    "message": "بازه برنامه‌ریزی‌شده پیش از شروع، در تاریخ پایانش تمام شد",
                }
            )
            continue
        if start > today:
            continue
        other = _active(data, exclude=sprint["number"])
        if other:
            anomalies.append(
                {
                    "number": sprint["number"],
                    "name": sprint["name"],
                    "type": "active_conflict",
                    "window": f"{sprint['start_date']} → {sprint['end_date']}",
                    "message": (
                        f"شروع نمی‌شود؛ {other['name']} (#{other['number']}) هنوز فعال است"
                    ),
                }
            )
            continue
        sprint["status"] = "active"
        sprint["started_at"] = now
        sprint["updated_at"] = now
        sprint["updated_by"] = "scheduler"
        sprint["announcements"]["start"] = False
        transitions.append(
            {
                "number": sprint["number"],
                "name": sprint["name"],
                "from": "planned",
                "to": "active",
                "reason": "start_date_reached",
            }
        )

    # If a sprint just ended and nobody scheduled a successor, create a
    # 14-day rollover sprint and carry unfinished vault tasks into it.
    for old in completed_now:
        if _other_non_completed(data, old["number"]):
            continue

        old_end = _date(old["end_date"], "end_date")
        new_start, new_end = sprint_window.rollover(old_end, ROLLOVER_DAYS)
        if today > new_end:
            anomalies.append(
                {
                    "number": old["number"],
                    "name": old["name"],
                    "type": "rollover_window_missed",
                    "window": f"{new_start} → {new_end}",
                    "message": (
                        "اسپرینت بعدی وجود نداشت و پنجره ۱۴روزه انتقال گذشته است؛ "
                        "اسپرینت بعدی را دستی بسازید"
                    ),
                }
            )
            continue

        existing_names = {sprint["name"] for sprint in data["sprints"]}
        new_number = _next_number(data)
        new_name = _increment_name(old["name"], new_number, existing_names)
        new_status = "active" if new_start <= today <= new_end else "planned"
        new_sprint = {
            "number": new_number,
            "name": new_name,
            "goal": "",
            "method": old.get("method") or DEFAULT_METHOD,
            "start_date": new_start.isoformat(),
            "end_date": new_end.isoformat(),
            "status": new_status,
            "created_by": "scheduler",
            "created_at": now,
            "updated_by": "scheduler",
            "updated_at": now,
            "started_at": now if new_status == "active" else None,
            "ended_at": None,
            "announcements": {"start": False, "end": False},
            "jira_sprint_id": None,
            "origin": "auto-rollover",
            "carried_from": old["name"],
            "carried_task_keys": [],
        }
        try:
            new_sprint["carried_task_keys"] = _carry_vault_tasks(args, old, new_sprint)
        except OSError as exc:
            anomalies.append(
                {
                    "number": new_number,
                    "name": new_name,
                    "type": "vault_migration_failed",
                    "message": f"کپی نمای کلی اسپرینت ممکن نشد: {exc}",
                }
            )

        data["sprints"].append(new_sprint)
        transitions.append(
            {
                "number": new_number,
                "name": new_name,
                "from": "none",
                "to": new_status,
                "reason": "auto_rollover",
            }
        )
        rollovers.append(
            {
                "old": {
                    "number": old["number"],
                    "name": old["name"],
                    "method": old.get("method") or DEFAULT_METHOD,
                    "start_date": old["start_date"],
                    "end_date": old["end_date"],
                    "goal": old["goal"],
                },
                "new": new_sprint,
                "carried_task_keys": new_sprint["carried_task_keys"],
                "jira_migration_required": True,
            }
        )

    pending: list[dict] = []
    for sprint in sorted(data["sprints"], key=lambda item: item["number"]):
        if sprint["status"] == "active" and not sprint["announcements"]["start"]:
            pending.append(
                {"number": sprint["number"], "event": "start", "sprint": sprint}
            )
        if (
            sprint["status"] == "completed"
            and sprint["ended_at"]
            and not sprint["announcements"]["end"]
        ):
            pending.append(
                {"number": sprint["number"], "event": "end", "sprint": sprint}
            )

    pending_jira: list[dict] = []
    for sprint in sorted(data["sprints"], key=lambda item: item["number"]):
        migration = _jira_pending(sprint)
        if migration:
            pending_jira.append(migration)

    if transitions:
        save(args.registry, data)
    return {
        "today": today.isoformat(),
        "transitions": transitions,
        "pending_announcements": pending,
        "rollovers": rollovers,
        "pending_jira_migrations": pending_jira,
        "anomalies": anomalies,
    }


def cmd_mark_announced(args: argparse.Namespace, data: dict) -> dict:
    sprint = get_sprint(data, args.number)
    if args.event == "start" and sprint["status"] == "planned":
        raise SprintError(f"sprint {sprint['number']} has not started")
    if args.event == "end" and sprint["status"] != "completed":
        raise SprintError(f"sprint {sprint['number']} has not ended")

    sprint["announcements"][args.event] = True
    sprint["updated_at"] = _now()
    sprint["updated_by"] = _actor(args)
    save(args.registry, data)
    return {
        "action": "marked-announced",
        "number": sprint["number"],
        "event": args.event,
        "sprint": sprint,
    }


def cmd_attach_jira(args: argparse.Namespace, data: dict) -> dict:
    sprint = get_sprint(data, args.number)
    sprint_id = str(args.sprint_id or "").strip()
    if not sprint_id:
        raise SprintError("--sprint-id cannot be empty")
    sprint["jira_sprint_id"] = sprint_id
    sprint["updated_at"] = _now()
    sprint["updated_by"] = _actor(args)
    save(args.registry, data)
    return {"action": "attached-jira", "sprint": sprint}


# ── CLI ──────────────────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--registry", type=Path, default=None)
    common.add_argument("--timezone", default=None)
    common.add_argument("--today", default=None)
    common.add_argument("--actor", default="unknown")

    parser = argparse.ArgumentParser(description="Manage the sprint registry.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    create = subparsers.add_parser("create", parents=[common])
    create.add_argument("--start", required=True, help="YYYY-MM-DD or a Jalali date")
    create.add_argument("--end", required=True, help="YYYY-MM-DD or a Jalali date")
    create.add_argument("--name", default=None)
    create.add_argument("--goal", default=None)
    create.add_argument("--method", choices=METHODS, default=DEFAULT_METHOD)

    start = subparsers.add_parser("start", parents=[common])
    start.add_argument("--number", type=int, required=True)

    end = subparsers.add_parser("end", parents=[common])
    end.add_argument("--number", type=int, required=True)

    update = subparsers.add_parser("update", parents=[common])
    update.add_argument("--number", type=int, required=True)
    update.add_argument("--name", default=None)
    update.add_argument("--goal", default=None)
    update.add_argument("--method", choices=METHODS, default=None)
    update.add_argument("--start", default=None, help="YYYY-MM-DD or a Jalali date")
    update.add_argument("--end", default=None, help="YYYY-MM-DD or a Jalali date")

    subparsers.add_parser("list", parents=[common])

    status = subparsers.add_parser("status", parents=[common])
    status.add_argument("--number", type=int, required=True)

    subparsers.add_parser("tick", parents=[common])

    mark = subparsers.add_parser("mark-announced", parents=[common])
    mark.add_argument("--number", type=int, required=True)
    mark.add_argument("--event", choices=("start", "end"), required=True)

    attach = subparsers.add_parser("attach-jira", parents=[common])
    attach.add_argument("--number", type=int, required=True)
    attach.add_argument("--sprint-id", required=True)

    return parser


HANDLERS = {
    "create": cmd_create,
    "start": cmd_start,
    "end": cmd_end,
    "update": cmd_update,
    "list": cmd_list,
    "status": cmd_status,
    "tick": cmd_tick,
    "mark-announced": cmd_mark_announced,
    "attach-jira": cmd_attach_jira,
}


def _execute(args: argparse.Namespace, registry: Path) -> dict:
    data = load(registry)
    return HANDLERS[args.command](args, data)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    registry = args.registry or Path(
        os.environ.get("SPRINT_REGISTRY", DEFAULT_REGISTRY)
    )
    args.registry = registry
    try:
        if args.command in MUTATING_COMMANDS:
            # One record lock spans load → mutate → save, so two concurrent
            # writers can never lose an update. Reads stay lock-free.
            with lock_for(registry):
                result = _execute(args, registry)
        else:
            result = _execute(args, registry)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (SprintError, TaskError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
