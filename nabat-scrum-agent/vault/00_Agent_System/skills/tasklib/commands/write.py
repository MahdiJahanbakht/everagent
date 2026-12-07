"""``tasks write`` and ``tasks show`` — the scheduler-owned Jira writer.

``write`` is the one command that turns approved Draft tasks into Jira issues.
It processes tasks in numeric id order across every Draft in the sprint, keeps
one task's refusal from blocking the rest, and holds each Draft's record lock
for its own read-modify-write.

The command owns the feature switch, registry lookup, Draft/review file I/O,
persistence, and the envelope. Every D13 rule (consent, dedup, marker search,
attach, read-back, overview) lives in :mod:`tasklib.writer`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .. import envelope, feature, locking, plan as plan_engine
from .. import writer
from ..errors import TaskError
from . import capture
from . import draft as draft_commands
from . import review as review_commands

SKILL = "task-scheduler"
SPRINT_ROOT = "01_Sprints"
DRAFTS_FOLDER = "drafts"


def _draft_files(vault: Path, sprint_name: str) -> list[Path]:
    folder = Path(vault) / SPRINT_ROOT / sprint_name / DRAFTS_FOLDER
    if not folder.is_dir():
        return []
    return sorted(
        path
        for path in folder.glob("*.md")
        if path.is_file() and not path.name.startswith(".")
    )


def _record(vault: Path, sprint_name: str) -> dict[str, Any] | None:
    return review_commands.load_review(review_commands.review_path(vault, sprint_name))


def _eligible(task: Mapping[str, Any]) -> bool:
    """Approved (not already written), or a stale transient ``writing``."""
    state = task.get("state")
    jira = task.get("jira") if isinstance(task.get("jira"), Mapping) else {}
    if state == "writing":
        return writer.writing_stale(task) and jira.get("write_status") in (
            "writing",
            "partial",
            None,
        )
    if state != "approved":
        return False
    if jira.get("write_status") == "written" and jira.get("pending_action") is None:
        return False
    return True


def _ordered_tasks(tasks: Any, *, task_id: str | None = None) -> list[dict[str, Any]]:
    selected = [
        task
        for task in tasks or []
        if isinstance(task, dict)
    ]
    selected.sort(key=plan_engine._suffix)
    if task_id is not None:
        selected = [task for task in selected if str(task.get("id")) == str(task_id)]
    return selected


def _counts(results: list[writer.TaskResult]) -> dict[str, int]:
    counts = {"written": 0, "partial": 0, "gated": 0, "blocked": 0, "failed": 0, "skipped": 0}
    for result in results:
        key = result.status if result.status in counts else "skipped"
        counts[key] += 1
    return counts


def write(
    vault: Path,
    *,
    sprint: str,
    task_id: str | None = None,
    late: bool = False,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = writer.sprint_context(vault, sprint)
    config = writer.load_config(vault, config_path)
    transport = writer.transport_for(env)
    record = _record(vault, context.name)

    files = _draft_files(vault, context.name)
    planned: list[tuple[Path, list[dict[str, Any]]]] = []
    for path in files:
        metadata, _body = draft_commands.load_draft(path)
        selected = _ordered_tasks(metadata.get("tasks"), task_id=task_id)
        if selected:
            planned.append((path, selected))

    if task_id is not None and not planned:
        raise TaskError(
            f"task {task_id!r} is not in any {context.name} Draft",
            code="TASK_NOT_FOUND",
            details={"sprint": context.name, "task_id": task_id},
        )

    results: list[writer.TaskResult] = []
    warnings: list[str] = []
    for path, _preview in planned:
        with locking.lock_for(path):
            metadata, _body = draft_commands.load_draft(path)
            tasks = _ordered_tasks(metadata.get("tasks"), task_id=task_id)
            if not tasks:
                continue

            def persist() -> None:
                capture.finish(metadata, actor=writer.ACTOR, material_change=False)
                draft_commands.save_draft(path, metadata)

            if late and not effective_dry_run:
                review = metadata.get("review")
                if not isinstance(review, dict):
                    review = {}
                    metadata["review"] = review
                review["late_consent"] = True

            for task in tasks:
                if not _eligible(task):
                    results.append(
                        writer.TaskResult(
                            task_id=str(task.get("id")),
                            developer=str(metadata.get("developer") or ""),
                            action=None,
                            status="skipped",
                            write_status=(task.get("jira") or {}).get("write_status"),
                            jira_key=(task.get("jira") or {}).get("key"),
                        )
                    )
                    continue
                try:
                    result = writer.write_task(
                        vault=vault,
                        sprint=context,
                        config=config,
                        metadata=metadata,
                        task=task,
                        record=record,
                        transport=transport,
                        dry_run=effective_dry_run,
                        late=late,
                        persist=None if effective_dry_run else persist,
                    )
                except Exception as exc:  # one task must never block the rest
                    result = writer.TaskResult(
                        task_id=str(task.get("id")),
                        developer=str(metadata.get("developer") or ""),
                        action=None,
                        status="failed",
                        write_status="failed",
                        warnings=[f"unexpected writer failure: {type(exc).__name__}"],
                    )
                results.append(result)
                if not effective_dry_run and late:
                    persist()

    if effective_dry_run:
        calls = [
            call
            for result in results
            for call in (result.planned_calls or [])
        ]
        return envelope.ok(
            f"dry run: would write {len(results)} task(s) to Jira · {context.name}",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": calls},
            data={
                "sprint": context.name,
                "sprint_number": context.number,
                "late": late,
                "results": [result.to_data() for result in results],
                "counts": _counts(results),
            },
        )

    counts = _counts(results)
    for result in results:
        warnings.extend(result.warnings)
        if result.status in ("gated", "blocked", "failed", "partial"):
            warnings.append(
                f"{result.task_id}: {result.status}"
                + (f" ({result.gate_reason})" if result.gate_reason else "")
            )
    return envelope.ok(
        f"Jira write for {context.name}: {counts['written']} written, "
        f"{counts['partial']} partial, {counts['gated']} gated, "
        f"{counts['blocked']} blocked, {counts['failed']} failed",
        data={
            "sprint": context.name,
            "sprint_number": context.number,
            "late": late,
            "results": [result.to_data() for result in results],
            "counts": counts,
        },
        warnings=warnings,
    )


def show(
    vault: Path,
    *,
    sprint: str,
    actor: str | None = None,
) -> envelope.Envelope:
    context = writer.sprint_context(vault, sprint)
    record = _record(vault, context.name)
    developers: list[dict[str, Any]] = []
    for path in _draft_files(vault, context.name):
        metadata, _body = draft_commands.load_draft(path)
        tasks = _ordered_tasks(metadata.get("tasks"))
        developers.append(
            {
                "developer": metadata.get("developer"),
                "state": metadata.get("state"),
                "tasks": [
                    {
                        "id": task.get("id"),
                        "state": task.get("state"),
                        "title": task.get("title"),
                        "assignee": task.get("assignee"),
                        "hours_needed": task.get("hours_needed"),
                        "dedup_status": task.get("dedup_status"),
                        "dedup_resolution": task.get("dedup_resolution"),
                        "manager_consent": task.get("manager_consent"),
                        "jira": dict(task.get("jira") or {}),
                    }
                    for task in tasks
                ],
            }
        )
    batches = [
        {
            "review_id": batch.get("review_id"),
            "developer": batch.get("developer"),
            "decision": batch.get("decision"),
            "plan_version": batch.get("plan_version"),
        }
        for batch in (record or {}).get("batches") or []
        if isinstance(batch, Mapping)
    ]
    return envelope.ok(
        f"Jira write state for {context.name}",
        data={
            "sprint": context.name,
            "sprint_number": context.number,
            "jira_sprint_id": context.jira_sprint_id,
            "status": context.status,
            "developers": developers,
            "batches": batches,
            "actor": actor,
        },
    )


__all__ = ("show", "write")
