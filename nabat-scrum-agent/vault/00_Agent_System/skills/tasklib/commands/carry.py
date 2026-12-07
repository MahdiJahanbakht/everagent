"""``carry open``, ``carry collect``, ``carry propose``, and ``carry status``.

The carry helper opens the closing sprint's review record, joins Jira's not-Done
issues to written Draft tasks by key, sends one clarification DM per developer,
and records the developer's proposal verbatim. It never decides, never writes
Jira, and never writes a Draft: decisions, apply, and the successor import
belong to the next ticket.

The record is ``01_Sprints/<Sprint>/planning/carry-over-review.md`` under
``planning/.locks/carry-over-review.lock``. It is append-only at entry level; a
correction before a decision replaces that task's proposal with a new version.
"""

from __future__ import annotations

import copy
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

import frontmatter
import yaml

from .. import atomic, carry, envelope, feature, locking, model, rbac
from ..errors import TaskError, UsageError
from ..transports import mattermost
from ..transports.fixture import FixtureWriteTransport
from ..transports.jira import JiraTransport, JiraUnavailable
from . import draft as draft_commands
from . import review as review_commands

SKILL = "task-approval"

CARRY_NOT_FOUND = "CARRY_NOT_FOUND"
CARRY_CLOSED = "CARRY_CLOSED"
CARRY_AMBIGUOUS = "CARRY_AMBIGUOUS"
CARRY_REPLY_INVALID = "CARRY_REPLY_INVALID"
CARRY_JIRA_UNAVAILABLE = "CARRY_JIRA_UNAVAILABLE"


# ── Paths and the record ────────────────────────────────────────────────────


def carry_path(vault: Path, sprint: str) -> Path:
    return carry.review_path(vault, draft_commands._safe_sprint_name(sprint))


def lock_path(vault: Path, sprint: str) -> Path:
    return carry.lock_path(vault, draft_commands._safe_sprint_name(sprint))


def load_record(path: Path) -> dict[str, Any] | None:
    if not Path(path).is_file():
        return None
    try:
        document = frontmatter.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise TaskError(
            "the carry-over record is unreadable; ask an operator to repair it",
            code=CARRY_NOT_FOUND,
            details={"path": str(path), "error": str(exc)},
        ) from exc
    metadata = document.metadata if isinstance(document.metadata, dict) else {}
    if not metadata:
        raise TaskError(
            "the carry-over record has no frontmatter; ask an operator to repair it",
            code=CARRY_NOT_FOUND,
            details={"path": str(path)},
        )
    return model.jsonable(metadata)


def save_record(vault: Path, sprint: str, record: Mapping[str, Any]) -> None:
    path = carry_path(vault, sprint)
    with locking.FileLock(path, path=lock_path(vault, sprint)):
        atomic.atomic_write_text(path, carry.render_document(record))


def _context(vault: Path, sprint: str, config_path: str | None) -> dict[str, Any]:
    return review_commands.sprint_context(vault, sprint, config_path=config_path)


def _raw_sprint(vault: Path, name: str) -> Mapping[str, Any]:
    for sprint in draft_commands._registry_sprints(Path(vault)) or []:
        if str(sprint.get("name") or "") == name:
            return sprint
    return {}


