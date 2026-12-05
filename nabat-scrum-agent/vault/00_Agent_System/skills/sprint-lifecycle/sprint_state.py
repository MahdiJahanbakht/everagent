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
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import yaml

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python 3.9+ ships zoneinfo
    ZoneInfo = None  # type: ignore[assignment]


DEFAULT_REGISTRY = (
    Path(__file__).resolve().parents[3] / "01_Sprints" / "sprint-registry.yaml"
)
DEFAULT_TIMEZONE = "Asia/Tehran"
STATUSES = ("planned", "active", "completed")
HEADER = "# Sprint registry — managed by the sprint-lifecycle skill. Mutate via its helper.\n"


class SprintError(Exception):
    """A validation or lookup error the agent should relay to the admin."""


# ── Dates and values ─────────────────────────────────────────────────────────


def _date(value: Any, field: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise SprintError(f"{field} must be YYYY-MM-DD, got {value!r}") from exc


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
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = yaml.safe_dump(
        data, sort_keys=False, allow_unicode=True, default_flow_style=False
    )
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(HEADER + payload, encoding="utf-8")
    temporary.replace(path)


def get_sprint(data: dict, number: int) -> dict:
    for sprint in data["sprints"]:
        if sprint["number"] == number:
            return sprint
    raise SprintError(f"sprint {number} not found")


def _next_number(data: dict) -> int:
    return max((sprint["number"] for sprint in data["sprints"]), default=0) + 1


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
        if start < other_end and other_start < end:
            raise SprintError(
                "dates overlap "
                f"{sprint['name']} (#{sprint['number']}, "
                f"{sprint['start_date']} → {sprint['end_date']})"
            )


# ── Commands ─────────────────────────────────────────────────────────────────


def cmd_create(args: argparse.Namespace, data: dict) -> dict:
    start = _date(args.start, "--start")
    end = _date(args.end, "--end")
    today = _today(args)
    if end <= start:
        raise SprintError("--end must be after --start")
    if end <= today:
        raise SprintError(
            f"--end {end} must be after today; a new sprint closes at 00:05 on its end date"
        )

    _check_overlap(data, start, end)
    number = _next_number(data)
    status = "active" if start <= today < end else "planned"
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
    }
    data["sprints"].append(sprint)
    save(args.registry, data)
    return {"action": "created", "today": today.isoformat(), "sprint": sprint}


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
    if today >= end:
        raise SprintError(
            f"sprint {sprint['number']}'s window ends on {end}; create a new sprint"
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
    save(args.registry, data)
    return {"action": "started", "today": today.isoformat(), "sprint": sprint}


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

    start = _date(sprint["start_date"], "start_date")
    end = _date(sprint["end_date"], "end_date")
    if args.start is not None or args.end is not None:
        dates_changed = True
        if sprint["status"] == "completed":
            raise SprintError(
                f"sprint {sprint['number']} is completed; its dates are historical"
            )
        start = _date(args.start, "--start") if args.start is not None else start
        end = _date(args.end, "--end") if args.end is not None else end
        if end <= start:
            raise SprintError("--end must be after --start")
        if end <= today and (args.end is not None or sprint["status"] == "planned"):
            raise SprintError(
                f"the sprint's end date {end} must be after today; use the end command"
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
    if dates_changed and sprint["status"] == "planned" and start <= today < end:
        other = _active(data, exclude=sprint["number"])
        if other:
            raise SprintError(
                f"cannot activate: {other['name']} (#{other['number']}) is still active"
            )
        now = _now()
        sprint["status"] = "active"
        sprint["started_at"] = now
        sprint["announcements"]["start"] = False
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
        result["days_remaining"] = (end - today).days
    return result


def cmd_tick(args: argparse.Namespace, data: dict) -> dict:
    today = _today(args)
    now = _now()
    transitions: list[dict] = []
    anomalies: list[dict] = []

    # Complete overdue active sprints first, so a due planned sprint can start
    # in the same tick without a transient two-active state.
    for sprint in sorted(data["sprints"], key=lambda item: item["number"]):
        if sprint["status"] != "active":
            continue
        end = _date(sprint["end_date"], "end_date")
        if end <= today:
            sprint["status"] = "completed"
            sprint["ended_at"] = now
            sprint["updated_at"] = now
            sprint["updated_by"] = "scheduler"
            sprint["announcements"]["end"] = False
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
        if end <= today:
            anomalies.append(
                {
                    "number": sprint["number"],
                    "name": sprint["name"],
                    "type": "missed_window",
                    "window": f"{sprint['start_date']} → {sprint['end_date']}",
                    "message": "planned window ended on its end date before it could start",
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
                        f"cannot start; {other['name']} (#{other['number']}) is still active"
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

    if transitions:
        save(args.registry, data)
    return {
        "today": today.isoformat(),
        "transitions": transitions,
        "pending_announcements": pending,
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
    create.add_argument("--start", required=True)
    create.add_argument("--end", required=True)
    create.add_argument("--name", default=None)
    create.add_argument("--goal", default=None)

    start = subparsers.add_parser("start", parents=[common])
    start.add_argument("--number", type=int, required=True)

    end = subparsers.add_parser("end", parents=[common])
    end.add_argument("--number", type=int, required=True)

    update = subparsers.add_parser("update", parents=[common])
    update.add_argument("--number", type=int, required=True)
    update.add_argument("--name", default=None)
    update.add_argument("--goal", default=None)
    update.add_argument("--start", default=None)
    update.add_argument("--end", default=None)

    subparsers.add_parser("list", parents=[common])

    status = subparsers.add_parser("status", parents=[common])
    status.add_argument("--number", type=int, required=True)

    subparsers.add_parser("tick", parents=[common])

    mark = subparsers.add_parser("mark-announced", parents=[common])
    mark.add_argument("--number", type=int, required=True)
    mark.add_argument("--event", choices=("start", "end"), required=True)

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
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    registry = args.registry or Path(
        os.environ.get("SPRINT_REGISTRY", DEFAULT_REGISTRY)
    )
    args.registry = registry
    try:
        data = load(registry)
        result = HANDLERS[args.command](args, data)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except SprintError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
