"""``dedup search``, ``resolve``, ``escalate``, ``decide``, and ``show``.

The command layer owns identity, the lock, the Draft write, the audit entry, and
the dedup-log append. The scoring and the corpus live in :mod:`tasklib.dedup`;
nothing here invents a number.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

from .. import checkpoint, dedup, envelope, feature, intake, locking, model, plan as plan_engine, rbac
from ..errors import TaskError, UsageError
from . import capture
from . import draft as draft_commands

SKILL = "task-intake"

_CHOICES = ("new", "update", "cancel")
_TASK_ID = re.compile(r"^(?P<developer>.+)-T\d+$")
_OWN_TASK = re.compile(r"^.+-T\d+$")


# ── shared helpers ──────────────────────────────────────────────────────────


def _task_or_error(metadata: Mapping[str, Any], task_id: str, path: Path) -> Mapping[str, Any]:
    task = intake.find_task(metadata, task_id)
    if task is None:
        raise TaskError(
            f"تسک `{task_id}` در این پیش نویس نیست",
            code="TASK_NOT_FOUND",
            details={"task_id": task_id, "path": str(path)},
        )
    return task


def _require_open(task: Mapping[str, Any], *, task_id: str, path: Path) -> None:
    state = str(task.get("state") or "")
    if state == "cancelled":
        raise TaskError(
            f"تسک `{task_id}` لغو شده است؛ تکراری زدایی آن را تغییر نمی دهد",
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "state": state},
        )
    if state not in ("drafting", "ready", "needs_refinement"):
        raise TaskError(
            f"تسک `{task_id}` در وضعیت `{state}` است؛ تغییر تکراری زدایی به بازگشت برای "
            "اصلاح یا ویرایش مدیر نیاز دارد",
            code="TASK_NOT_EDITABLE",
            details={"task_id": task_id, "state": state},
        )


def _dedup_data(task: Mapping[str, Any], extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    data = {
        "task_id": task.get("id"),
        "dedup_status": task.get("dedup_status"),
        "dedup_reason": task.get("dedup_reason"),
        "dedup_candidates": task.get("dedup_candidates") or [],
        "dedup_resolution": task.get("dedup_resolution"),
        "dedup_resolution_key": task.get("dedup_resolution_key"),
        "dedup_override": task.get("dedup_override"),
        "dedup_resolved_by": task.get("dedup_resolved_by"),
        "dedup_resolved_at": task.get("dedup_resolved_at"),
        "dedup_log_ref": task.get("dedup_log_ref"),
    }
    if extra:
        data.update(dict(extra))
    return data


def _admin_payload(
    *,
    sprint: str,
    developer: str,
    task: Mapping[str, Any],
    reason: str,
    candidates: Any,
    env: Mapping[str, str] | None,
) -> dict[str, Any]:
    """The private DM payload for #30; no transport is called here."""
    recipients = rbac.admins(dict(env) if env is not None else None)
    return {
        "audience": "admins",
        "channel": "dm",
        "fallback_channel": "management",
        "team_channel": False,
        "recipients": recipients,
        "sprint": sprint,
        "developer": developer,
        "task_id": task.get("id"),
        "task_title": task.get("title"),
        "reason": reason,
        "candidates": candidates or [],
        "summary": (
            f"{task.get('id')} — {task.get('title')} به تصمیم تکراری‌زدایی نیاز دارد "
            f"({reason})."
        ),
        "choices": list(_CHOICES),
    }


def _log_context(
    vault: Path,
    *,
    sprint: str,
    sprint_number: int | None,
) -> dict[str, Any]:
    metadata = dedup.load_log(vault, sprint, sprint_number=sprint_number)
    return metadata


def _log_search(
    vault: Path,
    *,
    sprint: str,
    sprint_number: int | None,
    developer: str,
    task: Mapping[str, Any],
    status: str,
    candidates: Any,
    query: str | None,
    corpus: Mapping[str, Any],
    actor: str,
) -> str:
    existing = dedup.matching_search_entry(
        _log_context(vault, sprint=sprint, sprint_number=sprint_number),
        task_id=str(task.get("id")),
        status=status,
        candidates=candidates,
    )
    if existing is not None:
        return str(existing.get("log_id"))
    entry, _metadata = dedup.append_entry(
        vault,
        sprint=sprint,
        sprint_number=sprint_number,
        developer=developer,
        task=task,
        action="search",
        status=status,
        decision=None,
        actor=actor,
        query=query,
        corpus=corpus,
        candidates=candidates,
    )
    return str(entry["log_id"])


