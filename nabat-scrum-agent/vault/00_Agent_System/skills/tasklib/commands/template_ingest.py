"""``template ingest|status|reset``: the admin bulk intake path.

The buffer lives at ``01_Sprints/<Sprint>/planning/template-ingest.yaml`` and is
the interaction state, so a restart loses nothing. Chunks are appended under the
planning lock and acknowledged; nothing is parsed until an explicit end marker.
A completed paste is fanned out into each assignee's Draft as ``drafting``
manager-created tasks that still need the assignee's confirmation. This module
never touches Jira.
"""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Any, Mapping

import yaml

from .. import (
    atomic,
    diagnostics,
    envelope,
    feature,
    intake,
    locking,
    model,
    paths,
    rbac,
    template_ingest as template_engine,
)
from ..errors import TaskError, UsageError
from . import capture
from . import draft as draft_commands

SKILL = "task-intake"
SPRINT_ROOT = "01_Sprints"
PLANNING_FOLDER = "planning"
BUFFER_NAME = "template-ingest.yaml"
HEADER = (
    "# Template ingestion buffer — written only by the admin `tasklib template` commands.\n"
)


# ── Buffer plumbing ─────────────────────────────────────────────────────────


def buffer_path(vault: Path, sprint: str) -> Path:
    sprint_name = draft_commands._safe_sprint_name(sprint)
    path = Path(vault) / SPRINT_ROOT / sprint_name / PLANNING_FOLDER / BUFFER_NAME
    try:
        return paths.inside_vault(Path(vault), path)
    except ValueError as exc:
        raise UsageError(
            "--sprint escapes the vault", details={"sprint": sprint}
        ) from exc


def _new_buffer(sprint: str, admin: str, *, at: str) -> dict[str, Any]:
    return {
        "schema_version": template_engine.SCHEMA_VERSION,
        "sprint": sprint,
        "admin": admin,
        "status": "collecting",
        "created_at": at,
        "updated_at": at,
        "completed_at": None,
        "ingested_at": None,
        "completion_signal": None,
        "chunks": [],
        "audit": [],
        "result": _empty_result(),
        "errors": [],
    }


def _empty_result() -> dict[str, Any]:
    return {
        "block_count": 0,
        "created": [],
        "already_present": [],
        "errors": [],
        "drafts": [],
        "confirmations": [],
    }


