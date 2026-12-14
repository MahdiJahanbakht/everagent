"""Declarative cron ownership.

``nabat.schedules`` is the only cron definition. This module maps each desired
job to the Hermes job store, creates the missing ones, edits schedule, prompt or
skill drift in place, and removes only the jobs a previous reconcile recorded as
managed. Unmanaged jobs are never touched.

The reconcile is idempotent: the four shipped jobs keep their names and
expressions, so the first run on an existing container is a no-op. Managed job
names live in ``$HERMES_HOME/nabat/managed-crons.json``; the job records
themselves live in ``$HERMES_HOME/cron/jobs.json``. The ``hermes`` binary is the
writer for schedule, prompt and skill (``hermes cron create/edit/remove``), so a
failed edit leaves the old job intact and the next reconcile retries it.

A model change is a deliberate deploy, not drift: when ``--model`` names a
model, every managed job is pinned to it and to the provider Hermes resolves
from the live config, through Hermes' store API. Pinning is required because an
unpinned job fails closed when the global model or provider changes (the spend
guard reports "global inference config drifted ... and this job is unpinned").
``hermes cron create/edit`` exposes no ``--model`` or ``--provider`` flag, so the
pin uses ``cron.jobs.update_job`` — the same writer the CLI and the agent's
``cronjob`` tool call. After the mutations the store is read back; a job whose
pin did not stick aborts the reconcile instead of starting on a stale model.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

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


def _job_model(job: Mapping[str, Any]) -> str:
    return str(job.get("model") or "").strip()


def _job_provider(job: Mapping[str, Any]) -> str:
    return str(job.get("provider") or "").strip().lower()


def _job_id_for(home: Path, name: str) -> str:
    for job in read_jobs(home):
        if _job_name(job) == name:
            return _job_id(job)
    return ""


def _hermes_import(module: str, name: str) -> Any:
    """Import a Hermes module without the sibling-basename shadowing.

    ``tasklib/cron.py`` shares its basename with Hermes' ``cron`` package. When
    this CLI runs, ``sys.path[0]`` is the ``tasklib`` directory, so a plain
    ``from cron.jobs import update_job`` loads *this* module as top-level ``cron``
    and dies on the relative import. Site-packages goes first for the duration of
    the import, then the path is restored.
    """
    import importlib
    import sys
    import sysconfig

    purelib = str(sysconfig.get_paths().get("purelib") or "")
    inserted = bool(purelib) and sys.path[0:1] != [purelib]
    if inserted:
        sys.path.insert(0, purelib)
    try:
        top = module.split(".")[0]
        shadow = sys.modules.get(top)
        if shadow is not None and not hasattr(shadow, "__path__"):
            del sys.modules[top]
        return getattr(importlib.import_module(module), name)
    finally:
        if inserted:
            try:
                sys.path.remove(purelib)
            except ValueError:
                pass


def resolved_provider() -> str:
    """The provider Hermes resolves from the live config, for the per-job pin."""
    try:
        resolve = _hermes_import("hermes_cli.runtime_provider", "resolve_runtime_provider")
        runtime = resolve()
    except Exception as exc:
        raise CronError(
            "cannot resolve the runtime provider for the cron pin",
            details={"error": str(exc)},
        ) from exc
    provider = str(runtime.get("provider") or "").strip().lower()
    if not provider:
        raise CronError("the runtime provider resolved to an empty name")
    return provider


def store_pin_runtime(job_id: str, *, model: str, provider: str) -> None:
    """Pin one job to ``model``/``provider`` through Hermes' own store API.

    ``hermes cron create/edit`` has no ``--model`` or ``--provider`` flag, so
    this is the only writer that can set the per-job pin the drift guard asks
    for. The call takes the store lock and saves atomically, exactly like a CLI
    edit.
    """
    try:
        update_job = _hermes_import("cron.jobs", "update_job")
    except Exception as exc:  # pragma: no cover - only outside the image
        raise CronError(
            "the Hermes cron store API (cron.jobs) is unavailable; cannot pin a per-job model",
            details={"job_id": job_id, "error": str(exc)},
        ) from exc

    try:
        updated = update_job(job_id, {"model": model, "provider": provider})
    except Exception as exc:
        raise CronError(
            "the Hermes cron store rejected the model pin",
            details={"job_id": job_id, "model": model, "provider": provider, "error": str(exc)},
        ) from exc
    if not updated:
        raise CronError(
            "no Hermes cron job matched the model pin target",
            details={"job_id": job_id, "model": model, "provider": provider},
        )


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
    managed: Sequence[str], model: str | None = None, provider: str | None = None,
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
        if model is not None and _job_model(job) != model:
            drift.append("model")
        if provider is not None and _job_provider(job) != provider:
            drift.append("provider")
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


def _verify_pins(
    home: Path, names: Sequence[str], model: str, provider: str | None,
) -> None:
    """Fail closed when a managed job's pin is not what reconcile asked for."""
    current = {_job_name(job): job for job in read_jobs(home) if _job_name(job)}
    wrong = []
    for name in names:
        job = current.get(name, {})
        if _job_model(job) != model or (provider is not None and _job_provider(job) != provider):
            wrong.append({
                "job": name,
                "model": _job_model(job),
                "provider": _job_provider(job),
            })
    if wrong:
        raise CronError(
            f"the cron pin did not reach every managed job (wanted {model} on {provider})",
            details={"model": model, "provider": provider, "jobs": wrong},
        )