def _iso(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat()


def _role(actor: str, env: Mapping[str, str] | None) -> str:
    return "manager" if rbac.is_admin(actor, dict(env) if env else None) else "agent"


def _transport(env: Mapping[str, str] | None) -> Any:
    return mattermost.transport_for(dict(env) if env is not None else None)


def jira_transport_for(env: Mapping[str, str] | None = None) -> Any:
    """Select the fixture in tests, the read MCP transport otherwise."""
    source = dict(env) if env is not None else dict(os.environ)
    fixture = source.get("TASK_JIRA_FIXTURE")
    if fixture:
        return FixtureWriteTransport(fixture)
    return JiraTransport()


def _candidate(record: Mapping[str, Any], task_id: str) -> Mapping[str, Any]:
    for item in record.get("candidates") or []:
        if isinstance(item, Mapping) and str(item.get("task_id")) == str(task_id):
            return item
    raise TaskError(
        f"{task_id} is not a carry-over candidate for this sprint",
        code=CARRY_AMBIGUOUS,
        details={"task_id": task_id, "candidates": _candidate_ids(record)},
    )


def _candidate_ids(record: Mapping[str, Any]) -> list[str]:
    return sorted(
        str(item.get("task_id"))
        for item in record.get("candidates") or []
        if isinstance(item, Mapping)
    )


def _summary_data(
    record: Mapping[str, Any],
    *,
    now: datetime,
    reply_deadline: datetime | None,
) -> dict[str, Any]:
    return carry.summary(record, now=now, reply_deadline=reply_deadline)


# ── open ────────────────────────────────────────────────────────────────────


def open_review(
    vault: Path,
    *,
    sprint: str,
    now_value: str | None = None,
    actor: str | None = None,
    send: bool = True,
    dry_run: bool = False,
    config_path: str | None = None,
    env: Mapping[str, str] | None = None,
) -> envelope.Envelope:
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = _context(vault, sprint, config_path)
    sprint_name = str(context["name"])
    schedule = carry.schedule_from_context(context)
    now = review_commands.parse_now(now_value, context["timezone"])
    actor_name = rbac.normalize(actor) or "agent"
    role = _role(actor_name, env)
    path = carry_path(vault, sprint_name)
    warnings: list[str] = []

    if schedule.status == "zero_workdays":
        record = load_record(path)
        if record is None:
            at = _iso(now)
            record = carry.new_record(
                sprint=sprint_name,
                sprint_number=context["number"],
                timezone=str(context["timezone_name"]),
                opened_at=at,
                close_tick=_iso(schedule.close_tick),
                decision_open_at=None,
            )
            record["audit"].append(
                carry.audit_entry(
                    record,
                    at=at,
                    by=actor_name,
                    role=role,
                    action="carry.review_skipped",
                    detail="zero_workdays: no opening, no DM, no report",
                )
            )
            if effective_dry_run:
                return envelope.ok(
                    f"dry run: {sprint_name} has no working days; nothing would open",
                    code="DRY_RUN",
                    dry_run=True,
                    details={
                        "planned": [
                            {
                                "action": "carry_open",
                                "status": "zero_workdays",
                                "path": str(path),
                            }
                        ]
                    },
                    data={
                        "sprint": sprint_name,
                        "sprint_number": context["number"],
                        "status": "zero_workdays",
                        "path": str(path),
                    },
                )
            save_record(vault, sprint_name, record)
        return envelope.ok(
            f"{sprint_name} has no working days; no carry-over review was opened",
            data={
                "sprint": sprint_name,
                "sprint_number": context["number"],
                "status": "zero_workdays",
                "open_at": None,
                "reply_deadline": None,
                "decision_open_at": None,
                "close_tick": _iso(schedule.close_tick),
                "path": str(path),
            },
            warnings=warnings,
        )

    assert schedule.open_at is not None
    if now < schedule.open_at:
        return envelope.ok(
            f"the carry-over review for {sprint_name} opens at {_iso(schedule.open_at)}",
            data={
                "sprint": sprint_name,
                "sprint_number": context["number"],
                "status": "scheduled",
                "open_at": _iso(schedule.open_at),
                "reply_deadline": carry.isoformat(schedule.reply_deadline),
                "decision_open_at": carry.isoformat(schedule.decision_open_at),
                "close_tick": _iso(schedule.close_tick),
                "path": str(path),
            },
            warnings=warnings,
        )

    existing = load_record(path)
    if existing is not None:
        return _resume(
            vault,
            sprint=sprint_name,
            record=existing,
            schedule=schedule,
            now=now,
            actor=actor_name,
            role=role,
            send=send,
            effective_dry_run=effective_dry_run,
            env=env,
        )

    raw = _raw_sprint(vault, sprint_name)
    jql = carry.candidate_jql(sprint_name, raw.get("jira_sprint_id"))
    try:
        issues = carry.search_issues(jira_transport_for(env), jql)
    except (JiraUnavailable, ValueError) as exc:
        raise TaskError(
            "Jira could not be read, so no carry-over candidates were recorded",
            code=CARRY_JIRA_UNAVAILABLE,
            details={"sprint": sprint_name, "query": jql, "error": str(exc)},
        ) from exc

    drafts = review_commands.load_drafts(vault, sprint_name)
    mapping = draft_commands.load_team_mapping(vault)
    at = _iso(now)
    candidates, unmatched, build_warnings = carry.build_candidates(
        issues, drafts, mapping, sprint=sprint_name, now=at
    )
    warnings.extend(build_warnings)
    text = carry.render_report(
        sprint=sprint_name,
        candidates=candidates,
        unmatched=unmatched,
        reply_deadline=schedule.reply_deadline,
        close_tick=schedule.close_tick,
    )
    dms = {
        developer: carry.render_dm(
            developer,
            carry.candidates_for(candidates, developer),
            sprint=sprint_name,
            reply_deadline=schedule.reply_deadline,
        )
        for developer in carry.developers_of(candidates)
    }

    record = carry.new_record(
        sprint=sprint_name,
        sprint_number=context["number"],
        timezone=str(context["timezone_name"]),
        opened_at=_iso(schedule.open_at),
        close_tick=_iso(schedule.close_tick),
        decision_open_at=carry.isoformat(schedule.decision_open_at),
    )
    record["candidates"] = candidates
    record["unmatched"] = unmatched
    record["report_log"].append(
        carry.report_log_entry(at=_iso(schedule.open_at), kind="opened", text=text)
    )
    record["report"]["opened_sha256"] = carry.digest_text(text)
    record["audit"].append(
        carry.audit_entry(
            record,
            at=_iso(schedule.open_at),
            by=actor_name,
            role=role,
            action="carry.review_opened",
            detail=f"candidates={len(candidates)}; developers={len(dms)}",
        )
    )

    data = {
        "sprint": sprint_name,
        "sprint_number": context["number"],
        "status": "opened",
        "open_at": _iso(schedule.open_at),
        "reply_deadline": carry.isoformat(schedule.reply_deadline),
        "decision_open_at": carry.isoformat(schedule.decision_open_at),
        "close_tick": _iso(schedule.close_tick),
        "candidates": candidates,
        "unmatched": unmatched,
        "developers": sorted(dms),
        "report": {"text": text, "message_id": None, "permalink": None},
        "report_text": text,
        "path": str(path),
        "dms": [
            {"developer": developer, "text": message}
            for developer, message in sorted(dms.items())
        ],
    }
    if effective_dry_run:
        return envelope.ok(
            f"dry run: would open the carry-over review for {sprint_name}",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": [{"action": "carry_open", **data}]},
            data=data,
            warnings=warnings,
        )

    save_record(vault, sprint_name, record)

    posted: dict[str, Any] | None = None
    if send:
        try:
            posted = _transport(env).send_report(text)
            record["report"]["message_id"] = posted.get("id")
            record["report"]["permalink"] = posted.get("permalink")
            record["report"]["channel_id"] = posted.get("channel_id")
            record["updated_at"] = _iso(now)
            save_record(vault, sprint_name, record)
        except mattermost.MattermostUnavailable as exc:
            warnings.append(
                "the carry-over record is stored but the management report failed; "
                f"it can be retried: {exc}"
            )

    for developer in sorted(dms):
        try:
            sent = _transport(env).send_dm(developer, dms[developer])
        except mattermost.MattermostUnavailable as exc:
            warnings.append(f"the clarification DM to {developer} failed: {exc}")
            continue
        record["audit"].append(
            carry.audit_entry(
                record,
                at=at,
                by=actor_name,
                role=role,
                action="carry.dm_sent",
                detail=f"developer={developer}; message_id={sent.get('id')}",
            )
        )
    if dms:
        record["updated_at"] = _iso(now)
        save_record(vault, sprint_name, record)

    data["report"] = {
        "text": text,
        "message_id": (posted or {}).get("id"),
        "permalink": (posted or {}).get("permalink"),
    }
    message = (
        f"{sprint_name}: opened the carry-over review for {len(candidates)} candidate(s), "
        f"{len(dms)} developer(s), and {len(unmatched)} unmatched item(s)"
    )
    return envelope.ok(message, data=data, warnings=warnings)


def _resume(
    vault: Path,
    *,
    sprint: str,
    record: dict[str, Any],
    schedule: carry.Schedule,
    now: datetime,
    actor: str,
    role: str,
    send: bool,
    effective_dry_run: bool,
    env: Mapping[str, str] | None,
) -> envelope.Envelope:
    """Idempotent re-entry: never reopen, never resend, refresh unclarified."""
    warnings: list[str] = []
    at = _iso(now)
    if effective_dry_run:
        return envelope.ok(
            f"dry run: the carry-over review for {sprint} is already open; nothing would change",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "carry_open",
                        "status": "already_open",
                        "path": str(carry_path(vault, sprint)),
                    }
                ]
            },
            data={
                "sprint": sprint,
                "status": "already_open",
                "open_at": record.get("opened_at"),
                "reply_deadline": carry.isoformat(schedule.reply_deadline),
                "path": str(carry_path(vault, sprint)),
            },
            warnings=warnings,
        )
    if record.get("closed_at"):
        return envelope.ok(
            f"the carry-over review for {sprint} is closed",
            data={
                "sprint": sprint,
                "status": "closed",
                **_summary_data(
                    record, now=now, reply_deadline=schedule.reply_deadline
                ),
                "report": record.get("report"),
                "path": str(carry_path(vault, sprint)),
            },
            warnings=warnings,
        )

    changed = False
    if not effective_dry_run:
        before = len(record.get("audit") or [])
        carry.mark_unclarified(
            record,
            now=now,
            reply_deadline=schedule.reply_deadline,
            at=at,
            by=actor,
            role=role,
        )
        changed = len(record.get("audit") or []) > before

    if send and not effective_dry_run and not record.get("report", {}).get("message_id"):
        text = _opened_text(record)
        if text:
            try:
                posted = _transport(env).send_report(text)
                record["report"]["message_id"] = posted.get("id")
                record["report"]["permalink"] = posted.get("permalink")
                record["report"]["channel_id"] = posted.get("channel_id")
                changed = True
            except mattermost.MattermostUnavailable as exc:
                warnings.append(f"the stored carry-over report could not be posted: {exc}")

    if changed:
        record["updated_at"] = at
        save_record(vault, sprint, record)

    data = {
        "sprint": sprint,
        "sprint_number": record.get("sprint_number"),
        "status": "already_open",
        "open_at": record.get("opened_at"),
        "reply_deadline": carry.isoformat(schedule.reply_deadline),
        "decision_open_at": carry.isoformat(schedule.decision_open_at),
        "close_tick": record.get("close_tick"),
        "candidates": record.get("candidates") or [],
        "unmatched": record.get("unmatched") or [],
        "developers": carry.developers_of(record.get("candidates") or []),
        "report": {
            "text": _opened_text(record),
            "message_id": record.get("report", {}).get("message_id"),
            "permalink": record.get("report", {}).get("permalink"),
        },
        "path": str(carry_path(vault, sprint)),
        "unclarified": carry.unclarified_task_ids(
            record, now=now, reply_deadline=schedule.reply_deadline
        ),
    }
    return envelope.ok(
        f"the carry-over review for {sprint} is already open", data=data, warnings=warnings
    )


