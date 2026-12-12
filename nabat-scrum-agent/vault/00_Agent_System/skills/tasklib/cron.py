"""Declarative cron ownership.

``nabat.schedules`` is the only cron definition. This module maps each desired
job to the Hermes job store, creates the missing ones, edits schedule, prompt or
skill drift in place, and removes only the jobs a previous reconcile recorded as
managed. Unmanaged jobs are never touched.

The reconcile is idempotent: the four shipped jobs keep their names and
expressions, so the first run on an existing container is a no-op. Managed job
names live in ``$HERMES_HOME/nabat/managed-crons.json``; the job records
themselves live in ``$HERMES_HOME/cron/jobs.json``. The gateway binary is the
only writer (``hermes cron create/edit/remove``), so a failed edit leaves the
old job intact and the next reconcile retries it.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Mapping, Sequence

from .errors import TaskError

MANAGED_RELATIVE = Path("nabat") / "managed-crons.json"


class CronError(TaskError):
    """Cron reconcile could not read the Hermes store or run a job mutation."""

    code = "CRON_RECONCILE_FAILED"
    reader = "operator"


def hermes_home(env: Mapping[str, str] | None = None) -> Path:
    source = env if env is not None else os.environ
    configured = str(source.get("HERMES_HOME") or "").strip()
    return Path(configured).expanduser() if configured else Path.home() / ".hermes"


def jobs_path(home: Path) -> Path:
    return Path(home) / "cron" / "jobs.json"


def managed_path(home: Path) -> Path:
    return Path(home) / MANAGED_RELATIVE


def _job_id(job: Mapping[str, Any]) -> str:
    return str(job.get("id") or job.get("job_id") or "")


def _job_name(job: Mapping[str, Any]) -> str:
    return str(job.get("name") or "").strip()


def _job_schedule(job: Mapping[str, Any]) -> str:
    schedule = job.get("schedule")
    if isinstance(schedule, Mapping):
        return str(schedule.get("expr") or schedule.get("display") or "").strip()
    if isinstance(schedule, str):
        return schedule.strip()
    return str(job.get("schedule_display") or "").strip()


def _job_prompt(job: Mapping[str, Any]) -> str:
    return str(job.get("prompt") or "").strip()


def _job_skills(job: Mapping[str, Any]) -> tuple[str, ...]:
    skills = job.get("skills")
    if isinstance(skills, (list, tuple)):
        return tuple(str(item).strip() for item in skills if str(item).strip())
    single = str(job.get("skill") or "").strip()
    return (single,) if single else ()


def read_jobs(home: Path) -> list[dict[str, Any]]:
    """Read the Hermes job records; a missing store is empty."""
    path = jobs_path(home)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CronError(
            f"cannot read the Hermes cron store {path}",
            details={"path": str(path), "error": str(exc)},
        ) from exc
    if isinstance(raw, Mapping):
        jobs = raw.get("jobs")
    else:
        jobs = raw
    if not isinstance(jobs, list):
        raise CronError(
            f"the Hermes cron store {path} has no job list",
            details={"path": str(path)},
        )
    return [dict(job) for job in jobs if isinstance(job, Mapping)]


def read_managed(home: Path) -> list[str]:
    path = managed_path(home)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CronError(
            f"cannot read the managed-cron bookmark {path}",
            details={"path": str(path), "error": str(exc)},
        ) from exc
    names = raw.get("jobs") if isinstance(raw, Mapping) else raw
    if not isinstance(names, list):
        raise CronError(
            f"the managed-cron bookmark {path} has no job list",
            details={"path": str(path)},
        )
    return [str(name) for name in names if str(name).strip()]


def write_managed(home: Path, names: Sequence[str]) -> None:
    path = managed_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps({"schema_version": 1, "jobs": list(dict.fromkeys(names))},
                   ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _run(command: Sequence[str], *, env: Mapping[str, str] | None) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(command),
        capture_output=True,
        text=True,
        env=dict(env) if env is not None else None,
    )


def _plan(
    schedules: Sequence[Mapping[str, Any]], current: Mapping[str, Mapping[str, Any]],
    managed: Sequence[str],
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    desired_names = {str(schedule["job"]) for schedule in schedules}
    for schedule in schedules:
        name = str(schedule["job"])
        job = current.get(name)
        if job is None:
            actions.append({
                "action": "create",
                "job": name,
                "cron": str(schedule["cron"]),
                "skill": str(schedule["skill"]),
            })
            continue
        drift = []
        if _job_schedule(job) != str(schedule["cron"]).strip():
            drift.append("cron")
        if _job_prompt(job) != str(schedule["prompt"]).strip():
            drift.append("prompt")
        if _job_skills(job) != (str(schedule["skill"]).strip(),):
            drift.append("skill")
        if drift:
            actions.append({
                "action": "update",
                "job": name,
                "id": _job_id(job),
                "cron": str(schedule["cron"]),
                "skill": str(schedule["skill"]),
                "fields": drift,
            })
        else:
            actions.append({"action": "unchanged", "job": name, "id": _job_id(job)})
    for name in managed:
        if name in desired_names:
            continue
        job = current.get(name)
        if job is None:
            continue
        actions.append({"action": "remove", "job": name, "id": _job_id(job)})
    return actions


def reconcile(
    schedules: Sequence[Mapping[str, Any]],
    *,
    home: Path | None = None,
    hermes: str = "hermes",
    dry_run: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Bring the managed Hermes jobs in line with ``nabat.schedules``."""
    home = Path(home) if home is not None else hermes_home(env)
    current_list = read_jobs(home)
    current = {_job_name(job): job for job in current_list if _job_name(job)}
    managed = read_managed(home)
    actions = _plan(schedules, current, managed)

    if dry_run:
        return {
            "actions": actions,
            "created": [a["job"] for a in actions if a["action"] == "create"],
            "updated": [a["job"] for a in actions if a["action"] == "update"],
            "removed": [a["job"] for a in actions if a["action"] == "remove"],
            "unchanged": [a["job"] for a in actions if a["action"] == "unchanged"],
            "managed": list(dict.fromkeys(managed)),
            "home": str(home),
        }

    for action in actions:
        if action["action"] == "unchanged":
            continue
        if action["action"] == "create":
            command = [
                hermes, "cron", "create", "--name", action["job"],
                action["cron"], _prompt_for(schedules, action["job"]),
                "--skill", action["skill"],
            ]
        elif action["action"] == "update":
            command = [
                hermes, "cron", "edit", str(action["id"]),
                "--schedule", action["cron"],
                "--prompt", _prompt_for(schedules, action["job"]),
                "--skill", action["skill"],
            ]
        else:
            command = [hermes, "cron", "remove", str(action["id"])]
        result = _run(command, env=env)
        if result.returncode != 0:
            raise CronError(
                f"hermes cron {action['action']} failed for {action['job']}",
                details={
                    "action": action["action"],
                    "job": action["job"],
                    "returncode": result.returncode,
                    "stderr": (result.stderr or "").strip()[:500],
                },
            )

    write_managed(home, [str(schedule["job"]) for schedule in schedules])
    return {
        "actions": actions,
        "created": [a["job"] for a in actions if a["action"] == "create"],
        "updated": [a["job"] for a in actions if a["action"] == "update"],
        "removed": [a["job"] for a in actions if a["action"] == "remove"],
        "unchanged": [a["job"] for a in actions if a["action"] == "unchanged"],
        "managed": [str(schedule["job"]) for schedule in schedules],
        "home": str(home),
    }


def _prompt_for(schedules: Sequence[Mapping[str, Any]], job: str) -> str:
    for schedule in schedules:
        if str(schedule["job"]) == job:
            return str(schedule["prompt"]).strip()
    raise CronError(f"no schedule defines job {job!r}", details={"job": job})


__all__ = (
    "CronError",
    "hermes_home",
    "jobs_path",
    "managed_path",
    "read_jobs",
    "read_managed",
    "reconcile",
    "write_managed",
)
