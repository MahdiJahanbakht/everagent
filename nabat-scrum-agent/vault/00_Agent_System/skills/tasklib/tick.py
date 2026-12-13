"""The deterministic 00:05 lifecycle tick and its catch-up.

One tick composes, in this order: the registry transition, the carry review
close, the Jira sprint migration, the sprint-start writer, the carry import,
and the announcements/anomalies, then writes the scheduler state and makes one
commit. A step that fails is recorded and skipped; it never rolls back a step
that already succeeded.

The registry rules stay in ``sprint-lifecycle/sprint_state.py``: this module
runs it as a subprocess with an explicit clock and never duplicates a
transition rule. Jira writes go through the shared write transport; Mattermost
posts go through the shared transports. Dry run writes and sends nothing.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import yaml

from . import (
    atomic,
    carry as carry_engine,
    configfile,
    feature,
    language,
    locking,
    metrics as metrics_engine,
    model,
    rbac,
    sprint_window,
    writer,
)
from .model import iso_moment as _iso
from .commands import carry as carry_commands
from .commands import peer as peer_commands
from .commands import review as review_commands
from .commands import write as write_commands
from .errors import LockTimeout, TaskError
from .transports import mattermost

STATE_RELATIVE = "01_Sprints/.scheduler-state.yaml"
GLOBAL_LOCK_RELATIVE = "01_Sprints/.locks/scheduler"
STALE_AFTER = timedelta(hours=25)
STATE_SCHEMA = 1
TICK_ACTOR = "scheduler"
RESULT_OK = "ok"
RESULT_PARTIAL = "partial"
RESULT_DRY = "dry_run"
RESULT_LOCKED = "locked"


# ── Paths, clock, and the scheduler state file ──────────────────────────────


def state_path(vault: Path) -> Path:
    return Path(vault) / STATE_RELATIVE


def lock_path(vault: Path) -> Path:
    return Path(vault) / GLOBAL_LOCK_RELATIVE


def read_state(vault: Path) -> dict[str, Any]:
    path = state_path(vault)
    if not path.is_file():
        return {}
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return dict(document) if isinstance(document, Mapping) else {}


def write_state(vault: Path, state: Mapping[str, Any]) -> None:
    path = state_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = yaml.safe_dump(
        dict(state), sort_keys=False, allow_unicode=True, default_flow_style=False
    )
    with locking.lock_for(path):
        atomic.atomic_write_text(path, payload)


def record_sweep(vault: Path, *, now: datetime, result: str) -> dict[str, Any]:
    """Record the sweep's own clock without disturbing the tick fields."""
    state = read_state(vault)
    state.update(
        {
            "schema_version": state.get("schema_version") or STATE_SCHEMA,
            "last_sweep_at": _iso(now),
            "last_sweep_result": str(result or RESULT_OK),
        }
    )
    state.setdefault("last_tick_at", None)
    state.setdefault("last_tick_result", None)
    state.setdefault("late_tick_minutes", None)
    write_state(vault, state)
    return state


def parse_moment(value: Any, fallback_timezone: Any = timezone.utc) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=fallback_timezone)
    return moment