def _opened_text(record: Mapping[str, Any]) -> str | None:
    for entry in record.get("report_log") or []:
        if isinstance(entry, Mapping) and entry.get("kind") == "opened":
            return str(entry.get("text") or "")
    return None


# ── collect ─────────────────────────────────────────────────────────────────


def collect(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    reply: str,
    confirm: bool = False,
    now_value: str | None = None,
    actor: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: Mapping[str, str] | None = None,
) -> envelope.Envelope:
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = _context(vault, sprint, config_path)
    sprint_name = str(context["name"])
    schedule = carry.schedule_from_context(context)
    now = review_commands.parse_now(now_value, context["timezone"])
    writer = rbac.normalize(developer)
    if not writer:
        raise UsageError("--developer must not be empty", details={"developer": developer})
    actor_name = rbac.normalize(actor) or writer
    if actor_name != writer:
        from ..errors import Unauthorized

        raise Unauthorized(
            "you can only answer your own carry-over review; an admin supplies a "
            "proposal for an absent developer with `carry propose`",
            details={"actor": actor_name, "developer": writer, "command": "carry propose"},
        )

    path = carry_path(vault, sprint_name)
    record = load_record(path)
    if record is None:
        raise TaskError(
            f"no carry-over review exists for {sprint_name} yet",
            code=CARRY_NOT_FOUND,
            details={"sprint": sprint_name, "path": str(path)},
        )
    if record.get("closed_at"):
        raise TaskError(
            f"the carry-over review for {sprint_name} is closed",
            code=CARRY_CLOSED,
            details={"sprint": sprint_name, "closed_at": record.get("closed_at")},
        )

    candidates = carry.candidates_for(record.get("candidates") or [], writer)
    if not candidates:
        raise TaskError(
            f"{writer} has no carry-over candidate in {sprint_name}",
            code=CARRY_REPLY_INVALID,
            details={
                "developer": writer,
                "sprint": sprint_name,
                "errors": [f"no candidate tasks for {writer}"],
            },
        )

    parsed = carry.parse_reply(reply, candidates)
    if parsed.unknown_tasks:
        raise TaskError(
            "the reply names a task that is not a carry-over candidate; nothing was recorded",
            code=CARRY_AMBIGUOUS,
            details={
                "developer": writer,
                "unknown_tasks": parsed.unknown_tasks,
                "candidates": [str(item.get("task_id")) for item in candidates],
            },
        )
    if not parsed.ok:
        raise TaskError(
            "the carry-over reply is not valid; nothing was recorded",
            code=CARRY_REPLY_INVALID,
            details={
                "developer": writer,
                "accepted_form": carry.REPLY_FORM,
                "errors": parsed.errors,
            },
        )

    needs_confirmation = any(
        entry.kind in ("reduced", "extend") for entry in parsed.entries
    )
    if needs_confirmation and not confirm:
        return envelope.ok(
            "check the parsed carry-over proposal, then confirm it",
            data={
                "status": "confirmation_required",
                "sprint": sprint_name,
                "developer": writer,
                **parsed.to_data(),
                "confirmation_text": _confirmation_text(parsed.entries),
            },
        )

    proposals: list[dict[str, Any]] = []
    target = copy.deepcopy(record) if effective_dry_run else record
    at = _iso(now)
    for entry in parsed.entries:
        candidate = next(
            item
            for item in candidates
            if str(item.get("task_id")) == entry.task_id
        )
        ordinal = carry.next_ordinal(target, entry.task_id)
        proposal = carry.make_proposal(
            entry,
            candidate,
            at=at,
            source="developer",
            supplied_by=None,
            ordinal=ordinal,
        )
        try:
            carry.upsert_proposal(target, proposal)
        except ValueError as exc:
            raise TaskError(
                str(exc),
                code=CARRY_CLOSED,
                details={"task_id": entry.task_id, "sprint": sprint_name},
            ) from exc
        target.setdefault("audit", []).append(
            carry.audit_entry(
                target,
                at=at,
                by=writer,
                role="developer",
                action="carry.clarification_received",
                task_id=entry.task_id,
                detail=(
                    f"kind={proposal['kind']}; "
                    f"remaining={carry.hours(proposal.get('proposed_remaining'))}"
                ),
            )
        )
        proposals.append(proposal)

    if not effective_dry_run:
        target["updated_at"] = at
        save_record(vault, sprint_name, target)

    data = {
        "status": "recorded",
        "sprint": sprint_name,
        "developer": writer,
        "proposals": proposals,
        "unclarified": carry.unclarified_task_ids(
            target, now=now, reply_deadline=schedule.reply_deadline
        ),
        "path": str(path),
    }
    if effective_dry_run:
        return envelope.ok(
            "dry run: would record the carry-over reply",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": [{"action": "carry_collect", **data}]},
            data=data,
        )
    return envelope.ok(
        f"recorded {len(proposals)} carry-over proposal(s) for {writer}", data=data
    )