def _log_decision(
    vault: Path,
    *,
    sprint: str,
    sprint_number: int | None,
    developer: str,
    task: Mapping[str, Any],
    action: str,
    status: str,
    decision: str | None,
    actor: str,
    candidates: Any,
    query: str | None,
    corpus: Mapping[str, Any],
    rationale: str | None,
    escalation: Mapping[str, Any],
    resulting_key: str | None,
) -> str:
    entry, _metadata = dedup.append_entry(
        vault,
        sprint=sprint,
        sprint_number=sprint_number,
        developer=developer,
        task=task,
        action=action,
        status=status,
        decision=decision,
        actor=actor,
        query=query,
        corpus=corpus,
        candidates=candidates,
        rationale=rationale,
        escalation=escalation,
        resulting_jira_key=resulting_key,
    )
    return str(entry["log_id"])


def _candidate_hard(task: Mapping[str, Any]) -> bool:
    return (
        task.get("dedup_status") == "escalated"
        and task.get("dedup_reason") == "hard_collision"
    ) or dedup.candidate_hard(task.get("dedup_candidates") or [])


def _candidate_for_key(task: Mapping[str, Any], key: str) -> Mapping[str, Any] | None:
    for candidate in task.get("dedup_candidates") or []:
        if isinstance(candidate, Mapping) and str(candidate.get("key")) == str(key):
            return candidate
    return None


def _update_validation(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    task: Mapping[str, Any],
    key: str,
    admin: bool,
    env: Mapping[str, str] | None,
    config_path: str | None = None,
) -> dict[str, Any]:
    """Return ``{"ok": bool, "escalation": reason|None, ...}`` for one key."""
    value = str(key or "").strip()
    if not value:
        return {"ok": False, "reason": "key_required"}
    path = draft_commands.draft_path(vault, sprint, developer)
    own = intake.find_task(
        {"tasks": _all_tasks_in_draft(path)}, value
    ) if _OWN_TASK.match(value) else None
    if own is not None:
        if str(own.get("id")) == str(task.get("id")):
            return {"ok": False, "reason": "same_task"}
        jira = own.get("jira") if isinstance(own.get("jira"), Mapping) else {}
        resolved_key = str(jira.get("key") or value)
        return {
            "ok": True,
            "resolution_key": resolved_key,
            "own_task_id": own.get("id"),
            "issue": None,
        }
    if _OWN_TASK.match(value):
        owner = _task_owner(vault, sprint, value)
        if owner is not None and owner != developer:
            return {"ok": False, "escalation": "update_other_developer"}

    issue = dedup.issue_for_key(
        vault, value, config_path=config_path, env=env
    )
    if issue is None:
        return {"ok": False, "reason": "jira_unavailable_or_unknown_key"}
    project = dedup.project_key(vault, config_path)
    issue_project = str(issue.get("project") or "")
    issue_key = str(issue.get("key") or value)
    if issue_project and project and issue_project != project:
        return {"ok": False, "reason": "project_mismatch"}
    if project and not issue_key.startswith(f"{project}-"):
        return {"ok": False, "reason": "project_mismatch"}

    if issue.get("closed"):
        return {"ok": False, "escalation": "update_done", "issue": issue}
    other_sprint = issue.get("sprint")
    if other_sprint and str(other_sprint) != str(sprint):
        return {"ok": False, "escalation": "update_other_sprint", "issue": issue}
    references = dedup.key_references(vault, sprint)
    linked = [
        ref
        for ref in references.get(issue_key, [])
        if not (
            ref["developer"] == developer
            and str(ref["task_id"]) == str(task.get("id"))
        )
    ]
    if linked:
        # A key linked to another developer is a hard collision. A key linked
        # to the developer's own other task is that task's update target.
        if any(ref["developer"] != developer for ref in linked):
            return {
                "ok": False,
                "escalation": "update_linked_elsewhere",
                "issue": issue,
            }
    candidate = _candidate_for_key(task, issue_key)
    issue_assignee = str(
        (candidate or {}).get("assignee") or issue.get("assignee") or ""
    ).strip().lower()
    if not admin and issue_assignee and issue_assignee != str(task.get("assignee")).lower():
        return {"ok": False, "escalation": "update_assignee", "issue": issue}
    return {"ok": True, "resolution_key": issue_key, "issue": issue}


def _task_owner(vault: Path, sprint: str, task_id: str) -> str | None:
    for draft in dedup._read_drafts(vault, sprint):
        for item in draft.get("tasks") or []:
            if isinstance(item, Mapping) and str(item.get("id")) == str(task_id):
                return str(draft.get("developer") or "")
    return None