def late_minutes(state: Mapping[str, Any], now: datetime) -> int | None:
    previous = parse_moment(state.get("last_tick_at"))
    if previous is None:
        return None
    return max(0, int((now - previous).total_seconds() // 60))


def is_stale(state: Mapping[str, Any], now: datetime) -> bool:
    previous = parse_moment(state.get("last_tick_at"))
    if previous is None:
        return True
    return now - previous > STALE_AFTER


# ── Timezone, config, and the registry helper ───────────────────────────────


def sprint_timezone(vault: Path, config_path: str | None) -> Any:
    from zoneinfo import ZoneInfo

    return ZoneInfo(timezone_name(vault, config_path))


def timezone_name(vault: Path, config_path: str | None) -> str:
    return configfile.sprint_timezone_name(Path(vault), None, config_path)


def _sprint_state_script() -> Path:
    return Path(__file__).resolve().parents[1] / "sprint-lifecycle" / "sprint_state.py"


def _registry_cli(args: Sequence[str], registry: Path, *, timezone_name_value: str | None) -> dict[str, Any]:
    command = [
        sys.executable,
        str(_sprint_state_script()),
        *[str(item) for item in args],
        "--registry",
        str(registry),
        "--actor",
        TICK_ACTOR,
    ]
    if timezone_name_value:
        command.extend(["--timezone", timezone_name_value])
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise TaskError(
            language.failure(
                "the sprint registry tick failed: "
                f"{result.stderr.strip() or result.stdout.strip()}",
                "رجیستری اسپرینت و اسکریپت `sprint_state.py` را بررسی کنید؛ "
                "این خطا را به مدیر سیستم بگویید",
                reader="operator",
            ),
            code="REGISTRY_TICK_FAILED",
            details={"registry": str(registry), "returncode": result.returncode},
        )
    try:
        payload = json.loads(result.stdout)
    except ValueError as exc:
        raise TaskError(
            language.failure(
                "the sprint registry tick returned no JSON",
                "خروجی `sprint_state.py` را بررسی کنید؛ این خطا را به مدیر سیستم بگویید",
                reader="operator",
            ),
            code="REGISTRY_TICK_FAILED",
            details={"registry": str(registry)},
        ) from exc
    return payload if isinstance(payload, dict) else {}


def registry_tick(
    registry: Path,
    *,
    now: datetime,
    tz_name: str,
    dry_run: bool,
) -> dict[str, Any]:
    """Run the registry helper; a dry run works on a throwaway copy."""
    today = now.date()
    if not dry_run:
        return _registry_cli(
            ["tick", "--today", today.isoformat()],
            registry,
            timezone_name_value=tz_name,
        )
    with tempfile.TemporaryDirectory(prefix="nabat-tick-") as folder:
        scratch = Path(folder) / "sprint-registry.yaml"
        if registry.is_file():
            shutil.copy2(registry, scratch)
        else:
            scratch.write_text("version: 1\nsprints: []\n", encoding="utf-8")
        return _registry_cli(
            ["tick", "--today", today.isoformat()],
            scratch,
            timezone_name_value=tz_name,
        )


# ── Vault reads ─────────────────────────────────────────────────────────────


def load_registry(registry: Path) -> dict[str, Any]:
    if not registry.is_file():
        return {"version": 1, "sprints": []}
    try:
        raw = yaml.safe_load(registry.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {"version": 1, "sprints": []}
    if not isinstance(raw, Mapping) or not isinstance(raw.get("sprints"), list):
        return {"version": 1, "sprints": []}
    return {"version": int(raw.get("version") or 1), "sprints": list(raw["sprints"])}


def all_sprints(registry: Path) -> list[dict[str, Any]]:
    return [
        dict(item)
        for item in load_registry(registry)["sprints"]
        if isinstance(item, Mapping)
    ]




def _sprint_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _display_date(value: Any) -> str:
    """A team-facing date: Gregorian ISO with the Jalali date in parentheses."""
    day = _sprint_date(value)
    return language.format_date(day) if day is not None else str(value)


def _display_range(start: Any, end: Any) -> str:
    first, last = _sprint_date(start), _sprint_date(end)
    if first is None or last is None:
        return f"{start} → {end}"
    return language.format_range(first, last)


def overlaps(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    first_start = _sprint_date(first.get("start_date"))
    first_end = _sprint_date(first.get("end_date"))
    second_start = _sprint_date(second.get("start_date"))
    second_end = _sprint_date(second.get("end_date"))
    if None in (first_start, first_end, second_start, second_end):
        return False
    return sprint_window.overlaps(first_start, first_end, second_start, second_end)


def active_conflicts(sprints: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Any two non-completed sprints whose inclusive windows overlap."""
    candidates = [
        sprint
        for sprint in sprints
        if str(sprint.get("status")) != "completed"
    ]
    conflicts: list[dict[str, Any]] = []
    for index, first in enumerate(candidates):
        for second in candidates[index + 1 :]:
            if overlaps(first, second):
                conflicts.append(
                    {
                        "type": "active_conflict",
                        "first": str(first.get("name")),
                        "second": str(second.get("name")),
                        "window": f"{first.get('start_date')} → {first.get('end_date')}",
                        "message": (
                            f"{first.get('name')} و {second.get('name')} هم‌پوشانی دارند؛ "
                            "تا اصلاح رجیستری چیزی نوشته نمی‌شود"
                        ),
                    }
                )
    return conflicts


# ── Jira board resolution and sprint migration ──────────────────────────────


def _jira_board_module() -> Any:
    path = Path(__file__).resolve().parents[1] / "sprint-lifecycle" / "jira_board.py"
    spec = importlib.util.spec_from_file_location("nabat_sprint_jira_board", path)
    if spec is None or spec.loader is None:
        raise TaskError(
            language.failure(
                "the Jira board helper is missing",
                "نصب ایمیج را بررسی کنید؛ این خطا را به مدیر سیستم بگویید",
                reader="operator",
            ),
            code="JIRA_MIGRATION_FAILED",
            details={"path": str(path)},
        )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _document_id(document: Any) -> str | None:
    if not isinstance(document, Mapping):
        return None
    for key in ("id", "sprint_id", "sprintId"):
        value = document.get(key)
        if value not in (None, ""):
            return str(value)
    nested = document.get("sprint")
    if isinstance(nested, Mapping) and nested.get("id") not in (None, ""):
        return str(nested.get("id"))
    return None


def _jira_date(day: Any, zone: Any) -> str:
    value = _sprint_date(day)
    if value is None:
        raise TaskError(
            language.failure(
                "the sprint has an invalid date for the Jira sprint",
                "تاریخ‌های رجیستری اسپرینت را بررسی کنید؛ این خطا را به مدیر سیستم بگویید",
                reader="operator",
            ),
            code="JIRA_MIGRATION_FAILED",
            details={"date": day},
        )
    return datetime.combine(value, time(0, 0), tzinfo=zone).isoformat(timespec="milliseconds")


def _search_keys(transport: Any, jql: str) -> list[str]:
    keys: list[str] = []
    start = 0
    for _ in range(20):
        page = transport.search_page(jql, 50, start)
        issues = [
            issue
            for issue in page.get("issues") or []
            if isinstance(issue, Mapping)
        ]
        for issue in issues:
            key = str(issue.get("key") or "").strip()
            if key and key not in keys:
                keys.append(key)
        total = int(page.get("total") or 0)
        start += len(issues)
        if not issues or start >= total or len(issues) < 50:
            break
    return keys


def _migration_targets(
    transport: Any, entry: Mapping[str, Any], sprints: Sequence[Mapping[str, Any]]
) -> list[str]:
    declared = [
        str(key)
        for key in entry.get("carried_task_keys") or []
        if str(key).strip()
    ]
    if declared:
        return declared
    carried_from = str(entry.get("carried_from") or "").strip()
    if carried_from:
        return _search_keys(
            transport,
            f'sprint = "{carried_from}" AND statusCategory != Done',
        )
    for sprint in sprints:
        if str(sprint.get("state")).lower() == "active":
            return _search_keys(
                transport,
                f'sprint = {sprint.get("id")} AND statusCategory != Done',
            )
    return []


def migrate_sprint(
    vault: Path,
    *,
    entry: Mapping[str, Any],
    registry: Path,
    config: writer.WriterConfig,
    transport: Any,
    now: datetime,
    zone: Any,
    dry_run: bool,
) -> dict[str, Any]:
    """Create/reuse one Jira sprint, move the carry, close/start, attach."""
    name = str(entry.get("name") or "")
    number = entry.get("number")
    result: dict[str, Any] = {
        "sprint": name,
        "number": number,
        "status": "skipped",
        "jira_sprint_id": None,
        "carried": [],
        "actions": [],
        "error": None,
    }
    if str(entry.get("method") or "scrum").lower() != "scrum":
        result["status"] = "skipped"
        result["reason"] = "kanban_legacy"
        return result
    if str(entry.get("status") or "") not in ("planned", "active"):
        result["reason"] = "not_open"
        return result

    try:
        boards = list(transport.list_boards())
    except Exception as exc:  # noqa: BLE001 - one sprint must not block the tick
        result["status"] = "failed"
        result["error"] = f"board list unavailable: {exc}"
        return result

    board = _jira_board_module().resolve_board(
        boards,
        board_id=config.board_id,
        board_name=config.board_name,
        aliases_raw=config.board_aliases,
    )
    if board is None:
        scrum_boards = [
            f"{item.get('id')} — {item.get('name')}"
            for item in boards
            if str(item.get("type")).lower() == "scrum"
        ]
        result["status"] = "failed"
        result["error"] = (
            "no unique scrum board matched jira.board_id/board_name; available: "
            + (", ".join(scrum_boards) if scrum_boards else "none")
        )
        result["boards"] = [
            {"id": item.get("id"), "name": item.get("name"), "type": item.get("type")}
            for item in boards
            if str(item.get("type")).lower() == "scrum"
        ]
        return result
    board_id = str(board.get("id"))

    try:
        sprints = list(transport.list_sprints(board_id))
    except Exception as exc:  # noqa: BLE001
        result["status"] = "failed"
        result["error"] = f"sprint list unavailable: {exc}"
        return result

    existing = next(
        (
            sprint
            for sprint in sprints
            if str(sprint.get("name")) == name
            and str(sprint.get("state")).lower() in ("future", "active")
        ),
        None,
    )
    start_text = _jira_date(entry.get("start_date"), zone)
    end_text = _jira_date(entry.get("end_date"), zone)
    activate = bool(entry.get("activate")) or str(entry.get("status")) == "active"

    planned = {
        "sprint": name,
        "board": {"id": board_id, "name": board.get("name")},
        "reuse": existing is not None,
        "create": existing is None,
        "activate": activate,
        "close": [
            {"id": str(sprint.get("id")), "name": sprint.get("name")}
            for sprint in sprints
            if activate
            and str(sprint.get("state")).lower() == "active"
            and str(sprint.get("id"))
            != str((existing or {}).get("id") or "")
        ],
    }
    result["planned"] = planned

    if dry_run:
        result["status"] = "dry_run"
        result["jira_sprint_id"] = (
            str(existing.get("id")) if existing is not None else None
        )
        result["carried"] = _migration_targets(transport, entry, sprints)
        return result

    try:
        if existing is not None:
            sprint_id = str(existing.get("id"))
            result["actions"].append("reuse")
        else:
            created = transport.create_sprint(
                board_id=board_id,
                name=name,
                start_date=start_text,
                end_date=end_text,
                goal=str(entry.get("goal") or ""),
            )
            sprint_id = _document_id(created)
            if not sprint_id:
                raise TaskError(
                    language.failure(
                        "Jira created no sprint id",
                        "اتصال و دسترسی Jira را بررسی کنید؛ این خطا را به مدیر سیستم بگویید",
                        reader="operator",
                    ),
                    code="JIRA_MIGRATION_FAILED",
                    details={"sprint": name},
                )
            result["actions"].append("create")

        carried = _migration_targets(transport, entry, sprints)
        result["carried"] = carried
        for key in carried:
            transport.add_to_sprint(sprint_id, key)
        if carried:
            result["actions"].append("move")

        if activate:
            for sprint in sprints:
                if str(sprint.get("state")).lower() != "active":
                    continue
                if str(sprint.get("id")) == sprint_id:
                    continue
                transport.update_sprint(
                    sprint_id=str(sprint.get("id")),
                    name=str(sprint.get("name") or ""),
                    start_date=str(sprint.get("startDate") or start_text),
                    end_date=str(sprint.get("endDate") or end_text),
                    state="closed",
                )
                result["actions"].append("close_previous")
            transport.update_sprint(
                sprint_id=sprint_id,
                name=name,
                start_date=start_text,
                end_date=end_text,
                state="active",
            )
            result["actions"].append("start")

        _registry_cli(
            [
                "attach-jira",
                "--number",
                str(number),
                "--sprint-id",
                sprint_id,
            ],
            registry,
            timezone_name_value=None,
        )
        result["actions"].append("attach")
        result["jira_sprint_id"] = sprint_id
        result["status"] = "migrated"
    except Exception as exc:  # noqa: BLE001 - classified in the caller
        result["status"] = "failed"
        result["error"] = str(exc)
        result["error_code"] = getattr(exc, "code", "JIRA_MIGRATION_FAILED")
    return result


# ── Carry close, review expiry, and carry import ────────────────────────────


def close_carry(
    vault: Path,
    *,
    sprint: str,
    now: datetime,
    dry_run: bool,
    config_path: str | None,
) -> dict[str, Any] | None:
    """Close one carry review: unclarified replies and undecided proposals."""
    path = carry_commands.carry_path(vault, sprint)
    record = carry_commands.load_record(path)
    if record is None or record.get("closed_at"):
        return None
    context = review_commands.sprint_context(vault, sprint, config_path=config_path)
    zone = context["timezone"]
    local_now = now.astimezone(zone)
    schedule = carry_engine.schedule_from_context(context)
    at = _iso(local_now)
    unclarified = carry_engine.unclarified_task_ids(
        record, now=local_now, reply_deadline=schedule.reply_deadline
    )
    undecided = [
        str(proposal.get("task_id"))
        for proposal in record.get("proposals") or []
        if isinstance(proposal, Mapping)
        and str(proposal.get("decision") or "none") == "none"
    ]
    summary = {
        "sprint": sprint,
        "status": "dry_run" if dry_run else "closed",
        "unclarified": unclarified,
        "not_approved": undecided,
        "path": str(path),
    }
    if dry_run:
        return summary

    carry_engine.mark_unclarified(
        record,
        now=local_now,
        reply_deadline=schedule.reply_deadline,
        at=at,
        by=TICK_ACTOR,
        role=TICK_ACTOR,
    )
    for proposal in record.get("proposals") or []:
        if not isinstance(proposal, dict):
            continue
        if str(proposal.get("decision") or "none") != "none":
            continue
        proposal["decision"] = "not_approved"
        proposal["decided_by"] = TICK_ACTOR
        proposal["decided_at"] = at
        proposal["apply_status"] = "skipped"
        proposal["last_error"] = None
    record["closed_at"] = at
    record["closed_by"] = TICK_ACTOR
    record["updated_at"] = at
    record.setdefault("audit", []).append(
        carry_engine.audit_entry(
            record,
            at=at,
            by=TICK_ACTOR,
            role=TICK_ACTOR,
            action="carry.closed",
            detail=(
                f"{len(unclarified)} unclarified; {len(undecided)} not approved"
            ),
        )
    )
    carry_commands.save_record(vault, sprint, record)

    for task_id in unclarified:
        _set_carry_status(vault, sprint, task_id, "unclarified")
    for task_id in undecided:
        if task_id in unclarified:
            continue
        _set_carry_status(vault, sprint, task_id, "not_approved")
    return summary


def _mark_import_failure(vault: Path, sprint: str, message: str) -> None:
    """Record a failed successor import; the Jira carry itself is untouched."""
    path = carry_commands.carry_path(vault, sprint)
    record = carry_commands.load_record(path)
    if record is None:
        return
    record["vault_sync"] = "pending"
    record["import_error"] = str(message)
    record["updated_at"] = _iso(datetime.now(timezone.utc))
    carry_commands.save_record(vault, sprint, record)


def _set_carry_status(vault: Path, sprint: str, task_id: str, status: str) -> None:
    record = carry_commands.load_record(carry_commands.carry_path(vault, sprint))
    candidate = next(
        (
            item
            for item in (record or {}).get("candidates") or []
            if isinstance(item, Mapping) and str(item.get("task_id")) == task_id
        ),
        {},
    )
    developer = str(candidate.get("assignee") or "")
    if not developer:
        return
    found = carry_commands._draft_task(vault, sprint, developer, task_id)
    if found is None:
        return
    path, metadata, task = found
    block = task.get("carry") if isinstance(task.get("carry"), dict) else {}
    block["status"] = status
    block["apply_status"] = "skipped"
    task["carry"] = block
    carry_commands._save_draft(path, metadata, actor=TICK_ACTOR)


def expire_reviews(
    vault: Path,
    *,
    sprint: str,
    now: datetime,
    dry_run: bool,
    config_path: str | None,
) -> dict[str, Any] | None:
    try:
        result = review_commands.expire(
            vault,
            sprint=sprint,
            now_value=_iso(now),
            dry_run=dry_run,
            config_path=config_path,
        )
    except TaskError as exc:
        if exc.code == "REVIEW_NOT_FOUND":
            return None
        raise
    data = dict(result.data)
    return {
        "sprint": sprint,
        "status": "dry_run" if dry_run else "expired",
        "expired": data.get("expired") or [],
        "tasks": data.get("tasks") or [],
        "skipped": data.get("skipped"),
    }


def retry_writes(
    vault: Path,
    *,
    registry: Path,
    now: datetime,
    dry_run: bool,
    config_path: str | None,
    env: Mapping[str, str] | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Retry the one Jira writer on every sweep, not only the 00:05 tick.

    An accepted mid-sprint task must land in minutes, not wait for the next
    midnight. The writer is idempotent, so this is the same run the tick makes;
    a sprint that cannot write stays queued with its warning.
    """
    results: list[dict[str, Any]] = []
    warnings: list[str] = []
    for sprint in all_sprints(registry):
        name = str(sprint.get("name"))
        if str(sprint.get("status")) != "active":
            continue
        if str(sprint.get("method") or "scrum").lower() != "scrum":
            continue
        if not sprint.get("jira_sprint_id"):
            continue
        guard = feature.guard(vault, name)
        if not guard["new_flow_owns"]:
            continue
        try:
            result = write_commands.write(
                vault,
                sprint=name,
                dry_run=dry_run,
                config_path=config_path,
                env=dict(env) if env is not None else None,
                checkpoint_commit=False,
            )
            data = dict(result.data)
            results.append(
                {
                    "sprint": name,
                    "now": _iso(now),
                    "counts": data.get("counts") or {},
                    "results": data.get("results") or [],
                }
            )
        except TaskError as exc:
            warnings.append(
                language.failure(
                    f"{name}: writer retry failed ({exc.message})",
                    "نوشتن Jira را در تیک بعدی دوباره بررسی کنید؛ این خطا را به مدیر سیستم بگویید",
                    reader="operator",
                )
            )
    return results, warnings


def carry_import(
    vault: Path,
    *,
    sprint: str,
    now: datetime,
    dry_run: bool,
    config_path: str | None,
    env: Mapping[str, str] | None,
) -> dict[str, Any] | None:
    record = carry_commands.load_record(carry_commands.carry_path(vault, sprint))
    if record is None:
        return None
    if record.get("imported_into"):
        return None
    context = review_commands.sprint_context(vault, sprint, config_path=config_path)
    successor = carry_commands._successor_context(vault, context, config_path)
    imports = [
        item for item in record.get("imports") or [] if isinstance(item, Mapping)
    ]
    if successor is None:
        if any(item.get("status") == "deferred" for item in imports):
            return None
    else:
        target = str(successor.get("name"))
        if any(str(item.get("sprint")) == target for item in imports):
            return None
    result = carry_commands.import_carry(
        vault,
        sprint=sprint,
        actor=TICK_ACTOR,
        now_value=_iso(now),
        dry_run=dry_run,
        config_path=config_path,
        env=dict(env) if env is not None else None,
    )
    if not dry_run and record.get("vault_sync") == "pending":
        fresh = carry_commands.load_record(carry_commands.carry_path(vault, sprint))
        if fresh is not None:
            fresh["vault_sync"] = "done"
            fresh["import_error"] = None
            carry_commands.save_record(vault, sprint, fresh)
    data = dict(result.data)
    return {
        "sprint": sprint,
        "status": data.get("status"),
        "successor": data.get("successor"),
        "imported": data.get("imported") or [],
        "skipped": data.get("skipped") or [],
    }


# ── Announcements and anomalies ─────────────────────────────────────────────


def _hours_text(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    return f"{int(number)}h" if number.is_integer() else f"{number}h"


def _start_summary(vault: Path, sprint_name: str) -> dict[str, Any]:
    """The task-bearing half of the start announcement (D17)."""
    count = 0
    hours = 0.0
    carried = 0
    for metadata in review_commands.load_drafts(vault, sprint_name).values():
        for task in metadata.get("tasks") or []:
            if not isinstance(task, Mapping) or task.get("state") == "cancelled":
                continue
            if task.get("origin") == "carried":
                carried += 1
            if task.get("state") in ("approved", "written"):
                count += 1
                value = task.get("hours_needed")
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    hours += float(value)
    return {"approved": count, "hours": round(hours, 6), "carried": carried}


def render_start(
    sprint: Mapping[str, Any], summary: Mapping[str, Any] | None = None
) -> str:
    goal = str(sprint.get("goal") or "").strip() or "—"
    text = (
        f"🏁 **اسپرینت {sprint.get('number')} — {sprint.get('name')}** فعال شد\n"
        f"{_display_range(sprint.get('start_date'), sprint.get('end_date'))}\n"
        f"**هدف:** {goal}"
    )
    if summary is not None:
        text += (
            f"\n**تسک‌ها:** {int(summary.get('approved') or 0)} تأییدشده/نوشته‌شده · "
            f"{_hours_text(summary.get('hours') or 0)}"
        )
        carried = int(summary.get("carried") or 0)
        if carried:
            text += f" · {carried} منتقل‌شده از قبل"
    return text


def render_end(sprint: Mapping[str, Any], totals: Mapping[str, Any] | None = None) -> str:
    text = (
        f"✅ **اسپرینت {sprint.get('number')} — {sprint.get('name')}** پایان یافت\n"
        f"بازه برنامه‌ریزی‌شده: {_display_range(sprint.get('start_date'), sprint.get('end_date'))}"
    )
    if totals is not None:
        try:
            summary = metrics_engine.render_team_summary(totals)
        except TaskError:
            summary = ""
        if summary:
            text += f"\n{summary}"
    return text


def render_rollover(old: Mapping[str, Any], new: Mapping[str, Any]) -> str:
    keys = [
        str(key) for key in new.get("carried_task_keys") or [] if str(key).strip()
    ]
    carried = ", ".join(keys) if keys else "—"
    goal = str(new.get("goal") or "").strip() or "تعیین نشده — ادمین می‌تواند به‌روزرسانی کند."
    return (
        f"🔄 **انتقال اسپرینت: {old.get('name')} → {new.get('name')}**\n"
        f"{old.get('name')} در {_display_date(old.get('end_date'))} پایان یافت. اسپرینت بعدی "
        f"زمان‌بندی نشده بود، پس **{new.get('name')}** خودکار شروع شد — "
        f"{_display_range(new.get('start_date'), new.get('end_date'))}.\n"
        f"**روش:** {new.get('method') or 'scrum'}\n"
        f"**منتقل‌شده:** {len(keys)} تسک ناتمام — {carried}.\n"
        f"**هدف:** {goal}"
    )


def render_rollover_admin(old: Mapping[str, Any], new: Mapping[str, Any]) -> str:
    keys = [
        str(key) for key in new.get("carried_task_keys") or [] if str(key).strip()
    ]
    return (
        f"⚠️ انتقال اسپرینت: {old.get('name')} پایان یافت و اسپرینت بعدی وجود نداشت. "
        f"**{new.get('name')}** را ساختم ({_display_range(new.get('start_date'), new.get('end_date'))}؛ "
        f"{new.get('method') or 'scrum'}) و "
        f"{len(keys)} تسک را منتقل کردم. لطفاً هدف و اسپرینت Jira را بررسی کنید."
    )


def _announce_ready(sprint: Mapping[str, Any]) -> bool:
    if str(sprint.get("method") or "scrum").lower() != "scrum":
        return True
    return bool(sprint.get("jira_sprint_id"))


def _mark_announced(registry: Path, number: Any, event: str, tz_name: str) -> None:
    _registry_cli(
        ["mark-announced", "--number", str(number), "--event", event],
        registry,
        timezone_name_value=tz_name,
    )


def _end_totals(vault: Path, sprint: str, now: datetime) -> Mapping[str, Any] | None:
    """Aggregate totals for the end post; below the floor renders nothing."""
    # Broad on purpose: a close announcement is already committed to its own
    # flow, and any read failure (config, log, floor) only means this optional
    # end summary is omitted; it must never fail the tick that posts the rest.
    try:
        return metrics_engine.digest_totals(vault, sprint, now=now)
    except Exception:  # noqa: BLE001 - the announcement never fails on metrics
        return None


def _team_failure_text(what: str, channel: str, error: str) -> str:
    return language.failure(
        f"the team post for {what} failed on channel {channel!r}: {error}",
        "عضویت ربات در کانال تیم و مقدار `MM_TEAM_CHANNEL` را بررسی کنید؛ "
        "تیک بعدی دوباره تلاش می‌کند و جای دیگری ارسال نمی‌شود",
        reader="operator",
    )


def _dm_admins_about_team(
    transport: Any,
    admins: Sequence[str],
    *,
    what: str,
    error: str,
    env: Mapping[str, str] | None,
) -> list[dict[str, Any]]:
    """Tell every admin a team post failed; a failed DM is reported, not hidden."""
    channel = str((env or {}).get("MM_TEAM_CHANNEL") or "team")
    text = _team_failure_text(what, channel, error)
    results: list[dict[str, Any]] = []
    for admin in admins:
        dm: dict[str, Any] = {"recipient": admin, "status": "sent"}
        try:
            post = transport.send_dm(admin, text)
            dm["message_id"] = post.get("id")
        except mattermost.MattermostUnavailable as exc:
            dm.update(status="failed", error=str(exc))
        results.append(dm)
    return results


def _scope_state(env: Mapping[str, str] | None) -> dict[str, Any]:
    """Read the entrypoint's persisted Mattermost scope state, best-effort."""
    source = env or {}
    home = str(source.get("HERMES_HOME") or "/home/hermes/.hermes")
    path = Path(
        str(source.get("NABAT_SCOPE_STATE_PATH") or os.path.join(home, "mattermost_scope.json"))
    )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, Mapping) else {}


def _join_failure_anomalies(env: Mapping[str, str] | None) -> list[dict[str, Any]]:
    """A startup auto-join failure surfaces in this tick, never only in stderr."""
    failures = _scope_state(env).get("join_failures") or []
    anomalies: list[dict[str, Any]] = []
    for failure in failures:
        if not isinstance(failure, Mapping):
            continue
        channel = str(failure.get("channel") or "")
        anomalies.append(
            {
                "type": "team_channel_unavailable",
                "sprint": None,
                "message": f"کانال تیم «{channel}» در دسترس نیست ({failure.get('error') or 'پیوستن ناموفق بود'})",
                "next": "ادمین باید عضویت ربات و `MM_TEAM_CHANNEL` را بررسی کند؛ هیچ پستی جایگزین نمی‌شود",
            }
        )
    return anomalies


def announce(
    vault: Path,
    *,
    registry: Path,
    tick_result: Mapping[str, Any],
    now: datetime,
    tz_name: str,
    dry_run: bool,
    transport: Any,
    env: Mapping[str, str] | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Post rollover/start/end templates and mark each announced one."""
    entries = all_sprints(registry)
    by_name = {str(sprint.get("name")): sprint for sprint in entries}
    plan: list[dict[str, Any]] = []
    warnings: list[str] = []
    handled: set[tuple[str, str]] = set()

    for rollover in tick_result.get("rollovers") or []:
        if not isinstance(rollover, Mapping):
            continue
        old = rollover.get("old") if isinstance(rollover.get("old"), Mapping) else {}
        new = rollover.get("new") if isinstance(rollover.get("new"), Mapping) else {}
        old_live = by_name.get(str(old.get("name"))) or dict(old)
        new_live = by_name.get(str(new.get("name"))) or dict(new)
        if not _announce_ready(new_live):
            plan.append(
                {
                    "event": "rollover",
                    "sprint": new_live.get("name"),
                    "status": "skipped",
                    "reason": "awaiting_jira_migration",
                }
            )
            continue
        item = {
            "event": "rollover",
            "sprint": new_live.get("name"),
            "old": old_live.get("name"),
            "status": "planned",
        }
        if not dry_run:
            try:
                post = transport.send_team(render_rollover(old_live, new_live))
                item.update(status="sent", message_id=post.get("id"))
                _mark_announced(registry, old_live.get("number"), "end", tz_name)
                _mark_announced(registry, new_live.get("number"), "start", tz_name)
                handled.add((str(old_live.get("name")), "end"))
                handled.add((str(new_live.get("name")), "start"))
            except mattermost.MattermostUnavailable as exc:
                item.update(status="failed", error=str(exc))
                warnings.append(
                    language.failure(
                        f"the rollover announcement failed: {exc}",
                        "عضویت ربات در کانال تیم و مقدار `MM_TEAM_CHANNEL` را بررسی کنید؛ "
                        "تیک بعدی دوباره تلاش می‌کند",
                        reader="operator",
                    )
                )
                item["admins_notified"] = _dm_admins_about_team(
                    transport,
                    rbac.admins(dict(env) if env is not None else None),
                    what=f"rollover {old_live.get('name')} → {new_live.get('name')}",
                    error=str(exc),
                    env=env,
                )
        admins = rbac.admins(dict(env) if env is not None else None)
        dms: list[dict[str, Any]] = []
        for admin in admins:
            dm = {"recipient": admin, "status": "planned" if dry_run else "sent"}
            if not dry_run:
                try:
                    post = transport.send_dm(
                        admin, render_rollover_admin(old_live, new_live)
                    )
                    dm["message_id"] = post.get("id")
                except mattermost.MattermostUnavailable as exc:
                    dm.update(status="failed", error=str(exc))
                    warnings.append(
                        language.failure(
                            f"rollover DM to {admin} failed: {exc}",
                            "پنجره پیام خصوصی و اتصال Mattermost را بررسی کنید؛ "
                            "این خطا را به مدیر سیستم بگویید",
                            reader="operator",
                        )
                    )
            dms.append(dm)
        item["admins"] = dms
        plan.append(item)

    for pending in tick_result.get("pending_announcements") or []:
        if not isinstance(pending, Mapping):
            continue
        sprint = pending.get("sprint") if isinstance(pending.get("sprint"), Mapping) else {}
        name = str(sprint.get("name") or "")
        event = str(pending.get("event") or "")
        if (name, event) in handled:
            continue
        live = by_name.get(name) or dict(sprint)
        item = {"event": event, "sprint": name, "status": "planned"}
        if event == "start" and not _announce_ready(live):
            item.update(status="skipped", reason="awaiting_jira_migration")
            plan.append(item)
            continue
        if event == "start" and str(live.get("origin") or "") == "auto-rollover":
            old_name = str(live.get("carried_from") or "")
            old_live = by_name.get(old_name) or {"name": old_name}
            item["event"] = "rollover"
            item["old"] = old_name
            text = render_rollover(old_live, live)
        elif event == "start":
            text = render_start(live, _start_summary(vault, name))
        else:
            text = render_end(live, _end_totals(vault, name, now))
        if not dry_run:
            try:
                post = transport.send_team(text)
                item.update(status="sent", message_id=post.get("id"))
                _mark_announced(registry, live.get("number"), event, tz_name)
            except mattermost.MattermostUnavailable as exc:
                item.update(status="failed", error=str(exc))
                warnings.append(
                    language.failure(
                        f"{event} announcement for {name} failed: {exc}",
                        "عضویت ربات در کانال تیم و مقدار `MM_TEAM_CHANNEL` را بررسی کنید؛ "
                        "تیک بعدی دوباره تلاش می‌کند",
                        reader="operator",
                    )
                )
                item["admins_notified"] = _dm_admins_about_team(
                    transport,
                    rbac.admins(dict(env) if env is not None else None),
                    what=f"{event} {name}",
                    error=str(exc),
                    env=env,
                )
        plan.append(item)
    return plan, warnings


def collect_anomalies(
    *,
    tick_result: Mapping[str, Any],
    registry_entries: Sequence[Mapping[str, Any]],
    conflicts: Sequence[Mapping[str, Any]],
    migrations: Sequence[Mapping[str, Any]],
    writer_results: Sequence[Mapping[str, Any]],
    announcement_plan: Sequence[Mapping[str, Any]],
    extra: Iterable[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    anomalies: list[dict[str, Any]] = [
        dict(item)
        for item in tick_result.get("anomalies") or []
        if isinstance(item, Mapping)
    ]
    anomalies.extend(dict(item) for item in conflicts)
    for migration in migrations:
        if str(migration.get("status")) == "failed":
            anomalies.append(
                {
                    "type": "jira_migration_failed",
                    "sprint": migration.get("sprint"),
                    "number": migration.get("number"),
                    "message": migration.get("error"),
                    "next": "تیک بعدی دوباره تلاش می‌کند؛ تسک‌ها تأییدشده می‌مانند",
                }
            )
    for result in writer_results:
        counts = result.get("counts") or {}
        failed = sum(
            int(counts.get(name) or 0)
            for name in ("failed", "blocked", "partial", "gated")
        )
        if failed:
            anomalies.append(
                {
                    "type": "writer_incomplete",
                    "sprint": result.get("sprint"),
                    "message": f"{failed} تسک نوشته نشد",
                    "next": "تیک بعدی فقط تسک‌های ناموفق را دوباره می‌نویسد",
                }
            )
    for item in announcement_plan:
        if str(item.get("status")) == "failed":
            anomalies.append(
                {
                    "type": "announcement_failed",
                    "sprint": item.get("sprint"),
                    "message": item.get("error"),
                    "next": "کلید خاموش می‌ماند و تیک بعدی دوباره تلاش می‌کند",
                }
            )
    anomalies.extend(dict(item) for item in extra)
    open_sprints = [
        sprint
        for sprint in registry_entries
        if str(sprint.get("status")) in ("active", "planned")
    ]
    if not open_sprints:
        anomalies.append(
            {
                "type": "no_open_sprint",
                "message": "هیچ اسپرینت فعال یا برنامه‌ریزی‌شده‌ای نیست؛ این تیک کاری انجام نداد",
                "next": "اسپرینت بعدی را با sprint-lifecycle بسازید",
            }
        )
    return anomalies


def fingerprint(anomalies: Sequence[Mapping[str, Any]]) -> str:
    import hashlib

    payload = json.dumps(
        [
            {
                "type": item.get("type"),
                "sprint": item.get("sprint") or item.get("name"),
                "message": item.get("message"),
            }
            for item in anomalies
        ],
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def post_anomalies(
    transport: Any,
    anomalies: Sequence[Mapping[str, Any]],
    *,
    now: datetime,
    dry_run: bool,
) -> dict[str, Any]:
    if not anomalies:
        return {"status": "none", "count": 0}
    lines = [f"Nabat · تیک چرخه عمر {language.format_date(now.date())} — ایرادها:"]
    for item in anomalies:
        where = item.get("sprint") or item.get("name") or ""
        lines.append(
            f"- {item.get('type')}"
            + (f" · {where}" if where else "")
            + (f": {item.get('message')}" if item.get("message") else "")
            + (f" بعدی: {item.get('next')}" if item.get("next") else "")
        )
    text = "\n".join(lines)
    if dry_run:
        return {"status": "planned", "count": len(anomalies), "text": text}
    try:
        post = transport.send_report(text)
    except mattermost.MattermostUnavailable as exc:
        return {"status": "failed", "count": len(anomalies), "error": str(exc)}
    return {"status": "sent", "count": len(anomalies), "message_id": post.get("id")}


# ── One commit for the tick ─────────────────────────────────────────────────


def _git(vault: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(vault), *args], capture_output=True, text=True
    )


def commit_tick(vault: Path, *, now: datetime) -> dict[str, Any]:
    """Stage the tick's vault changes, commit once, and push without force."""
    vault = Path(vault)
    result: dict[str, Any] = {"status": "skipped", "commit": None, "push": None}
    if not (vault / ".git").exists():
        result["reason"] = "not_a_git_repo"
        return result
    paths = [
        name
        for name in ("01_Sprints", "02_Daily_Reports")
        if (vault / name).exists()
    ]
    staged = (
        _git(vault, "add", "-A", "--", *paths)
        if paths
        else _git(vault, "add", "-A")
    )
    if staged.returncode != 0:
        result.update(status="failed", error=staged.stderr.strip())
        return result
    status = _git(vault, "status", "--porcelain")
    if status.stdout.strip():
        message = language.vault_commit(
            "lifecycle", action="تیک", day=now.date()
        )
        committed = _git(vault, "commit", "-m", message)
        if committed.returncode != 0:
            result.update(status="failed", error=committed.stderr.strip())
            return result
        sha = _git(vault, "rev-parse", "HEAD").stdout.strip()
        result.update(status="committed", commit=sha, message=message)
    else:
        result["status"] = "nothing_to_commit"

    upstream = _git(vault, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if upstream.returncode != 0:
        result["push"] = "no_upstream"
        return result
    unpushed = _git(vault, "rev-list", "--count", "@{u}..HEAD")
    if unpushed.returncode == 0 and unpushed.stdout.strip() in ("", "0"):
        result["push"] = "up_to_date"
        return result
    pushed = _git(vault, "push")
    if pushed.returncode != 0:
        result["push"] = "failed"
        result["push_error"] = pushed.stderr.strip() or pushed.stdout.strip()
        return result
    result["push"] = "pushed"
    return result


# ── The tick ────────────────────────────────────────────────────────────────


def run(
    vault: Path,
    *,
    now: datetime,
    dry_run: bool = False,
    config_path: str | None = None,
    env: Mapping[str, str] | None = None,
    registry: str | Path | None = None,
    catch_up: bool = False,
) -> dict[str, Any]:
    """Run one lifecycle tick; the caller owns the feature switch.

    Returns a plain data dictionary. A held global lock returns
    ``{"locked": True}`` without touching anything.
    """
    vault = Path(vault)
    source = dict(env) if env is not None else dict(os.environ)
    tz_name = timezone_name(vault, config_path)
    zone = sprint_timezone(vault, config_path)
    local_now = now.astimezone(zone)
    reg = configfile.sprint_registry_path(
        Path(vault), config_path, str(registry) if registry else None
    )
    config = writer.load_config(vault, config_path)
    bridge = mattermost.transport_for(source)
    jira = writer.transport_for(source)
    previous = read_state(vault)

    lock: locking.FileLock | None = None
    if not dry_run:
        lock = locking.FileLock(lock_path(vault), timeout=0)
        try:
            lock.acquire()
        except LockTimeout:
            return {
                "locked": True,
                "now": _iso(local_now),
                "reason": "another scheduler holds the global lock",
            }
    try:
        return _run_locked(
            vault,
            now=local_now,
            dry_run=dry_run,
            config_path=config_path,
            env=source,
            registry=reg,
            tz_name=tz_name,
            zone=zone,
            config=config,
            transport=bridge,
            jira=jira,
            previous=previous,
        )
    finally:
        if lock is not None:
            lock.release()


def _run_locked(
    vault: Path,
    *,
    now: datetime,
    dry_run: bool,
    config_path: str | None,
    env: Mapping[str, str],
    registry: Path,
    tz_name: str,
    zone: Any,
    config: writer.WriterConfig,
    transport: Any,
    jira: Any,
    previous: Mapping[str, Any],
) -> dict[str, Any]:
    warnings: list[str] = []
    extra_anomalies: list[dict[str, Any]] = _join_failure_anomalies(env)

    # 1. Registry transition (the one rule owner).
    try:
        tick_result = registry_tick(
            registry, now=now, tz_name=tz_name, dry_run=dry_run
        )
    except TaskError as exc:
        warnings.append(exc.message)
        extra_anomalies.append(
            {
                "type": "registry_tick_failed",
                "code": exc.code,
                "message": exc.message,
                "next": "تیک بعدی دوباره تلاش می‌کند؛ چیز دیگری اجرا نشد",
            }
        )
        data = {
            "now": _iso(now),
            "today": now.date().isoformat(),
            "mode": RESULT_DRY if dry_run else RESULT_PARTIAL,
            "locked": False,
            "catch_up": bool(_catch_up_flag(previous, now)),
            "registry": {"transitions": [], "anomalies": []},
            "carry_close": [],
            "review_expire": [],
            "contest_expire": [],
            "migration": [],
            "writer": [],
            "awaiting_consent": [],
            "carry_import": [],
            "metrics_snapshot": [],
            "announcements": [],
            "anomalies": extra_anomalies,
            "anomaly_post": post_anomalies(
                transport, extra_anomalies, now=now, dry_run=dry_run
            ),
            "commit": {"status": "skipped", "reason": "registry_failed"},
            "state": previous,
            "warnings": warnings,
        }
        return data

    entries = all_sprints(registry)
    conflicts = active_conflicts(entries)
    conflict = bool(conflicts)
    transitions = [
        item for item in tick_result.get("transitions") or [] if isinstance(item, Mapping)
    ]
    completed_now = [
        str(item.get("name")) for item in transitions if str(item.get("to")) == "completed"
    ]

    # 2. Carry close and review expiry for every completed sprint, including
    #    one a previous tick crashed before closing (idempotent).
    carry_closed: list[dict[str, Any]] = []
    reviews_expired: list[dict[str, Any]] = []
    contests_expired: list[dict[str, Any]] = []
    for sprint in entries:
        if str(sprint.get("status")) != "completed":
            continue
        name = str(sprint.get("name"))
        try:
            closed = close_carry(
                vault,
                sprint=name,
                now=now,
                dry_run=dry_run,
                config_path=config_path,
            )
            if closed is not None:
                carry_closed.append(closed)
        except TaskError as exc:
            warnings.append(f"{name}: بستن بازبینی انتقال ناموفق ماند؛ {exc.message}")
            extra_anomalies.append(
                {
                    "type": "carry_close_failed",
                    "sprint": name,
                    "message": exc.message,
                    "next": "تیک بعدی دوباره تلاش می‌کند",
                }
            )
        try:
            expired = expire_reviews(
                vault,
                sprint=name,
                now=now,
                dry_run=dry_run,
                config_path=config_path,
            )
            if expired is not None:
                reviews_expired.append(expired)
        except TaskError as exc:
            warnings.append(f"{name}: بستن بازبینی منقضی ناموفق ماند؛ {exc.message}")
            extra_anomalies.append(
                {
                    "type": "review_expire_failed",
                    "sprint": name,
                    "message": exc.message,
                    "next": "تیک بعدی دوباره تلاش می‌کند",
                }
            )

        # A contest left open at sprint close expires; the decline stands.
        try:
            contests_expired.append(
                peer_commands.expire_contests(
                    vault,
                    sprint=name,
                    now_value=_iso(now),
                    dry_run=dry_run,
                    notify=not dry_run,
                    config_path=config_path,
                    env=env,
                )
            )
        except TaskError as exc:
            warnings.append(f"{name}: انقضای اعتراض ناموفق ماند؛ {exc.message}")
            extra_anomalies.append(
                {
                    "type": "contest_expire_failed",
                    "sprint": name,
                    "message": exc.message,
                    "next": "تیک بعدی دوباره تلاش می‌کند",
                }
            )

    # 3. Jira migration for every planned/active scrum sprint without a Jira
    #    sprint. A failure skips that sprint's writer and stays queued.
    migrations: list[dict[str, Any]] = []
    failed_sprints: set[str] = set()
    if not conflict:
        for item in tick_result.get("pending_jira_migrations") or []:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name"))
            result = migrate_sprint(
                vault,
                entry=item,
                registry=registry,
                config=config,
                transport=jira,
                now=now,
                zone=zone,
                dry_run=dry_run,
            )
            migrations.append(result)
            if str(result.get("status")) == "failed":
                failed_sprints.add(name)

    # 4. Writer for every active scrum sprint whose migration succeeded. The
    #    writer is idempotent, so this also retries an earlier partial run.
    writer_results: list[dict[str, Any]] = []
    if not conflict:
        entries = all_sprints(registry)
        for sprint in entries:
            name = str(sprint.get("name"))
            if str(sprint.get("status")) != "active":
                continue
            if str(sprint.get("method") or "scrum").lower() != "scrum":
                continue
            if name in failed_sprints:
                continue
            if not sprint.get("jira_sprint_id"):
                continue
            guard = feature.guard(vault, name)
            if not guard["new_flow_owns"]:
                writer_results.append(
                    {
                        "sprint": name,
                        "counts": {},
                        "results": [],
                        "skipped": {
                            "reason": "below_cutover"
                            if guard.get("mode") == "live"
                            else "legacy_sprint_kickoff",
                            "owner": guard["owner"],
                            "cutover_sprint_number": guard.get(
                                "cutover_sprint_number"
                            ),
                        },
                    }
                )
                continue
            try:
                result = write_commands.write(
                    vault,
                    sprint=name,
                    dry_run=dry_run,
                    config_path=config_path,
                    env=dict(env),
                    checkpoint_commit=False,
                )
                data = dict(result.data)
                writer_results.append(
                    {
                        "sprint": name,
                        "counts": data.get("counts") or {},
                        "results": data.get("results") or [],
                    }
                )
            except TaskError as exc:
                warnings.append(f"{name}: نوشتن تسک ناموفق ماند؛ {exc.message}")
                extra_anomalies.append(
                    {
                        "type": "writer_failed",
                        "sprint": name,
                        "message": exc.message,
                        "next": "تیک بعدی دوباره تلاش می‌کند",
                    }
                )

    # 4b. The 00:05 awaiting-consent nudge for sprint-start (primary) batches.
    #     It is the only message allowed outside preferred windows; mid-sprint
    #     proposals are nudged at 09:00/17:00 by the sweep, never at 00:05.
    awaiting_consent: list[dict[str, Any]] = []
    try:
        from .commands import scheduler as scheduler_commands

        awaiting_consent, nudge_warnings = scheduler_commands.deliver_awaiting_consent(
            vault,
            now=now,
            dry_run=dry_run,
            config_path=config_path,
            env=env,
            transport=transport,
        )
        warnings.extend(nudge_warnings)
    except TaskError as exc:
        warnings.append(f"یادآوری تأیید مسئول ناموفق ماند؛ {exc.message}")
        extra_anomalies.append(
            {
                "type": "awaiting_consent_failed",
                "message": exc.message,
                "next": "پویش 09:00 دوباره تلاش می‌کند",
            }
        )

    # 5. Carry import into the successor Draft (or awaiting_next_sprint).
    carry_imports: list[dict[str, Any]] = []
    for sprint in entries:
        if str(sprint.get("status")) != "completed":
            continue
        name = str(sprint.get("name"))
        try:
            imported = carry_import(
                vault,
                sprint=name,
                now=now,
                dry_run=dry_run,
                config_path=config_path,
                env=env,
            )
            if imported is not None:
                carry_imports.append(imported)
        except TaskError as exc:
            warnings.append(f"{name}: ورود تسک‌های منتقل‌شده ناموفق ماند؛ {exc.message}")
            _mark_import_failure(vault, name, exc.message)
            extra_anomalies.append(
                {
                    "type": "carry_import_failed",
                    "sprint": name,
                    "message": exc.message,
                    "next": "تیک بعدی دوباره تلاش می‌کند؛ انتقال Jira دست‌نخورده است",
                }
            )

    # 6. Announcements, but never for a sprint whose migration is missing.
    announcement_plan: list[dict[str, Any]] = []
    if not conflict:
        try:
            announcement_plan, announce_warnings = announce(
                vault,
                registry=registry,
                tick_result=tick_result,
                now=now,
                tz_name=tz_name,
                dry_run=dry_run,
                transport=transport,
                env=env,
            )
            warnings.extend(announce_warnings)
        except TaskError as exc:
            warnings.append(f"ارسال اعلان‌ها ناموفق ماند: {exc.message}")
            extra_anomalies.append(
                {
                    "type": "announcement_failed",
                    "message": exc.message,
                    "next": "تیک بعدی دوباره تلاش می‌کند",
                }
            )

    # 7. Immutable close snapshot: one per completed sprint, after every close
    #    event and before the tick's single commit. A second write is refused;
    #    a sprint with no events writes nothing.
    snapshots: list[dict[str, Any]] = []
    for sprint in all_sprints(registry):
        if str(sprint.get("status")) != "completed":
            continue
        name = str(sprint.get("name"))
        try:
            snapshot_result = metrics_engine.write_snapshot(
                vault,
                sprint=name,
                now=_iso(now),
                transport=jira,
                dry_run=dry_run,
            )
            for warning in snapshot_result.get("warnings") or []:
                warnings.append(f"{name}: {warning}")
            snapshots.append(snapshot_result)
        except TaskError as exc:
            if exc.code == "SNAPSHOT_ALREADY_WRITTEN":
                continue
            warnings.append(f"{name}: ثبت تصویر متریک ناموفق ماند؛ {exc.message}")
            extra_anomalies.append(
                {
                    "type": "metrics_snapshot_failed",
                    "sprint": name,
                    "message": exc.message,
                    "next": "تیک بعدی دوباره تلاش می‌کند؛ رکورد vault تغییر نکرده است",
                }
            )

    # 8. Anomalies: registry + conflicts + step failures, posted only when the
    #    set changes so a persistent conflict is not re-posted every tick.
    anomalies = collect_anomalies(
        tick_result=tick_result,
        registry_entries=all_sprints(registry),
        conflicts=conflicts,
        migrations=migrations,
        writer_results=writer_results,
        announcement_plan=announcement_plan,
        extra=extra_anomalies,
    )
    digest = fingerprint(anomalies)
    already_posted = (
        str(previous.get("last_anomaly_fingerprint") or "") == digest
        and bool(anomalies)
    )
    if already_posted:
        anomaly_post = {"status": "unchanged", "count": len(anomalies)}
    else:
        anomaly_post = post_anomalies(
            transport, anomalies, now=now, dry_run=dry_run
        )
        join_failures = [
            item
            for item in anomalies
            if str(item.get("type")) == "team_channel_unavailable"
        ]
        if join_failures and not dry_run:
            join_dms = _dm_admins_about_team(
                transport,
                rbac.admins(dict(env) if env is not None else None),
                what="startup channel join",
                error="; ".join(str(item.get("message")) for item in join_failures),
                env=env,
            )
            if any(dm.get("status") == "failed" for dm in join_dms):
                warnings.append("پیام خصوصی خطای کانال تیم ارسال نشد")
        if anomaly_post.get("status") == "failed":
            warnings.append(f"ارسال اعلان ایرادها ناموفق ماند: {anomaly_post.get('error')}")
            extra_anomalies.append(
                {
                    "type": "anomaly_post_failed",
                    "message": anomaly_post.get("error"),
                    "next": "تیک بعدی دوباره تلاش می‌کند",
                }
            )

    partial = bool(failed_sprints) or any(
        str(item.get("status")) == "failed" for item in announcement_plan
    ) or any(
        str(item.get("status")) == "failed"
        for item in (anomaly_post,)
    ) or bool(
        [
            result
            for result in writer_results
            if sum(
                int((result.get("counts") or {}).get(name) or 0)
                for name in ("failed", "blocked", "partial", "gated")
            )
        ]
    )
    result_name = (
        RESULT_DRY
        if dry_run
        else (RESULT_PARTIAL if partial or extra_anomalies else RESULT_OK)
    )

    data: dict[str, Any] = {
        "now": _iso(now),
        "today": now.date().isoformat(),
        "mode": result_name,
        "locked": False,
        "catch_up": bool(_catch_up_flag(previous, now)),
        "registry": {
            "transitions": transitions,
            "rollovers": tick_result.get("rollovers") or [],
            "pending_announcements": tick_result.get("pending_announcements") or [],
            "anomalies": tick_result.get("anomalies") or [],
        },
        "carry_close": carry_closed,
        "review_expire": reviews_expired,
        "contest_expire": contests_expired,
        "migration": migrations,
        "writer": writer_results,
        "awaiting_consent": awaiting_consent,
        "carry_import": carry_imports,
        "metrics_snapshot": snapshots,
        "announcements": announcement_plan,
        "anomalies": anomalies,
        "anomaly_post": anomaly_post,
        "commit": {"status": "skipped", "reason": "dry_run"} if dry_run else {},
        "state": {},
        "warnings": warnings,
    }

    if dry_run:
        return data

    # 9. Scheduler state, then one commit for the whole tick.
    state = {
        "schema_version": STATE_SCHEMA,
        "last_tick_at": _iso(now),
        "last_tick_result": result_name,
        "last_sweep_at": previous.get("last_sweep_at"),
        "last_sweep_result": previous.get("last_sweep_result"),
        "late_tick_minutes": late_minutes(previous, now),
        "last_anomaly_fingerprint": (
            digest
            if anomalies and anomaly_post.get("status") in ("sent", "unchanged")
            else previous.get("last_anomaly_fingerprint")
        ),
        "last_anomaly_at": (
            _iso(now)
            if anomalies and anomaly_post.get("status") in ("sent", "unchanged")
            else previous.get("last_anomaly_at")
        ),
    }
    try:
        write_state(vault, state)
    except OSError as exc:
        warnings.append(f"پرونده وضعیت زمان‌بند نوشته نشد ({exc})")
    data["state"] = state
    data["commit"] = commit_tick(vault, now=now)
    if data["commit"].get("status") == "failed" or data["commit"].get("push") == "failed":
        warnings.append(
            "کامیت یا پوش تیک ناموفق ماند؛ تغییر vault محلی است و تیک بعدی دوباره تلاش می‌کند"
        )
    return data


def _catch_up_flag(previous: Mapping[str, Any], now: datetime) -> bool:
    return is_stale(previous, now)


# ── Catch-up decisions ──────────────────────────────────────────────────────


def due_planned_sprints(registry: Path, today: date) -> list[dict[str, Any]]:
    due: list[dict[str, Any]] = []
    for sprint in all_sprints(registry):
        if str(sprint.get("status")) != "planned":
            continue
        start = _sprint_date(sprint.get("start_date"))
        end = _sprint_date(sprint.get("end_date"))
        if start is None or end is None:
            continue
        if sprint_window.contains(start, end, today):
            due.append(sprint)
    return due


def catch_up_decision(
    vault: Path,
    *,
    now: datetime,
    registry: Path,
    from_sweep: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """Decide whether a catch-up tick is due and record why."""
    previous = read_state(vault)
    if not previous.get("last_tick_at"):
        if from_sweep:
            return False, {"reason": "no_tick_state", "source": "sweep"}
        return True, {"reason": "missing_last_tick", "stale": True}
    if not is_stale(previous, now):
        return False, {
            "reason": "fresh",
            "last_tick_at": previous.get("last_tick_at"),
        }
    if from_sweep:
        due = due_planned_sprints(registry, now.date())
        if not due:
            return False, {
                "reason": "no_due_planned_sprint",
                "last_tick_at": previous.get("last_tick_at"),
            }
        return True, {
            "reason": "stale_with_due_planned_sprint",
            "sprints": [str(sprint.get("name")) for sprint in due],
        }
    return True, {"reason": "stale", "last_tick_at": previous.get("last_tick_at")}


__all__ = (
    "GLOBAL_LOCK_RELATIVE",
    "STATE_RELATIVE",
    "active_conflicts",
    "announce",
    "catch_up_decision",
    "close_carry",
    "collect_anomalies",
    "commit_tick",
    "due_planned_sprints",
    "expire_reviews",
    "is_stale",
    "late_minutes",
    "lock_path",
    "migrate_sprint",
    "read_state",
    "registry_tick",
    "retry_writes",
    "run",
    "state_path",
    "sprint_timezone",
    "timezone_name",
    "write_state",
)