def _confirmation_text(entries: list[carry.ParsedReply]) -> str:
    lines = ["Here is what I understood — confirm before I record it:"]
    for entry in entries:
        lines.append(f"- {entry.task_id}: {entry.kind} → {carry.hours(entry.proposed_remaining)}")
    lines.append("Reply `confirm` to record it, or correct the task's line.")
    return "\n".join(lines)


# ── propose (admin-supplied) ────────────────────────────────────────────────


def propose(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    developer: str,
    task_id: str,
    kind: str,
    hours: float | None = None,
    note: str | None = None,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: Mapping[str, str] | None = None,
) -> envelope.Envelope:
    admin_name = rbac.require_admin(admin, dict(env) if env is not None else None)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = _context(vault, sprint, config_path)
    sprint_name = str(context["name"])
    now = review_commands.parse_now(now_value, context["timezone"])
    writer = rbac.normalize(developer)
    if kind not in carry.KINDS:
        raise UsageError(
            f"--kind must be one of {', '.join(carry.KINDS)}",
            details={"accepted": list(carry.KINDS), "value": kind},
        )

    path = carry_path(vault, sprint_name)
    record = load_record(path)
    if record is None:
        raise TaskError(
            f"no carry-over review exists for {sprint_name} yet",
            code=CARRY_NOT_FOUND,
            details={"sprint": sprint_name, "path": str(path)},
        )
    if record.get("closed_at"):
        raise TaskError(
            f"the carry-over review for {sprint_name} is closed",
            code=CARRY_CLOSED,
            details={"sprint": sprint_name, "closed_at": record.get("closed_at")},
        )
    candidate = _candidate(record, task_id)
    if str(candidate.get("assignee")) != writer:
        raise TaskError(
            f"{task_id} is not assigned to {writer}",
            code=CARRY_REPLY_INVALID,
            details={"task_id": task_id, "assignee": candidate.get("assignee")},
        )

    last_known = candidate.get("last_known_remaining")
    proposed = carry._number(hours) if hours is not None else None
    if kind in ("valid",):
        proposed = last_known
    elif kind in ("reduced", "extend"):
        if proposed is None:
            raise UsageError(
                f"--hours is required for a {kind} proposal",
                details={"kind": kind, "accepted": "a positive multiple of 0.5"},
            )
        if not carry._is_half_step(float(proposed)) or float(proposed) <= 0:
            raise TaskError(
                "--hours must be a positive multiple of 0.5",
                code=CARRY_REPLY_INVALID,
                details={"hours": hours},
            )
        if kind == "reduced" and float(proposed) >= float(last_known):
            raise TaskError(
                f"reduced must be below the last known remaining ({carry.hours(last_known)})",
                code=CARRY_REPLY_INVALID,
                details={"task_id": task_id, "hours": proposed, "last_known": last_known},
            )
        if kind == "extend" and float(proposed) <= float(last_known):
            raise TaskError(
                f"extend must be above the last known remaining ({carry.hours(last_known)})",
                code=CARRY_REPLY_INVALID,
                details={"task_id": task_id, "hours": proposed, "last_known": last_known},
            )
    elif kind == "blocked":
        proposed = last_known
        if not str(note or "").strip():
            raise TaskError(
                "a blocked proposal needs --note with the reason",
                code=CARRY_REPLY_INVALID,
                details={"task_id": task_id},
            )
    elif kind == "scope_changed":
        proposed = last_known
        if not str(note or "").strip():
            raise TaskError(
                "a scope_changed proposal needs --note describing the scope",
                code=CARRY_REPLY_INVALID,
                details={"task_id": task_id},
            )

    at = _iso(now)
    parsed = carry.ParsedReply(
        task_id=str(task_id),
        jira_key=str(candidate.get("jira_key") or "") or None,
        kind=kind,
        proposed_remaining=proposed,
        last_known_remaining=last_known,
        blocked_reason=str(note).strip() if kind == "blocked" else None,
        scope_note=str(note).strip() if kind == "scope_changed" else None,
        verbatim_reply=(
            f"admin supplied: {kind}"
            + (f" {carry.hours(proposed)}" if proposed is not None else "")
            + (f"; {str(note).strip()}" if note else "")
        ),
    )
    target = copy.deepcopy(record) if effective_dry_run else record
    ordinal = carry.next_ordinal(target, task_id)
    proposal = carry.make_proposal(
        parsed,
        candidate,
        at=at,
        source="admin",
        supplied_by=admin_name,
        ordinal=ordinal,
    )
    try:
        carry.upsert_proposal(target, proposal)
    except ValueError as exc:
        raise TaskError(
            str(exc),
            code=CARRY_CLOSED,
            details={"task_id": task_id, "sprint": sprint_name},
        ) from exc
    target.setdefault("audit", []).append(
        carry.audit_entry(
            target,
            at=at,
            by=admin_name,
            role="manager",
            action="carry.proposal_supplied",
            task_id=task_id,
            detail=f"kind={kind}; source=admin; supplied_by={admin_name}",
        )
    )
    if not effective_dry_run:
        target["updated_at"] = at
        save_record(vault, sprint_name, target)

    data = {
        "status": "recorded",
        "sprint": sprint_name,
        "developer": writer,
        "task_id": task_id,
        "proposal": proposal,
        "path": str(path),
    }
    if effective_dry_run:
        return envelope.ok(
            "dry run: would record the admin-supplied carry-over proposal",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": [{"action": "carry_propose", **data}]},
            data=data,
        )
    return envelope.ok(
        f"recorded the admin-supplied {kind} proposal for {task_id}", data=data
    )