def _load_buffer(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise TaskError(
            "the template ingestion buffer is unreadable; ask an admin to repair it",
            code="DRAFT_INVALID",
            details={"path": str(path), "error": str(exc)},
        ) from exc
    if not isinstance(raw, dict):
        raise TaskError(
            "the template ingestion buffer is not a mapping",
            code="DRAFT_INVALID",
            details={"path": str(path)},
        )
    return raw


def _save_buffer(path: Path, buffer: Mapping[str, Any]) -> None:
    atomic.atomic_write_text(
        path,
        HEADER
        + yaml.safe_dump(
            dict(buffer), sort_keys=False, allow_unicode=True, default_flow_style=False
        ),
    )


def _buffer_audit(
    buffer: dict[str, Any], *, at: str, by: str, action: str, detail: str
) -> None:
    entries = buffer.setdefault("audit", [])
    entries.append({"at": at, "by": by, "action": action, "detail": detail})


def _combined_text(buffer: Mapping[str, Any]) -> str:
    return "\n".join(str(chunk.get("text") or "") for chunk in buffer.get("chunks") or [])


def _append_chunk(
    buffer: dict[str, Any], text: str, *, by: str, at: str
) -> bool:
    """Append one chunk; an exact repeat is acknowledged but not stored twice."""
    digest = hashlib.sha256(str(text).strip().encode("utf-8")).hexdigest()
    chunks = buffer.setdefault("chunks", [])
    if any(str(chunk.get("sha256") or "") == digest for chunk in chunks):
        return False
    chunks.append({"at": at, "by": by, "sha256": digest, "text": str(text)})
    return True


# ── Assignee mapping ────────────────────────────────────────────────────────


def _resolve_assignee(
    mapping: Mapping[str, Mapping[str, Any]], raw: str | None
) -> tuple[str | None, list[str]]:
    needle = rbac.normalize(raw)
    if not needle:
        return None, []
    if needle in mapping:
        return needle, []
    lowered = str(raw or "").strip().lower()
    for username, entry in mapping.items():
        if lowered in (
            str(entry.get("display_name") or "").lower(),
            str(entry.get("jira_username") or "").lower(),
        ):
            return username, []
    candidates = draft_commands._candidate_names(mapping, str(raw or ""))
    return None, candidates[:3]


# ── Fan-out ─────────────────────────────────────────────────────────────────


def _seed_task(
    *,
    task_id: str,
    admin: str,
    assignee: str,
    at: str,
    block: template_engine.ParsedBlock,
) -> dict[str, Any]:
    task = capture.new_task(
        task_id=task_id,
        creator=admin,
        assignee=assignee,
        developer=assignee,
        at=at,
        title=block.title,
        cause=block.cause,
        proposed_solution=block.proposed_solution,
        acceptance_criteria=list(block.acceptance_criteria),
        hours_needed=block.hours_needed,
    )
    task["origin"] = "manager-assigned"
    task["self_consented"] = True
    task["consent_source"] = "self_consent"
    task["manager_consent"] = "approved"
    task["manager_consent_by"] = admin
    task["manager_consent_at"] = at
    task["manager_consent_round"] = 1
    task["assignee_confirmation"] = {"state": "pending", "at": None, "note": None}
    return task


def _process(
    vault: Path,
    sprint_ref: draft_commands.SprintRef,
    buffer: Mapping[str, Any],
    *,
    admin: str,
    at: str,
    commit: bool,
    env: dict[str, str] | None,
) -> tuple[dict[str, Any], list[str]]:
    """Parse the accumulated paste and fan complete blocks out per assignee."""
    result = _empty_result()
    warnings: list[str] = []
    blocks = template_engine.parse_blocks(_combined_text(buffer))
    result["block_count"] = len(blocks)
    mapping = draft_commands.load_team_mapping(vault)

    grouped: dict[str, list[template_engine.ParsedBlock]] = {}
    for block in blocks:
        if block.errors:
            for error in block.errors:
                result["errors"].append(
                    {
                        **error,
                        "title": block.title,
                        "assignee": block.assignee,
                    }
                )
            continue
        assignee, candidates = _resolve_assignee(mapping, block.assignee)
        if assignee is None:
            result["errors"].append(
                {
                    "block": block.index,
                    "code": "UNKNOWN_ASSIGNEE",
                    "reason": (
                        f"{block.assignee!r} is not in team-mapping.yaml"
                        + (f"; did you mean {', '.join(candidates)}?" if candidates else "")
                    ),
                    "title": block.title,
                    "assignee": block.assignee,
                    "candidates": candidates,
                }
            )
            continue
        grouped.setdefault(assignee, []).append(block)

    for assignee, assignee_blocks in grouped.items():
        path = draft_commands.draft_path(vault, sprint_ref.name, assignee)
        try:
            identity = draft_commands.resolve_identity(vault, admin, assignee, env=env)
            metadata, _created, build_warnings = capture.load_or_build(
                vault, identity, sprint_ref, at=at
            )
            warnings.extend(build_warnings)
            existing = {
                template_engine.normalize_title(task.get("title")): task
                for task in metadata.get("tasks") or []
                if isinstance(task, Mapping) and template_engine.normalize_title(task.get("title"))
            }
            created_ids: list[str] = []
            pending_confirmations: list[str] = []
            for block in assignee_blocks:
                key = template_engine.normalize_title(block.title)
                if key in existing:
                    known = existing[key]
                    result["already_present"].append(
                        {
                            "block": block.index,
                            "assignee": assignee,
                            "task_id": known.get("id"),
                            "title": block.title,
                            "reason": "a task with this title already exists for this assignee",
                        }
                    )
                    continue
                task_id = model.next_task_id(assignee, metadata.get("tasks") or [])
                task = _seed_task(
                    task_id=task_id, admin=admin, assignee=assignee, at=at, block=block
                )
                metadata.setdefault("tasks", []).append(task)
                existing[key] = task
                created_ids.append(task_id)
                capture.audit(
                    metadata,
                    actor=admin,
                    role="manager",
                    action="task.seeded",
                    task_id=task_id,
                    detail="manager-assigned from the sprint template",
                )
                missing = intake.missing_fields(task, assignee)
                result["created"].append(
                    {
                        "block": block.index,
                        "assignee": assignee,
                        "task_id": task_id,
                        "title": block.title,
                        "draft": str(path),
                        "state": task["state"],
                        "missing_fields": missing,
                        "invalid_fields": list(block.invalid_fields),
                    }
                )
                if not missing:
                    pending_confirmations.append(task_id)
            if not created_ids:
                continue
            intake.refresh_pending(metadata, at=at)
            capture.finish(metadata, actor=admin, material_change=True)
            if commit:
                capture.validate_and_save(path, metadata)
            question = capture.question_for(metadata)
            result["drafts"].append(
                {
                    "developer": assignee,
                    "path": str(path),
                    "revision": metadata.get("revision"),
                    "tasks": created_ids,
                    "state": metadata.get("state"),
                    "question": question,
                }
            )
            if pending_confirmations:
                result["confirmations"].append(
                    {
                        "developer": assignee,
                        "tasks": pending_confirmations,
                        "next_action": (
                            "task confirm --sprint "
                            f"{sprint_ref.name} --developer {assignee} --task-id <id>"
                        ),
                    }
                )
        except TaskError as exc:
            result["errors"].append(
                {
                    "block": None,
                    "assignee": assignee,
                    "code": exc.code,
                    "reason": exc.message,
                }
            )
    return result, warnings


# ── Envelope data ───────────────────────────────────────────────────────────


def _next_action(buffer: Mapping[str, Any], sprint: str) -> str:
    if buffer.get("status") == "collecting":
        return (
            "send the rest of the plan and finish with a line `END OF PLAN` or "
            "`DONE` (or include the final `## Notes` section)"
        )
    confirmations = (buffer.get("result") or {}).get("confirmations") or []
    if confirmations:
        return "each assignee confirms with `task confirm --sprint " + sprint + "`"
    return "no further action; the template is ingested"


def _data(
    path: Path,
    buffer: Mapping[str, Any],
    *,
    duplicate: bool = False,
) -> dict[str, Any]:
    since_chunk = len(buffer.get("chunks") or [])
    result = buffer.get("result") or _empty_result()
    return {
        "path": str(path),
        "sprint": buffer.get("sprint"),
        "admin": buffer.get("admin"),
        "status": buffer.get("status"),
        "acknowledged": True,
        "duplicate_chunk": duplicate,
        "chunk_count": since_chunk,
        "completion_signal": buffer.get("completion_signal"),
        "created_at": buffer.get("created_at"),
        "updated_at": buffer.get("updated_at"),
        "completed_at": buffer.get("completed_at"),
        "ingested_at": buffer.get("ingested_at"),
        "next_action": _next_action(buffer, str(buffer.get("sprint") or "")),
        "result": result,
        "errors": result.get("errors") or [],
    }


def _message(buffer: Mapping[str, Any]) -> str:
    result = buffer.get("result") or {}
    if buffer.get("status") == "collecting":
        return (
            f"chunk {len(buffer.get('chunks') or [])} acknowledged; no tasks were parsed "
            "yet — finish with `END OF PLAN` or `DONE`"
        )
    created = len(result.get("created") or [])
    drafts = len(result.get("drafts") or [])
    errors = len(result.get("errors") or [])
    already = len(result.get("already_present") or [])
    message = f"ingested {created} task(s) into {drafts} Draft(s)"
    if already:
        message += f"; {already} block(s) were already present"
    if errors:
        message += f"; {errors} block(s) were reported and created nothing"
    return message


# ── Commands ────────────────────────────────────────────────────────────────


def ingest(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    chunk: str,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    if not str(chunk or "").strip():
        raise UsageError("--chunk must not be empty", details={"accepted": "one template chunk"})
    admin_name = rbac.require_admin(admin, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    sprint_ref, sprint_warnings = capture.sprint_for_capture(vault, sprint_name, provisional=True)
    warnings = list(state.warnings) + sprint_warnings
    path = buffer_path(vault, sprint_ref.name)
    at = model.now_iso()

    if effective_dry_run:
        existing = _load_buffer(path)
        buffer = copy.deepcopy(existing) if existing else _new_buffer(
            sprint_ref.name, admin_name, at=at
        )
        duplicate = not _append_chunk(buffer, str(chunk), by=admin_name, at=at)
        signal = template_engine.completion_signal(_combined_text(buffer))
        result = _empty_result()
        if signal:
            result, process_warnings = _process(
                vault, sprint_ref, buffer, admin=admin_name, at=at, commit=False, env=env
            )
            warnings.extend(process_warnings)
        action = "ingest_template" if signal else "append_chunk"
        return envelope.ok(
            "dry run: "
            + ("would parse the accumulated template" if signal else "would acknowledge the chunk"),
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": action,
                        "path": str(path),
                        "sprint": sprint_ref.name,
                        "completion_signal": signal,
                        "duplicate_chunk": duplicate,
                        "created": result.get("created") or [],
                        "errors": result.get("errors") or [],
                    }
                ]
            },
            data={
                "path": str(path),
                "sprint": sprint_ref.name,
                "admin": admin_name,
                "status": "ingested" if signal else "collecting",
                "acknowledged": True,
                "duplicate_chunk": duplicate,
                "completion_signal": signal,
                "result": result,
                "errors": result.get("errors") or [],
            },
            warnings=warnings,
        )

    with locking.lock_for(path):
        admin_name = rbac.require_admin(admin, env)
        buffer = _load_buffer(path) or _new_buffer(sprint_ref.name, admin_name, at=at)
        duplicate = not _append_chunk(buffer, str(chunk), by=admin_name, at=at)
        _buffer_audit(
            buffer,
            at=at,
            by=admin_name,
            action="template.chunk_received",
            detail=(
                "duplicate chunk acknowledged"
                if duplicate
                else f"chunk {len(buffer.get('chunks') or [])} received"
            ),
        )
        signal = template_engine.completion_signal(_combined_text(buffer))
        if signal:
            buffer["status"] = "complete"
            buffer["completed_at"] = buffer.get("completed_at") or at
            buffer["completion_signal"] = signal
            _buffer_audit(
                buffer,
                at=at,
                by=admin_name,
                action="template.completed",
                detail=signal,
            )
            result, process_warnings = _process(
                vault, sprint_ref, buffer, admin=admin_name, at=at, commit=True, env=env
            )
            warnings.extend(process_warnings)
            buffer["result"] = result
            buffer["errors"] = copy.deepcopy(result.get("errors") or [])
            buffer["status"] = "ingested"
            buffer["ingested_at"] = at
            _buffer_audit(
                buffer,
                at=at,
                by=admin_name,
                action="template.ingested",
                detail=(
                    f"created={len(result.get('created') or [])} "
                    f"already_present={len(result.get('already_present') or [])} "
                    f"errors={len(result.get('errors') or [])}"
                ),
            )
        elif buffer.get("status") != "ingested":
            buffer["status"] = "collecting"
        buffer["updated_at"] = at
        _save_buffer(path, buffer)

    diagnostics.log(
        "template.ingest",
        path=str(path),
        sprint=sprint_ref.name,
        admin=admin_name,
        status=buffer.get("status"),
        chunks=len(buffer.get("chunks") or []),
    )
    data = _data(path, buffer, duplicate=duplicate)
    return envelope.ok(_message(buffer), data=data, warnings=warnings)