def _all_tasks_in_draft(path: Path) -> list[Mapping[str, Any]]:
    try:
        metadata, _body = draft_commands.load_draft(path)
    except TaskError:
        return []
    return [
        task
        for task in metadata.get("tasks") or []
        if isinstance(task, Mapping)
    ]


def _set_escalated(
    metadata: dict[str, Any],
    task: dict[str, Any],
    *,
    reason: str,
    actor: str,
    role: str,
) -> None:
    task["dedup_status"] = "escalated"
    task["dedup_reason"] = reason
    task["dedup_resolution"] = None
    task["dedup_resolution_key"] = None
    task["dedup_resolved_by"] = actor
    task["dedup_resolved_at"] = model.now_iso()
    if task.get("state") == "ready":
        allowed, _why = model.transition_allowed("ready", "drafting", role)
        if allowed:
            task["state"] = "drafting"
            capture.audit(
                metadata,
                actor=actor,
                role=role,
                action="intake.resumed",
                task_id=str(task.get("id")),
                detail="dedup escalation reopened the task",
            )
    capture.audit(
        metadata,
        actor=actor,
        role=role,
        action="dedup.escalated",
        task_id=str(task.get("id")),
        detail=reason,
    )


# ── search ──────────────────────────────────────────────────────────────────


def search(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    task_id: str,
    actor: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    warnings = list(state.warnings)
    at = model.now_iso()

    def apply(metadata: dict[str, Any], role: str, *, write: bool) -> dict[str, Any]:
        task = _task_or_error(metadata, task_id, path)
        _require_open(task, task_id=task_id, path=path)
        if not str(task.get("title") or "").strip():
            raise TaskError(
                f"تسک `{task_id}` عنوان ندارد؛ تکراری زدایی نمی تواند جستجو کند",
                code="TASK_INCOMPLETE",
                details={"task_id": task_id, "missing_fields": ["title"]},
            )
        corpus = dedup.search_corpus(
            vault,
            sprint=sprint_name,
            sprint_number=metadata.get("sprint_number"),
            developer=developer_name,
            task=task,
            config=dedup.load_config(vault, config_path),
            env=env,
            config_path=config_path,
        )
        warnings.extend(corpus.warnings)
        if task.get("state") == "ready" and corpus.status != "clear":
            task["state"] = "drafting"
            task["updated_at"] = at
            task["updated_by"] = actor_name
            capture.audit(
                metadata,
                actor=actor_name,
                role=role,
                action="intake.resumed",
                task_id=task_id,
                detail="dedup reopened the task for clarification",
            )
        task["dedup_status"] = corpus.status
        task["dedup_reason"] = corpus.reason
        task["dedup_candidates"] = corpus.candidates
        if corpus.status != "clear":
            task["dedup_resolution"] = None
            task["dedup_resolution_key"] = None
            task["dedup_override"] = False
            task["dedup_resolved_by"] = None
            task["dedup_resolved_at"] = None
        log_ref = None
        if write:
            log_ref = _log_search(
                vault,
                sprint=sprint_name,
                sprint_number=metadata.get("sprint_number"),
                developer=developer_name,
                task=task,
                status=corpus.status,
                candidates=corpus.candidates,
                query=corpus.query,
                corpus=corpus.counts,
                actor=actor_name,
            )
            task["dedup_log_ref"] = log_ref
        capture.audit(
            metadata,
            actor=actor_name,
            role=role,
            action="dedup.searched",
            task_id=task_id,
            detail=(
                f"status={corpus.status} candidates={len(corpus.candidates)} "
                f"hard={corpus.hard_collision}"
            ),
        )
        capture.finish(metadata, actor=actor_name, material_change=True)
        return {
            "corpus": corpus,
            "task": task,
            "log_ref": log_ref,
        }

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        outcome = apply(metadata, identity.actor_role, write=False)
        corpus = outcome["corpus"]
        return envelope.ok(
            f"اجرای آزمایشی: تکراری‌زدایی برای {task_id} جست‌وجو می‌شد "
            f"({corpus.status}، {len(corpus.candidates)} کاندید)",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "dedup_search",
                        "path": str(path),
                        "task_id": task_id,
                        "dedup_status": corpus.status,
                        "dedup_reason": corpus.reason,
                        "candidate_keys": [item.get("key") for item in corpus.candidates],
                        "query": corpus.query,
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data=capture.task_data(
                path,
                metadata,
                task_id=task_id,
                extra=_dedup_data(
                    outcome["task"],
                    {
                        "candidates": corpus.candidates,
                        "query": corpus.query,
                        "corpus": corpus.counts,
                        "hard_collision": corpus.hard_collision,
                    },
                ),
            ),
            warnings=warnings,
        )

    lock_path = dedup.log_path(vault, sprint_name)
    with locking.lock_for(lock_path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, _body = draft_commands.load_draft(path)
        capture.check_base_revision(metadata, path, base_revision)
        outcome = apply(metadata, identity.actor_role, write=True)
        capture.validate_and_save(path, metadata)

    corpus = outcome["corpus"]
    data = capture.task_data(
        path,
        metadata,
        task_id=task_id,
        extra=_dedup_data(
            outcome["task"],
            {
                "candidates": corpus.candidates,
                "query": corpus.query,
                "corpus": corpus.counts,
                "hard_collision": corpus.hard_collision,
            },
        ),
    )
    if corpus.status == "clear":
        message = f"{task_id}: کاندید تکراری ندارد؛ وضعیت تسک clear است"
    elif corpus.status == "escalated":
        message = (
            f"{task_id} تداخل سخت دارد؛ به مدیر ارجاع شد و گزینه به‌روزرسانی به "
            "توسعه‌دهنده پیشنهاد نمی‌شود"
        )
    elif corpus.reason == "jira_unavailable":
        message = (
            f"{task_id} چون Jira در دسترس نیست تکراری‌زدایی نشد؛ در وضعیت "
            "needs_clarification می‌ماند و هرگز clear نمی‌شود"
        )
    else:
        message = (
            f"{task_id} {len(corpus.candidates)} کاندید تکراری دارد؛ "
            "توسعه‌دهنده باید new، update یا cancel را انتخاب کند"
        )
    return envelope.ok(message, data=data, warnings=warnings)


# ── resolve ─────────────────────────────────────────────────────────────────


def resolve(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    task_id: str,
    choice: str,
    key: str | None = None,
    rationale: str | None = None,
    actor: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    if choice not in _CHOICES:
        raise UsageError(
            f"--choice must be one of {', '.join(_CHOICES)}, got {choice!r}",
            details={"accepted": list(_CHOICES)},
        )
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    warnings = list(state.warnings)
    at = model.now_iso()

    def apply(metadata: dict[str, Any], role: str, *, write: bool) -> dict[str, Any]:
        task = _task_or_error(metadata, task_id, path)
        _require_open(task, task_id=task_id, path=path)
        if task.get("dedup_status") == "escalated" and choice != "cancel":
            raise TaskError(
                f"`{task_id}` ارجاع شده است؛ فقط مدیر با `dedup decide` می تواند تصمیم بگیرد",
                code="DEDUP_REQUIRED",
                details={"task_id": task_id, "dedup_status": "escalated"},
            )
        existing = task.get("dedup_resolution")
        existing_key = task.get("dedup_resolution_key")
        if existing:
            same = existing == (
                "update_existing" if choice == "update" else choice
            )
            if same and (choice != "update" or str(existing_key) == str(key)):
                return {"already": True, "task": task, "log_ref": task.get("dedup_log_ref")}
            if task.get("dedup_override"):
                raise TaskError(
                    f"`{task_id}` پیش تر جایگزینی مدیر دارد؛ تصمیم آن با ادمین است",
                    code="ALREADY_DECIDED",
                    details={
                        "task_id": task_id,
                        "winner": {
                            "choice": existing,
                            "key": existing_key,
                            "by": task.get("dedup_resolved_by"),
                        },
                    },
                )
            # A developer correction is a new log entry, never an edit of the
            # old one. After ready, the change reopens the task for drafting.
            if task.get("state") == "ready":
                allowed, _why = model.transition_allowed("ready", "drafting", role)
                if allowed:
                    task["state"] = "drafting"
                    capture.audit(
                        metadata,
                        actor=actor_name,
                        role=role,
                        action="intake.resumed",
                        task_id=task_id,
                        detail="dedup decision changed after ready",
                    )
            if str(task.get("state")) not in ("drafting", "needs_refinement"):
                raise TaskError(
                    f"`{task_id}` در وضعیت `{task.get('state')}` با تصمیم تکراری زدایی "
                    "است؛ نخست تسک را باز کنید",
                    code="TASK_NOT_EDITABLE",
                    details={"task_id": task_id, "state": task.get("state")},
                )

        hard = _candidate_hard(task)
        escalation: dict[str, Any] = {
            "triggered": False,
            "reason": None,
            "manager": None,
            "manager_decision": None,
        }
        if hard and choice in ("new", "update"):
            _set_escalated(metadata, task, reason="hard_collision", actor=actor_name, role=role)
            log_ref = None
            if write:
                log_ref = _log_decision(
                    vault,
                    sprint=sprint_name,
                    sprint_number=metadata.get("sprint_number"),
                    developer=developer_name,
                    task=task,
                    action="escalate",
                    status="escalated",
                    decision="escalated",
                    actor=actor_name,
                    candidates=task.get("dedup_candidates") or [],
                    query=None,
                    corpus={},
                    rationale=rationale,
                    escalation={
                        "triggered": True,
                        "reason": "hard_collision",
                        "manager": None,
                        "manager_decision": None,
                    },
                    resulting_key=None,
                )
                task["dedup_log_ref"] = log_ref
            capture.finish(metadata, actor=actor_name, material_change=True)
            return {"escalated": True, "reason": "hard_collision", "task": task, "log_ref": log_ref}

        resolution = "update_existing" if choice == "update" else choice
        resolution_key = None
        if choice == "update":
            validation = _update_validation(
                vault,
                sprint=sprint_name,
                developer=developer_name,
                task=task,
                key=key or "",
                admin=False,
                env=env,
                config_path=config_path,
            )
            if not validation.get("ok"):
                reason = validation.get("reason")
                escalation_reason = validation.get("escalation")
                if escalation_reason:
                    _set_escalated(
                        metadata,
                        task,
                        reason=str(escalation_reason),
                        actor=actor_name,
                        role=role,
                    )
                    if write:
                        task["dedup_log_ref"] = _log_decision(
                            vault,
                            sprint=sprint_name,
                            sprint_number=metadata.get("sprint_number"),
                            developer=developer_name,
                            task=task,
                            action="resolve",
                            status="escalated",
                            decision="escalated",
                            actor=actor_name,
                            candidates=task.get("dedup_candidates") or [],
                            query=None,
                            corpus={},
                            rationale=rationale or str(escalation_reason),
                            escalation={
                                "triggered": True,
                                "reason": escalation_reason,
                                "manager": None,
                                "manager_decision": None,
                            },
                            resulting_key=None,
                        )
                    capture.finish(metadata, actor=actor_name, material_change=True)
                    return {
                        "escalated": True,
                        "reason": escalation_reason,
                        "task": task,
                        "log_ref": task.get("dedup_log_ref"),
                    }
                raise TaskError(
                    f"`{task_id}` نمی تواند `{key or '(no key)'}` را به روز کند؛ {reason}",
                    code="DEDUP_UPDATE_INVALID",
                    details={"task_id": task_id, "key": key, "reason": reason},
                )
            resolution_key = str(validation.get("resolution_key"))

        task["dedup_status"] = "clear"
        task["dedup_reason"] = None
        task["dedup_resolution"] = resolution
        task["dedup_resolution_key"] = resolution_key
        task["dedup_override"] = False
        task["dedup_resolved_by"] = actor_name
        task["dedup_resolved_at"] = at
        if choice == "cancel" and task.get("state") != "cancelled":
            allowed, why = model.transition_allowed(str(task.get("state")), "cancelled", role)
            if not allowed:
                raise TaskError(
                    f"تسک `{task_id}` لغو نمی شود؛ {why}",
                    code="TASK_NOT_EDITABLE",
                    details={"task_id": task_id, "state": task.get("state")},
                )
            task["state"] = "cancelled"
            capture.audit(
                metadata,
                actor=actor_name,
                role=role,
                action="task.cancelled",
                task_id=task_id,
                detail="duplicate",
            )
        log_ref = None
        if write:
            log_ref = _log_decision(
                vault,
                sprint=sprint_name,
                sprint_number=metadata.get("sprint_number"),
                developer=developer_name,
                task=task,
                action="resolve",
                status="clear",
                decision=resolution,
                actor=actor_name,
                candidates=task.get("dedup_candidates") or [],
                query=None,
                corpus={},
                rationale=rationale,
                escalation=escalation,
                resulting_key=resolution_key,
            )
            task["dedup_log_ref"] = log_ref
        capture.audit(
            metadata,
            actor=actor_name,
            role=role,
            action="dedup.resolved",
            task_id=task_id,
            detail=f"choice={resolution} key={resolution_key}",
        )
        capture.finish(metadata, actor=actor_name, material_change=True)
        return {"escalated": False, "task": task, "log_ref": log_ref}

    lock_path = dedup.log_path(vault, sprint_name)
    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        outcome = apply(metadata, identity.actor_role, write=False)
        return envelope.ok(
            f"اجرای آزمایشی: تصمیم تکراری‌زدایی {choice} برای {task_id} ثبت می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "dedup_resolve",
                        "path": str(path),
                        "task_id": task_id,
                        "choice": choice,
                        "key": key,
                        "escalated": outcome.get("escalated"),
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data=capture.task_data(
                path, metadata, task_id=task_id, extra=_dedup_data(outcome["task"])
            ),
            warnings=warnings,
        )

    with locking.lock_for(lock_path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, _body = draft_commands.load_draft(path)
        capture.check_base_revision(metadata, path, base_revision)
        outcome = apply(metadata, identity.actor_role, write=True)
        if not outcome.get("already"):
            capture.validate_and_save(path, metadata)

    if outcome.get("already"):
        warnings.append(f"{task_id} already has that dedup decision; nothing changed")
        return envelope.ok(
            f"{task_id} از قبل تصمیم تکراری‌زدایی {choice} را دارد",
            data=capture.task_data(
                path,
                metadata,
                task_id=task_id,
                extra=_dedup_data(outcome["task"]),
            ),
            warnings=warnings,
        )

    if outcome.get("escalated"):
        reason = outcome.get("reason")
        data = capture.task_data(
            path,
            metadata,
            task_id=task_id,
            extra=_dedup_data(
                outcome["task"],
                {
                    "escalation": {"reason": reason},
                    "admin_payload": _admin_payload(
                        sprint=sprint_name,
                        developer=developer_name,
                        task=outcome["task"],
                        reason=str(reason),
                        candidates=outcome["task"].get("dedup_candidates") or [],
                        env=env,
                    ),
                },
            ),
        )
        return envelope.ok(
            f"{task_id} به تصمیم مدیر نیاز دارد: {reason}؛ در وضعیت escalated می‌ماند",
            data=data,
            warnings=warnings,
        )

    if choice == "cancel":
        warnings.extend(
            checkpoint.checkpoint(
                vault, developer=developer_name, sprint=sprint_name, event="task cancelled"
            )
        )
    data = capture.task_data(
        path, metadata, task_id=task_id, extra=_dedup_data(outcome["task"])
    )
    return envelope.ok(
        f"تصمیم تکراری‌زدایی برای {task_id} ثبت شد: {outcome['task'].get('dedup_resolution')}",
        data=data,
        warnings=warnings,
    )


# ── escalate ────────────────────────────────────────────────────────────────


def escalate(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    task_id: str,
    reason: str | None = None,
    actor: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    warnings = list(state.warnings)
    reason_key = "requested"
    rationale = (str(reason).strip() or "توسعه‌دهنده تصمیم مدیر را خواست")

    def apply(metadata: dict[str, Any], role: str, *, write: bool) -> dict[str, Any]:
        task = _task_or_error(metadata, task_id, path)
        _require_open(task, task_id=task_id, path=path)
        if task.get("dedup_status") == "escalated":
            return {"already": True, "task": task, "log_ref": task.get("dedup_log_ref")}
        _set_escalated(metadata, task, reason=reason_key, actor=actor_name, role=role)
        log_ref = None
        if write:
            log_ref = _log_decision(
                vault,
                sprint=sprint_name,
                sprint_number=metadata.get("sprint_number"),
                developer=developer_name,
                task=task,
                action="escalate",
                status="escalated",
                decision="escalated",
                actor=actor_name,
                candidates=task.get("dedup_candidates") or [],
                query=None,
                corpus={},
                rationale=rationale,
                escalation={
                    "triggered": True,
                    "reason": reason_key,
                    "manager": None,
                    "manager_decision": None,
                },
                resulting_key=None,
            )
            task["dedup_log_ref"] = log_ref
        capture.finish(metadata, actor=actor_name, material_change=True)
        return {"already": False, "task": task, "log_ref": log_ref}

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        outcome = apply(metadata, identity.actor_role, write=False)
        return envelope.ok(
            f"اجرای آزمایشی: {task_id} به ادمین‌ها ارجاع می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "dedup_escalate",
                        "path": str(path),
                        "task_id": task_id,
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data=capture.task_data(
                path, metadata, task_id=task_id, extra=_dedup_data(outcome["task"])
            ),
            warnings=warnings,
        )

    lock_path = dedup.log_path(vault, sprint_name)
    with locking.lock_for(lock_path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, _body = draft_commands.load_draft(path)
        capture.check_base_revision(metadata, path, base_revision)
        outcome = apply(metadata, identity.actor_role, write=True)
        if not outcome["already"]:
            capture.validate_and_save(path, metadata)

    payload = _admin_payload(
        sprint=sprint_name,
        developer=developer_name,
        task=outcome["task"],
        reason=reason_key,
        candidates=outcome["task"].get("dedup_candidates") or [],
        env=env,
    )
    data = capture.task_data(
        path,
        metadata,
        task_id=task_id,
        extra=_dedup_data(outcome["task"], {"admin_payload": payload}),
    )
    if outcome["already"]:
        warnings.append(f"{task_id} was already escalated; nothing changed")
    return envelope.ok(
        f"{task_id} به مدیر ارجاع شد؛ اقدامی از سوی توسعه‌دهنده لازم نیست",
        data=data,
        warnings=warnings,
    )


# ── decide (admin) ──────────────────────────────────────────────────────────


def decide(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    task_id: str,
    choice: str,
    key: str | None = None,
    override: bool = False,
    rationale: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    if choice not in _CHOICES:
        raise UsageError(
            f"--choice must be one of {', '.join(_CHOICES)}, got {choice!r}",
            details={"accepted": list(_CHOICES)},
        )
    admin_name = rbac.require_admin(admin, env)
    match = _TASK_ID.match(str(task_id or ""))
    if not match:
        raise UsageError(
            "task ids look like <developer>-T<n>, for example jane.doe-T2",
            details={"task_id": task_id},
        )
    developer_name = rbac.normalize(match.group("developer"))
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    if not path.is_file():
        raise TaskError(
            f"برای `{developer_name}` در `{sprint_name}` پیش نویسی نیست",
            code="DRAFT_NOT_FOUND",
            details={"path": str(path)},
        )
    warnings = list(state.warnings)
    at = model.now_iso()

    def apply(metadata: dict[str, Any], *, write: bool) -> dict[str, Any]:
        task = _task_or_error(metadata, task_id, path)
        if task.get("state") == "cancelled":
            raise TaskError(
                f"تسک `{task_id}` لغو شده است؛ چیزی برای تصمیم نیست",
                code="TASK_NOT_EDITABLE",
                details={"task_id": task_id, "state": "cancelled"},
            )
        self_consent_roles = [
            role
            for role, party in (
                ("creator", rbac.normalize(task.get("creator"))),
                ("assignee", rbac.normalize(task.get("assignee"))),
            )
            if admin_name and admin_name == party
        ]
        existing = task.get("dedup_resolution")
        existing_key = task.get("dedup_resolution_key")
        desired = "update_existing" if choice == "update" else choice
        if existing:
            if existing == desired and (choice != "update" or str(existing_key) == str(key)):
                return {"already": True, "task": task, "log_ref": task.get("dedup_log_ref")}
            raise TaskError(
                f"`{task_id}` پیش تر تصمیم تکراری زدایی دارد؛ نخستین تصمیم معتبر است",
                code="ALREADY_DECIDED",
                details={
                    "task_id": task_id,
                    "winner": {
                        "choice": existing,
                        "key": existing_key,
                        "by": task.get("dedup_resolved_by"),
                    },
                },
            )

        was_escalated = task.get("dedup_status") == "escalated"
        previous_reason = task.get("dedup_reason")
        hard = _candidate_hard(task)
        resolution_key = None
        if choice == "update":
            validation = _update_validation(
                vault,
                sprint=sprint_name,
                developer=developer_name,
                task=task,
                key=key or "",
                admin=True,
                env=env,
                config_path=config_path,
            )
            if not validation.get("ok"):
                reason = validation.get("reason") or validation.get("escalation")
                raise TaskError(
                    f"`{task_id}` نمی تواند `{key or '(no key)'}` را به روز کند؛ {reason}",
                    code="DEDUP_UPDATE_INVALID",
                    details={"task_id": task_id, "key": key, "reason": reason},
                )
            resolution_key = str(validation.get("resolution_key"))
        task["dedup_status"] = "clear"
        task["dedup_reason"] = None
        task["dedup_resolution"] = desired
        task["dedup_resolution_key"] = resolution_key
        task["dedup_override"] = bool(choice == "new" and hard)
        task["dedup_resolved_by"] = admin_name
        task["dedup_resolved_at"] = at
        if choice == "cancel":
            allowed, why = model.transition_allowed(str(task.get("state")), "cancelled", "manager")
            if not allowed:
                raise TaskError(
                    f"تسک `{task_id}` لغو نمی شود؛ {why}",
                    code="TASK_NOT_EDITABLE",
                    details={"task_id": task_id, "state": task.get("state")},
                )
            task["state"] = "cancelled"
            capture.audit(
                metadata,
                actor=admin_name,
                role="manager",
                action="task.cancelled",
                task_id=task_id,
                detail="duplicate (manager decision)",
            )
        log_ref = None
        if write:
            log_ref = _log_decision(
                vault,
                sprint=sprint_name,
                sprint_number=metadata.get("sprint_number"),
                developer=developer_name,
                task=task,
                action="decide",
                status="clear",
                decision=desired,
                actor=admin_name,
                candidates=task.get("dedup_candidates") or [],
                query=None,
                corpus={},
                rationale=rationale,
                escalation={
                    "triggered": was_escalated,
                    "reason": previous_reason if was_escalated else None,
                    "manager": admin_name if was_escalated else None,
                    "manager_decision": desired if was_escalated else None,
                },
                resulting_key=resolution_key,
            )
            task["dedup_log_ref"] = log_ref
        capture.audit(
            metadata,
            actor=admin_name,
            role="manager",
            action="dedup.decided",
            task_id=task_id,
            detail=f"choice={desired} key={resolution_key} override={task['dedup_override']}",
        )
        if self_consent_roles:
            # D2: an admin deciding their own dedup question is marked and
            # audited separately, like a self-consent.
            task["self_consented"] = True
            task["consent_source"] = "self_consent"
            if task.get("manager_consent") == "approved":
                task["consent_hash"] = plan_engine.task_hash(task)
            capture.audit(
                metadata,
                actor=admin_name,
                role="manager",
                action="dedup.self_consented",
                task_id=task_id,
                detail=(
                    f"task {task_id} self-consented by {admin_name} "
                    f"as {', '.join(dict.fromkeys(self_consent_roles))}"
                ),
            )
        capture.finish(metadata, actor=admin_name, material_change=True)
        return {"already": False, "task": task, "log_ref": log_ref}

    if effective_dry_run:
        metadata, _body = draft_commands.load_draft(path)
        outcome = apply(metadata, write=False)
        return envelope.ok(
            f"اجرای آزمایشی: تصمیم تکراری‌زدایی مدیر ({choice}) برای {task_id} ثبت می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "dedup_decide",
                        "path": str(path),
                        "task_id": task_id,
                        "choice": choice,
                        "override": override,
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data=capture.task_data(
                path, metadata, task_id=task_id, extra=_dedup_data(outcome["task"])
            ),
            warnings=warnings,
        )

    lock_path = dedup.log_path(vault, sprint_name)
    with locking.lock_for(lock_path):
        rbac.require_admin(admin, env)
        metadata, _body = draft_commands.load_draft(path)
        capture.check_base_revision(metadata, path, base_revision)
        outcome = apply(metadata, write=True)
        if not outcome.get("already"):
            capture.validate_and_save(path, metadata)

    if outcome.get("already"):
        warnings.append(f"{task_id} already has that decision; nothing changed")
        return envelope.ok(
            f"{task_id} از قبل تصمیم تکراری‌زدایی {choice} را دارد",
            data=capture.task_data(
                path, metadata, task_id=task_id, extra=_dedup_data(outcome["task"])
            ),
            warnings=warnings,
        )

    if choice == "cancel":
        warnings.extend(
            checkpoint.checkpoint(
                vault, developer=developer_name, sprint=sprint_name, event="task cancelled"
            )
        )
    return envelope.ok(
        f"تصمیم تکراری‌زدایی مدیر ({choice}) برای {task_id} ثبت شد",
        data=capture.task_data(
            path, metadata, task_id=task_id, extra=_dedup_data(outcome["task"])
        ),
        warnings=warnings,
    )


# ── show (read-only) ────────────────────────────────────────────────────────


def show(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    task_id: str,
    actor: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    capture.assert_scrum(vault, sprint_name)
    path = draft_commands.draft_path(vault, sprint_name, developer_name)
    metadata, _body = draft_commands.load_draft(path)
    task = _task_or_error(metadata, task_id, path)
    log = dedup.load_log(vault, sprint_name, sprint_number=metadata.get("sprint_number"))
    entries = dedup.find_entries(log, task_id)
    return envelope.ok(
        f"تکراری‌زدایی {task_id} در وضعیت {task.get('dedup_status')} است "
        f"({len(entries)} ورودی دفتر)",
        data=capture.task_data(
            path,
            metadata,
            task_id=task_id,
            extra=_dedup_data(task, {"entries": entries}),
        ),
    )