# ── status ──────────────────────────────────────────────────────────────────


def status(
    vault: Path,
    *,
    sprint: str,
    now_value: str | None = None,
    actor: str | None = None,
    config_path: str | None = None,
    env: Mapping[str, str] | None = None,
) -> envelope.Envelope:
    from zoneinfo import ZoneInfo

    path = carry_path(vault, sprint)
    record = load_record(path)
    if record is None:
        raise TaskError(
            f"no carry-over review exists for {sprint!r} yet",
            code=CARRY_NOT_FOUND,
            details={"sprint": sprint, "path": str(path)},
        )

    context: dict[str, Any] | None
    try:
        context = _context(vault, sprint, config_path)
    except TaskError:
        context = None
    if context is not None:
        now = review_commands.parse_now(now_value, context["timezone"])
        schedule = carry.schedule_from_context(context)
        reply_deadline = schedule.reply_deadline
        open_at = schedule.open_at
        decision_open_at = schedule.decision_open_at
        status_value = schedule.status
    else:
        timezone = ZoneInfo(str(record.get("timezone") or "UTC"))
        now = review_commands.parse_now(now_value, timezone)
        reply_deadline = None
        open_at = None
        decision_open_at = None
        status_value = "ok"

    summary = _summary_data(record, now=now, reply_deadline=reply_deadline)
    status_name = "closed" if record.get("closed_at") else status_value
    if record.get("closed_at"):
        status_name = "closed"
    elif status_value == "zero_workdays":
        status_name = "zero_workdays"
    elif open_at is not None and now < open_at:
        status_name = "scheduled"
    else:
        status_name = "open"

    return envelope.ok(
        f"carry-over review for {record.get('sprint')}: "
        f"{summary['candidate_count']} candidate(s), "
        f"{summary['proposal_count']} proposal(s), "
        f"{summary['unclarified_count']} unclarified",
        data={
            "sprint": record.get("sprint"),
            "sprint_number": record.get("sprint_number"),
            "status": status_name,
            "opened_at": record.get("opened_at"),
            "closed_at": record.get("closed_at"),
            "open_at": carry.isoformat(open_at),
            "reply_deadline": carry.isoformat(reply_deadline),
            "decision_open_at": carry.isoformat(decision_open_at),
            "close_tick": record.get("close_tick"),
            "candidates": record.get("candidates") or [],
            "unmatched": record.get("unmatched") or [],
            "report": record.get("report"),
            "path": str(path),
            **summary,
        },
    )