def status(
    vault: Path,
    *,
    sprint: str,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    sprint_name = draft_commands._safe_sprint_name(sprint)
    path = buffer_path(vault, sprint_name)
    buffer = _load_buffer(path)
    if buffer is None:
        return envelope.ok(
            f"no template ingestion buffer exists for {sprint_name}",
            data={
                "path": str(path),
                "sprint": sprint_name,
                "status": "none",
                "chunk_count": 0,
                "result": _empty_result(),
                "errors": [],
                "next_action": "start with `template ingest --chunk <text>`",
            },
        )
    return envelope.ok(
        f"{sprint_name} template buffer is {buffer.get('status')} "
        f"with {len(buffer.get('chunks') or [])} chunk(s)",
        data=_data(path, buffer, duplicate=False),
    )


def reset(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    admin_name = rbac.require_admin(admin, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    path = buffer_path(vault, sprint_name)
    warnings = list(state.warnings)

    if not path.is_file():
        return envelope.ok(
            f"there is no template buffer to reset for {sprint_name}",
            data={"path": str(path), "sprint": sprint_name, "status": "none"},
            warnings=warnings,
        )

    buffer = _load_buffer(path) or {}
    if buffer.get("status") != "collecting":
        raise TaskError(
            "only a collecting template buffer can be reset; an ingested plan is the record",
            code="TEMPLATE_NOT_COLLECTING",
            details={
                "path": str(path),
                "status": buffer.get("status"),
                "next_action": "start a new paste only after the current plan is reviewed",
            },
        )

    if effective_dry_run:
        return envelope.ok(
            "dry run: would discard the collecting template buffer",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "reset_template",
                        "path": str(path),
                        "chunk_count": len(buffer.get("chunks") or []),
                    }
                ]
            },
            data={"path": str(path), "sprint": sprint_name, "status": "collecting"},
            warnings=warnings,
        )

    with locking.lock_for(path):
        admin_name = rbac.require_admin(admin, env)
        current = _load_buffer(path)
        if current is not None and current.get("status") == "collecting":
            path.unlink(missing_ok=True)
    diagnostics.log(
        "template.reset", path=str(path), sprint=sprint_name, admin=admin_name
    )
    return envelope.ok(
        f"discarded the collecting template buffer for {sprint_name}",
        data={"path": str(path), "sprint": sprint_name, "status": "none"},
        warnings=warnings,
    )


__all__ = ("buffer_path", "ingest", "status", "reset")