def reconcile(
    schedules: Sequence[Mapping[str, Any]],
    *,
    home: Path | None = None,
    hermes: str = "hermes",
    dry_run: bool = False,
    env: Mapping[str, str] | None = None,
    model: str | None = None,
    provider: str | None = None,
    resolve_provider: Callable[[], str] | None = None,
    pin_job: Callable[..., None] | None = None,
) -> dict[str, Any]:
    """Bring the managed Hermes jobs in line with ``nabat.schedules``.

    ``model`` (when set) is the model every managed job is pinned to; it comes
    from the deploy environment, so changing the model means changing ``.env``
    and recreating the container, and the next reconcile repins all four jobs.
    ``provider`` defaults to whatever Hermes resolves from the live config at
    reconcile time (injectable as ``resolve_provider`` for tests). Without
    ``model`` the per-job pin stays unmanaged and the plan is exactly the
    historical one.
    """
    desired_model = (model or "").strip() or None
    desired_provider = (provider or "").strip().lower() or None
    if desired_model and desired_provider is None:
        desired_provider = (resolve_provider or resolved_provider)()
    home = Path(home) if home is not None else hermes_home(env)
    current_list = read_jobs(home)
    current = {_job_name(job): job for job in current_list if _job_name(job)}
    managed = read_managed(home)
    actions = _plan(schedules, current, managed, desired_model, desired_provider)

    if dry_run:
        return {
            "actions": actions,
            "created": [a["job"] for a in actions if a["action"] == "create"],
            "updated": [a["job"] for a in actions if a["action"] == "update"],
            "removed": [a["job"] for a in actions if a["action"] == "remove"],
            "unchanged": [a["job"] for a in actions if a["action"] == "unchanged"],
            "managed": list(dict.fromkeys(managed)),
            "model": desired_model,
            "provider": desired_provider,
            "home": str(home),
        }

    pin = pin_job or store_pin_runtime
    pinned: list[str] = []
    for action in actions:
        if action["action"] == "unchanged":
            continue
        fields = action.get("fields", [])
        if action["action"] == "create":
            command = [
                hermes, "cron", "create", "--name", action["job"],
                action["cron"], _prompt_for(schedules, action["job"]),
                "--skill", action["skill"],
            ]
        elif action["action"] == "update" and set(fields) & {"cron", "prompt", "skill"}:
            command = [
                hermes, "cron", "edit", str(action["id"]),
                "--schedule", action["cron"],
                "--prompt", _prompt_for(schedules, action["job"]),
                "--skill", action["skill"],
            ]
        elif action["action"] == "update":
            command = None  # only the pin drifted; no CLI edit needed
        else:
            command = [hermes, "cron", "remove", str(action["id"])]
        if command is not None:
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

        pin_drifted = {"model", "provider"} & set(fields)
        if desired_model and (action["action"] == "create" or pin_drifted):
            pin_id = str(action.get("id") or "") or _job_id_for(home, action["job"])
            if not pin_id:
                raise CronError(
                    f"cannot pin the model: no job id for {action['job']!r}",
                    details={"job": action["job"], "model": desired_model},
                )
            pin(pin_id, model=desired_model, provider=desired_provider)
            pinned.append(action["job"])

    if desired_model:
        _verify_pins(
            home, [str(schedule["job"]) for schedule in schedules],
            desired_model, desired_provider,
        )

    write_managed(home, [str(schedule["job"]) for schedule in schedules])
    return {
        "actions": actions,
        "created": [a["job"] for a in actions if a["action"] == "create"],
        "updated": [a["job"] for a in actions if a["action"] == "update"],
        "removed": [a["job"] for a in actions if a["action"] == "remove"],
        "unchanged": [a["job"] for a in actions if a["action"] == "unchanged"],
        "pinned": pinned,
        "managed": [str(schedule["job"]) for schedule in schedules],
        "model": desired_model,
        "provider": desired_provider,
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
    "resolved_provider",
    "store_pin_runtime",
    "write_managed",
)
