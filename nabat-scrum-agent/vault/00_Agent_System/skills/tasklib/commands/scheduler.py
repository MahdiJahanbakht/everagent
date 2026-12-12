"""``scheduler sweep`` and ``scheduler status`` for the global reminder sweep.

The sweep reads vault state, computes each reminder's logical due moment, and
sends the due ones through the private Mattermost transport. It never decides:
it cannot approve, send back, cancel, override, or record consent. It only
reminds and retries, and it is idempotent through the per-sprint notification
ledger.

The command runs under one global lock; a second sweep exits without sending and
waits for the next cron run. A dry run and the ``dry_run`` feature mode send
nothing and write nothing (not even a ledger or lock file).
"""

from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

from .. import capacity as capacity_engine
from .. import carry as carry_engine
from .. import configfile
from .. import envelope, feature, language, locking, model, notify, peer as peer_engine, rbac
from .. import review as review_engine
from .. import scheduler as calendar
from .. import tick as tick_engine
from ..errors import LockTimeout, TaskError
from ..model import iso_moment as _iso
from ..transports import mattermost
from . import capacity as capacity_commands
from . import capture as capture_commands
from . import carry as carry_commands
from . import draft as draft_commands
from . import review as review_commands

SKILL = "task-scheduler"
SPRINT_ROOT = "01_Sprints"
SWEEP_LOCK_RELATIVE = tick_engine.GLOBAL_LOCK_RELATIVE
PROVISIONAL_MAX_AGE = timedelta(days=7)


# ── Sprint context ──────────────────────────────────────────────────────────


CLOSED_FLUSH_DAYS = 7


def _load_contexts(
    vault: Path,
    *,
    now: datetime,
    config_path: str | None,
    include_recent_closed: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Sprint contexts the sweep works on.

    A sprint whose last day has passed is normally done; it is kept for a few
    days only so a close-time notice queued for the next working-day slot can
    still be delivered (the flush pass), never to build new reminders.
    """
    contexts: list[dict[str, Any]] = []
    warnings: list[str] = []
    for raw in draft_commands._registry_sprints(vault) or []:
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        method = str(raw.get("method") or "scrum").strip().lower()
        if method != "scrum":
            continue
        status = str(raw.get("status") or "planned").strip().lower()
        if status == "completed":
            continue
        try:
            context = review_commands.sprint_context(vault, name, config_path=config_path)
        except TaskError as exc:
            warnings.append(f"{name}: در پویش بررسی نشد ({exc.message})")
            continue
        local_today = now.astimezone(context["timezone"]).date()
        closed = context["end_date"] < local_today
        if closed and not (
            include_recent_closed
            and (local_today - context["end_date"]).days <= CLOSED_FLUSH_DAYS
        ):
            continue
        context["closed"] = closed
        contexts.append(context)
    contexts.sort(key=lambda item: str(item["name"]))
    return contexts, warnings


def _default_timezone(vault: Path, config_path: str | None) -> Any:
    from zoneinfo import ZoneInfo

    config_file = capacity_engine.resolve_config_path(vault, config_path)
    name = configfile.sprint_timezone_name(vault, None, config_file)
    return ZoneInfo(name)


def _non_cancelled(metadata: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [
        task
        for task in metadata.get("tasks") or []
        if isinstance(task, Mapping) and task.get("state") != "cancelled"
    ]


INTAKE_TASK_STATES = ("drafting", "needs_refinement", "ready")


def _intake_tasks(metadata: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Only tasks still owned by intake; a written or approved task is done."""
    return [
        task
        for task in _non_cancelled(metadata)
        if task.get("state") in INTAKE_TASK_STATES
    ]


# ── Reminder catalogue ──────────────────────────────────────────────────────


def _intake_reminders(
    context: Mapping[str, Any],
    drafts: Mapping[str, Mapping[str, Any]],
    readiness: Mapping[str, review_engine.Readiness],
    mapping: Mapping[str, Mapping[str, Any]],
) -> list[notify.Reminder]:
    reminders: list[notify.Reminder] = []
    start = context["start_date"]
    for label, day in calendar.intake_due_dates(
        start, workdays=context["workdays"], holidays=context["holidays"]
    ):
        due_at = calendar.due_moment(day, calendar.INTAKE_TIME, context["timezone"])
        deadline = calendar.deadline_end(day, context["timezone"])
        for developer in sorted(drafts):
            tasks = _intake_tasks(drafts[developer])
            if not tasks:
                continue
            reminders.append(
                notify.Reminder(
                    sprint=str(context["name"]),
                    flow="intake",
                    kind="intake_reminder",
                    recipient=developer,
                    due_at=due_at,
                    deadline=deadline,
                    window=calendar.preferred_window_for(mapping, developer),
                    sequence="1",
                    payload={
                        "action": "intake_reminder",
                        "label": label,
                        "readiness": readiness[developer].status,
                        "task_count": len(tasks),
                        "sprint_start": start.isoformat(),
                    },
                )
            )
    return reminders


def _pending_reminders(
    context: Mapping[str, Any],
    drafts: Mapping[str, Mapping[str, Any]],
    mapping: Mapping[str, Mapping[str, Any]],
) -> list[notify.Reminder]:
    reminders: list[notify.Reminder] = []
    for developer in sorted(drafts):
        pending = drafts[developer].get("pending")
        if not isinstance(pending, Mapping) or not pending.get("action"):
            continue
        expires = _parse_moment(pending.get("expires_at"), context["timezone"])
        if expires is None:
            continue
        local = expires.astimezone(context["timezone"])
        day = calendar.delivery_day(
            local.date(),
            workdays=context["workdays"],
            holidays=context["holidays"],
        )
        at = local.time() if day == local.date() else calendar.NEXT_DAY_TIME
        due_at = calendar.due_moment(day, at, context["timezone"])
        reminders.append(
            notify.Reminder(
                sprint=str(context["name"]),
                flow="intake",
                kind="pending_expiry",
                recipient=developer,
                due_at=due_at,
                deadline=calendar.deadline_end(day, context["timezone"]),
                window=calendar.preferred_window_for(mapping, developer),
                sequence="1",
                payload={
                    "action": "pending_expiry",
                    "question_action": str(pending.get("action")),
                    "field": pending.get("field"),
                    "task_id": pending.get("task_id"),
                },
            )
        )
    return reminders


def _open_batches(record: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    if not record:
        return []
    return [
        batch
        for batch in record.get("batches") or []
        if isinstance(batch, Mapping) and batch.get("decision") is None
    ]


def _awaiting_consent_reminders(
    context: Mapping[str, Any],
    record: Mapping[str, Any] | None,
    admins: Sequence[str],
    mapping: Mapping[str, Mapping[str, Any]],
    *,
    now: datetime,
) -> list[notify.Reminder]:
    """Admin nudges while a *decidable* batch waits.

    A sprint-start (primary) batch keeps the 00:05 slot that may fall outside a
    window. A mid-sprint proposal is a 09:00 and 17:00 private DM on working
    days only; the 00:05 slot never carries an ad-hoc ping. A batch paused on
    the developer's overload consent is not decidable yet, so no nudge pressures
    an admin about a decision they cannot make.
    """
    batches = [
        batch
        for batch in _open_batches(record)
        if not _paused(batch)
    ]
    if not batches or not admins:
        return []
    primary = [batch for batch in batches if str(batch.get("kind")) != "adhoc"]
    adhoc = [batch for batch in batches if str(batch.get("kind")) == "adhoc"]
    local = now.astimezone(context["timezone"])
    slots: list[tuple[str, time, bool, Sequence[Mapping[str, Any]]]] = []
    if primary:
        if calendar.MIDNIGHT_SLOT <= local.time() < calendar.MORNING_SLOT:
            slots.append(("0005", calendar.MIDNIGHT_SLOT, True, primary))
        if local.time() >= calendar.MORNING_SLOT:
            slots.append(("0900", calendar.MORNING_SLOT, False, primary))
    if adhoc:
        if local.time() >= calendar.MORNING_SLOT:
            slots.append(("0900", calendar.MORNING_SLOT, False, adhoc))
        if local.time() >= calendar.EVENING_SLOT:
            slots.append(("1700", calendar.EVENING_SLOT, False, adhoc))
    escalations = {
        str(batch.get("review_id")): _batch_escalated(batch, context, now=local)
        for batch in batches
    }
    payload_for = {
        id(group): {
            "action": "awaiting_consent",
            "batches": [
                {
                    "developer": str(batch.get("developer")),
                    "review_id": str(batch.get("review_id")),
                    "round": batch.get("round"),
                    "state": batch.get("state"),
                    "kind": str(batch.get("kind")),
                    "task_ids": [
                        str(item.get("id"))
                        for item in batch.get("tasks") or []
                        if isinstance(item, Mapping)
                    ],
                    "hours": [
                        item.get("hours")
                        for item in batch.get("tasks") or []
                        if isinstance(item, Mapping)
                    ],
                    "escalated": escalations.get(str(batch.get("review_id")), False),
                }
                for batch in group
            ],
        }
        for _sequence, _slot, _outside, group in slots
    }
    reminders: list[notify.Reminder] = []
    for sequence, slot, outside, group in slots:
        due_at = calendar.due_moment(local.date(), slot, context["timezone"])
        for admin in admins:
            reminders.append(
                notify.Reminder(
                    sprint=str(context["name"]),
                    flow="review",
                    kind="awaiting_consent",
                    recipient=admin,
                    due_at=due_at,
                    deadline=calendar.deadline_end(local.date(), context["timezone"]),
                    window="outside" if outside else calendar.preferred_window_for(mapping, admin),
                    sequence=sequence,
                    allowed_outside_window=outside,
                    payload=payload_for[id(group)],
                )
            )
    return reminders


def _paused(batch: Mapping[str, Any]) -> bool:
    """A proposal waiting on the developer's overload consent is not decidable."""
    return bool(batch.get("paused")) or str(batch.get("state") or "") == "awaiting_consent"


def _batch_escalated(
    batch: Mapping[str, Any], context: Mapping[str, Any], *, now: datetime
) -> bool:
    """One full working day undecided makes the proposal an escalated exception."""
    opened = _parse_moment(batch.get("opened_at") or batch.get("sent_at"), context["timezone"])
    if opened is None:
        report = batch.get("report") if isinstance(batch.get("report"), Mapping) else {}
        opened = _parse_moment(report.get("posted_at") or report.get("sent_at"), context["timezone"])
    if opened is None:
        return False
    elapsed = calendar.working_days_elapsed(
        opened.astimezone(context["timezone"]),
        now,
        workdays=context["workdays"],
        holidays=context["holidays"],
    )
    return elapsed >= 1 and now.time() >= calendar.MORNING_SLOT


def _escalation_reminders(
    context: Mapping[str, Any],
    readiness: Mapping[str, review_engine.Readiness],
    record: Mapping[str, Any] | None,
    admins: Sequence[str],
    mapping: Mapping[str, Mapping[str, Any]],
) -> list[notify.Reminder]:
    batches = [
        batch
        for batch in (record or {}).get("batches") or []
        if isinstance(batch, Mapping)
    ]
    open_batches = [batch for batch in batches if batch.get("decision") is None]
    in_any_batch = {str(batch.get("developer")) for batch in batches}
    awaiting: list[dict[str, Any]] = [
        {
            "developer": str(batch.get("developer")),
            "review_id": str(batch.get("review_id")),
            "round": batch.get("round"),
        }
        for batch in sorted(open_batches, key=lambda item: str(item.get("developer")))
    ]
    open_developers = {entry["developer"] for entry in awaiting}
    no_submission: list[dict[str, Any]] = []
    for developer in sorted(readiness):
        if developer in in_any_batch:
            # They submitted; the review record owns the next step.
            continue
        item = readiness[developer]
        if developer in open_developers:
            continue
        if item.status == "ready":
            awaiting.append(
                {"developer": developer, "review_id": "دسته باز نشده", "round": None}
            )
        elif item.status == "exception":
            no_submission.append({"developer": developer, "detail": item.detail})
    if not awaiting and not no_submission:
        return []
    day = calendar.next_calendar_working_date(
        context["start_date"] + timedelta(days=1),
        workdays=context["workdays"],
        holidays=context["holidays"],
    )
    due_at = calendar.due_moment(day, calendar.INTAKE_TIME, context["timezone"])
    payload = {
        "action": "day2_escalation",
        "no_submission": no_submission,
        "awaiting_consent": awaiting,
    }
    return [
        notify.Reminder(
            sprint=str(context["name"]),
            flow="escalation",
            kind="escalation",
            recipient=admin,
            due_at=due_at,
            deadline=calendar.deadline_end(day, context["timezone"]),
            window=calendar.preferred_window_for(mapping, admin),
            sequence="1",
            payload=payload,
        )
        for admin in admins
    ]


def _expiry_warning_reminders(
    context: Mapping[str, Any],
    record: Mapping[str, Any] | None,
    mapping: Mapping[str, Mapping[str, Any]],
    *,
    now: datetime,
) -> list[notify.Reminder]:
    """One DM per developer on the last working day, before the sprint closes.

    It lists every undecided proposal and the close date, and says
    ``consent overload`` when a proposal is still waiting on the developer's
    overload consent. It never names a reason or a fault.
    """
    batches = _open_batches(record)
    if not batches:
        return []
    last_day = calendar.previous_working_date(
        context["end_date"],
        workdays=context["workdays"],
        holidays=context["holidays"],
    )
    local = now.astimezone(context["timezone"])
    if local.date() != last_day:
        return []
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for batch in batches:
        developer = str(batch.get("developer") or "")
        if developer:
            grouped.setdefault(developer, []).append(batch)
    reminders: list[notify.Reminder] = []
    for developer in sorted(grouped):
        items = []
        for batch in grouped[developer]:
            items.append(
                {
                    "review_id": str(batch.get("review_id")),
                    "kind": str(batch.get("kind")),
                    "state": str(batch.get("state") or ""),
                    "task_ids": [
                        str(item.get("id"))
                        for item in batch.get("tasks") or []
                        if isinstance(item, Mapping)
                    ],
                    "hours": [
                        item.get("hours")
                        for item in batch.get("tasks") or []
                        if isinstance(item, Mapping)
                    ],
                }
            )
        reminders.append(
            notify.Reminder(
                sprint=str(context["name"]),
                flow="review",
                kind="review_expiry_warning",
                recipient=developer,
                due_at=calendar.due_moment(
                    last_day, calendar.MORNING_SLOT, context["timezone"]
                ),
                deadline=calendar.deadline_end(last_day, context["timezone"]),
                window=calendar.preferred_window_for(mapping, developer),
                sequence="1",
                payload={
                    "action": "review_expiry_warning",
                    "developer": developer,
                    "close_date": context["end_date"].isoformat(),
                    "overload": any(_paused(batch) for batch in grouped[developer]),
                    "items": items,
                },
            )
        )
    return reminders


def _provisional_reminders(
    vault: Path,
    *,
    registry_names: set[str],
    admins: Sequence[str],
    mapping: Mapping[str, Mapping[str, Any]],
    workdays: Sequence[str],
    timezone: Any,
    now: datetime,
) -> list[notify.Reminder]:
    if not admins:
        return []
    grouped: dict[str, list[str]] = {}
    for path in sorted((Path(vault) / SPRINT_ROOT).glob("*/drafts/*.md")):
        sprint_name = path.parents[1].name
        if sprint_name in registry_names:
            continue
        try:
            metadata, _body = draft_commands.load_draft(path)
        except TaskError:
            continue
        if metadata.get("sprint_registered") is True:
            continue
        created = _parse_moment(metadata.get("created_at"), timezone)
        if created is not None and now - created.astimezone(timezone) > PROVISIONAL_MAX_AGE:
            continue
        developer = rbac.normalize(metadata.get("developer")) or path.stem
        grouped.setdefault(sprint_name, []).append(developer)
    if not grouped:
        return []
    local_today = now.astimezone(timezone)
    day = calendar.delivery_day(local_today.date(), workdays=workdays, holidays=())
    due_at = calendar.due_moment(day, calendar.INTAKE_TIME, timezone)
    reminders: list[notify.Reminder] = []
    for sprint_name in sorted(grouped):
        payload = {
            "action": "provisional_sprint",
            "provisional_sprint": sprint_name,
            "developers": sorted(grouped[sprint_name]),
        }
        for admin in admins:
            reminders.append(
                notify.Reminder(
                    sprint=sprint_name,
                    flow="provisional",
                    kind="provisional_sprint",
                    recipient=admin,
                    due_at=due_at,
                    deadline=calendar.deadline_end(day, timezone),
                    window=calendar.preferred_window_for(mapping, admin),
                    sequence="1",
                    payload=payload,
                )
            )
    return reminders


def _carry_open_if_due(
    vault: Path,
    context: Mapping[str, Any],
    *,
    now: datetime,
    dry_run: bool,
    config_path: str | None,
    env: Mapping[str, str] | None,
    warnings: list[str],
) -> dict[str, Any] | None:
    """Open the carry review at its 09:00 moment; idempotent on every sweep.

    The sweep is offline sometimes, so a missed sweep may open the review later
    the same day. Nothing opens after the reply deadline or the close tick, and
    an already-open review is resumed (which retries an unsent DM through the
    ledger) rather than reopened.
    """
    sprint = str(context["name"])
    schedule = carry_engine.schedule_from_context(context)
    if schedule.status != "ok" or schedule.open_at is None:
        return None
    if now < schedule.open_at:
        return None
    if schedule.reply_deadline is not None and now > schedule.reply_deadline:
        return None
    if now >= schedule.close_tick:
        return None
    path = carry_commands.carry_path(vault, sprint)
    existing = carry_commands.load_record(path)
    if existing is not None and existing.get("closed_at"):
        return None
    try:
        result = carry_commands.open_review(
            vault,
            sprint=sprint,
            now_value=_iso(now),
            actor="scheduler",
            send=not dry_run,
            dry_run=dry_run,
            config_path=config_path,
            env=env,
            defer_outside_window=True,
        )
    except TaskError as exc:
        warnings.append(f"{sprint}: باز کردن بازبینی انتقال ناموفق بود ({exc.message})")
        return {"sprint": sprint, "status": "error", "error": exc.message}
    data = result.data or {}
    return {
        "sprint": sprint,
        "status": data.get("status"),
        "open_at": data.get("open_at"),
        "reply_deadline": data.get("reply_deadline"),
        "candidates": len(data.get("candidates") or []),
        "developers": data.get("developers") or [],
    }


def _carry_reminders(
    context: Mapping[str, Any],
    record: Mapping[str, Any] | None,
    mapping: Mapping[str, Mapping[str, Any]],
    admins: Sequence[str],
    *,
    now: datetime,
) -> list[notify.Reminder]:
    """The last-working-day reply and decision-open reminders."""
    if not record or record.get("closed_at"):
        return []
    schedule = carry_engine.schedule_from_context(context)
    if schedule.status != "ok" or schedule.decision_open_at is None:
        return []
    if now < schedule.decision_open_at or now >= schedule.close_tick:
        return []
    sprint = str(context["name"])
    due_at = schedule.decision_open_at
    reminders: list[notify.Reminder] = []
    proposed = carry_engine.proposed_task_ids(record)
    unanswered: dict[str, list[Mapping[str, Any]]] = {}
    for candidate in record.get("candidates") or []:
        if not isinstance(candidate, Mapping):
            continue
        if str(candidate.get("task_id")) in proposed:
            continue
        unanswered.setdefault(str(candidate.get("assignee")), []).append(candidate)
    reply_deadline = schedule.reply_deadline or schedule.close_tick
    if now <= reply_deadline:
        for developer in sorted(unanswered):
            reminders.append(
                notify.Reminder(
                    sprint=sprint,
                    flow="carry",
                    kind="carry_reply",
                    recipient=developer,
                    due_at=due_at,
                    deadline=reply_deadline,
                    window=calendar.preferred_window_for(mapping, developer),
                    sequence="1",
                    payload={
                        "action": "carry_reply",
                        "deadline": carry_engine.isoformat(reply_deadline),
                        "tasks": [
                            {
                                "task_id": item.get("task_id"),
                                "jira_key": item.get("jira_key"),
                                "title": item.get("title"),
                            }
                            for item in sorted(
                                unanswered[developer],
                                key=lambda item: str(item.get("task_id")),
                            )
                        ],
                    },
                )
            )
    undecided = [
        proposal
        for proposal in record.get("proposals") or []
        if isinstance(proposal, Mapping)
        and str(proposal.get("decision") or "none") == "none"
        and str(proposal.get("kind")) in carry_engine.DECIDABLE_KINDS
    ]
    if undecided and admins:
        payload = {
            "action": "carry_decision_open",
            "close_tick": carry_engine.isoformat(schedule.close_tick),
            "proposals": [
                {
                    "task_id": item.get("task_id"),
                    "kind": item.get("kind"),
                    "proposed_remaining": item.get("proposed_remaining"),
                }
                for item in sorted(
                    undecided, key=lambda item: str(item.get("task_id"))
                )
            ],
        }
        for admin in admins:
            reminders.append(
                notify.Reminder(
                    sprint=sprint,
                    flow="carry",
                    kind="carry_decision_open",
                    recipient=admin,
                    due_at=due_at,
                    deadline=schedule.close_tick,
                    window=calendar.preferred_window_for(mapping, admin),
                    sequence="1",
                    payload=payload,
                )
            )
    return reminders


def _escalate_overdue(
    vault: Path,
    context: Mapping[str, Any],
    drafts: dict[str, dict[str, Any]],
    *,
    now: datetime,
    dry_run: bool,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """Mark every missed target deadline escalated; return what changed.

    The state change is the sweep's one write outside the ledger: a request
    that nobody answered must stop looking like it is still waiting. A closed
    sprint is handled by ``request status`` (sprint_closed), so it is skipped.
    """
    if now.date() >= context["end_date"]:
        return []
    escalated: list[dict[str, Any]] = []
    for creator in sorted(drafts):
        metadata = drafts[creator]
        for request in peer_engine.ordered_requests(metadata):
            if not peer_engine.is_target_overdue(request, now):
                continue
            record = {
                "action": "escalate_request",
                "request_id": request.get("id"),
                "creator": creator,
                "target": request.get("target"),
                "deadline_at": request.get("deadline_at"),
                "already_escalated": False,
            }
            if dry_run:
                escalated.append(record)
                continue
            path = draft_commands.draft_path(vault, str(context["name"]), creator)
            try:
                with locking.lock_for(path):
                    stored_metadata, _body = draft_commands.load_draft(path)
                    stored = peer_engine.find_request(stored_metadata, str(request.get("id")))
                    if stored is None or not peer_engine.is_target_overdue(stored, now):
                        continue
                    at = model.now_iso()
                    peer_engine.mark_escalated(stored, at=at)
                    capture_commands.audit(
                        stored_metadata,
                        actor="scheduler",
                        role="scheduler",
                        action="request.escalated",
                        task_id=str(stored.get("id")),
                        detail=f"no target response by {stored.get('deadline_at')}",
                    )
                    capture_commands.finish(
                        stored_metadata, actor="scheduler", material_change=False
                    )
                    capture_commands.validate_and_save(path, stored_metadata)
                    drafts[creator] = stored_metadata
                    record["escalated_at"] = at
                    record["revision"] = stored_metadata.get("revision")
            except TaskError as exc:
                warnings.append(
                    f"{request.get('id')}: ثبت ارجاع ممکن نشد ({exc.message})"
                )
                continue
            escalated.append(record)
    return escalated


def _peer_reminders(
    context: Mapping[str, Any],
    drafts: Mapping[str, Mapping[str, Any]],
    mapping: Mapping[str, Mapping[str, Any]],
    admins: Sequence[str],
    *,
    now: datetime,
) -> list[notify.Reminder]:
    """Target deadline, creator counter deadline, and admin escalation DMs."""
    reminders: list[notify.Reminder] = []
    sprint = str(context["name"])
    escalation_deadline = calendar.deadline_end(context["end_date"], context["timezone"])
    for creator in sorted(drafts):
        metadata = drafts[creator]
        for request in peer_engine.ordered_requests(metadata):
            request_id = str(request.get("id"))
            state = request.get("state")
            target = rbac.normalize(request.get("target"))
            target_metadata = drafts.get(target)
            capacity = peer_engine.capacity_snapshot(target_metadata)

            if state == "pending_target":
                deadline = peer_engine.target_deadline(request, now)
                due_at = peer_engine.target_reminder_moment(request, now)
                if deadline is not None and due_at is not None and now < deadline:
                    reminders.append(
                        notify.Reminder(
                            sprint=sprint,
                            flow="peer",
                            kind="peer_deadline",
                            recipient=target,
                            due_at=due_at,
                            deadline=deadline,
                            window=calendar.preferred_window_for(mapping, target),
                            sequence=request_id,
                            payload={
                                "action": "peer_deadline",
                                "request_id": request_id,
                                "creator": creator,
                                "target": target,
                                "title": request.get("title"),
                                "hours_needed": request.get("hours_needed"),
                                "deadline_at": request.get("deadline_at"),
                            },
                        )
                    )
            elif state == "target_countered":
                deadline = peer_engine.creator_deadline(request, now)
                due_at = peer_engine.creator_reminder_moment(request, now)
                if deadline is not None and due_at is not None and now < deadline:
                    counter = request.get("counter")
                    reminders.append(
                        notify.Reminder(
                            sprint=sprint,
                            flow="peer",
                            kind="peer_counter_deadline",
                            recipient=creator,
                            due_at=due_at,
                            deadline=deadline,
                            window=calendar.preferred_window_for(mapping, creator),
                            sequence=request_id,
                            payload={
                                "action": "peer_counter_deadline",
                                "request_id": request_id,
                                "creator": creator,
                                "target": target,
                                "title": request.get("title"),
                                "counter_hours": counter.get("hours_needed")
                                if isinstance(counter, Mapping)
                                else None,
                                "deadline_at": deadline.isoformat(),
                            },
                        )
                    )

            overdue = state == "escalated" or (
                state == "pending_target" and peer_engine.is_target_overdue(request, now)
            )
            if not overdue:
                continue
            deadline = peer_engine.target_deadline(request, now)
            if deadline is None:
                continue
            payload = {
                "action": "peer_escalation",
                "request_id": request_id,
                "creator": creator,
                "target": target,
                "title": request.get("title"),
                "hours_needed": request.get("hours_needed"),
                "deadline_at": request.get("deadline_at"),
                "escalated_at": request.get("escalated_at"),
                "escalation_source": request.get("escalation_source"),
                "capacity": capacity,
            }
            if request.get("escalation_source") == "declined":
                declined = peer_engine.declined_entry(target_metadata, request_id) or {}
                contest = request.get("contest")
                payload.update(
                    {
                        "decline_code": declined.get("reason_code"),
                        "decline_note": declined.get("note"),
                        "reason_band": peer_engine.reason_band_of(request),
                        "contest_deadline": (peer_engine.decline_view(request) or {}).get(
                            "contest_deadline"
                        ),
                        "contest_by": (
                            contest.get("by") if isinstance(contest, Mapping) else None
                        ),
                        "contest_reason": (
                            contest.get("reason") if isinstance(contest, Mapping) else None
                        ),
                    }
                )
            for admin in admins:
                if request.get("escalation_source") == "declined":
                    stamp = _parse_moment(request.get("escalated_at"), now.tzinfo) or now
                    due_at = min(stamp, now)
                else:
                    due_at = deadline
                reminders.append(
                    notify.Reminder(
                        sprint=sprint,
                        flow="peer",
                        kind="peer_escalation",
                        recipient=admin,
                        due_at=due_at,
                        deadline=escalation_deadline,
                        window=calendar.preferred_window_for(mapping, admin),
                        sequence=request_id,
                        payload=payload,
                    )
                )
    return reminders


def _parse_moment(value: Any, timezone: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone)
    return moment


# ── Message copy (fixed skeletons, never posted to the team channel) ────────


def _hours_text(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "—"
    number = float(value)
    return f"{int(number)}h" if number.is_integer() else f"{number}h"


def _persian_hours(value: Any) -> str:
    """Team copy spells hours in Persian: «8 ساعت» with Latin digits (D7)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "—"
    number = float(value)
    label = f"{int(number)}" if number.is_integer() else f"{number:g}"
    return f"{label} ساعت"


def _capacity_line(capacity: Any) -> str:
    if not isinstance(capacity, Mapping) or capacity.get("capacity_hours") is None:
        return "ظرفیت مسئول: هنوز محاسبه نشده"
    utilization = capacity.get("utilization_pct")
    utilization_text = "—" if utilization is None else f"{utilization}%"
    line = (
        f"ظرفیت مسئول: برنامه‌ریزی‌شده {_hours_text(capacity.get('planned_hours'))} / "
        f"{_hours_text(capacity.get('capacity_hours'))} · استفاده {utilization_text} "
        f"· فاصله {_hours_text(capacity.get('gap_hours'))}"
    )
    if capacity.get("overload"):
        line += " (بیش از ظرفیت؛ تأیید اضافه‌بار هنوز لازم است)"
    return line


def render_message(items: Sequence[notify.Reminder], context: Mapping[str, Any]) -> str:
    first = items[0]
    sprint = str(context.get("name") or first.sprint)
    actions: list[str] = []
    grouped: dict[str, list[notify.Reminder]] = {}
    for item in items:
        action = str(item.payload.get("action") or item.kind)
        if action not in grouped:
            actions.append(action)
            grouped[action] = []
        grouped[action].append(item)

    lines: list[str] = []
    if any(action in ("intake_reminder", "pending_expiry") for action in actions):
        lines.append(f"Nabat · برنامه‌ریزی {sprint}")
    elif "awaiting_consent" in actions:
        lines.append(f"Nabat · {sprint} در انتظار بازبینی")
    elif "day2_escalation" in actions:
        lines.append(f"Nabat · {sprint} ارجاع روز دوم")
    elif "peer_deadline" in actions:
        lines.append(f"Nabat · {sprint} مهلت درخواست همتا")
    elif "peer_counter_deadline" in actions:
        lines.append(f"Nabat · {sprint} مهلت پیشنهاد متقابل")
    elif "peer_escalation" in actions:
        if any(
            str(item.payload.get("escalation_source")) == "declined"
            for item in grouped["peer_escalation"]
        ):
            lines.append(f"Nabat · {sprint} اعتراض به رد درخواست همتا")
        else:
            lines.append(f"Nabat · {sprint} ارجاع همتا")
    elif "provisional_sprint" in actions:
        lines.append(f"Nabat · اسپرینت ثبت‌نشده {sprint}")
    elif "carry_reply" in actions:
        lines.append(f"Nabat · {sprint} مهلت پاسخ انتقال")
    elif "carry_decision_open" in actions:
        lines.append(f"Nabat · {sprint} انتظار تصمیم انتقال")
    elif "review_expiry_warning" in actions:
        lines.append(f"Nabat · {sprint} · هشدار پایان مهلت")
    else:  # pragma: no cover - catalogue guard
        lines.append(f"Nabat · {sprint} یادآور")

    for index, action in enumerate(actions):
        entries = grouped[action]
        head = entries[0]
        if index:
            lines.append("")
        if action == "intake_reminder":
            start = str(head.payload.get("sprint_start") or "")
            count = int(head.payload.get("task_count") or 0)
            labels = ", ".join(
                dict.fromkeys(str(item.payload.get("label") or "یادآور") for item in entries)
            )
            lines.append(
                f"برنامه شما برای {sprint} (شروع {start}) هنوز {count} تسک دارد "
                f"که به شما نیاز دارد. یادآور: {labels}."
            )
            lines.append("پیش از 23:59:59 روز اول تمامش کنید و ارسال کنید.")
        elif action == "pending_expiry":
            field = head.payload.get("field")
            lines.append(
                "آخرین پرسش برنامه‌ریزی شما منقضی شد"
                + (f" ({field})" if field else "")
                + ". پاسخ دهید تا از همان‌جا ادامه دهید."
            )
        elif action == "awaiting_consent":
            batches = head.payload.get("batches") or []
            adhoc = any(str(batch.get("kind")) == "adhoc" for batch in batches)
            if adhoc:
                lines.append(
                    "یک پیشنهاد میان‌اسپرینت منتظر تصمیم مدیر است. "
                    "این پیام خصوصی ادمین‌هاست؛ چیزی در کانال تیم منتشر نشد."
                )
            else:
                lines.append(
                    "یک دسته بازبینی مدیر باز است و منتظر تأیید است. "
                    "این پیام خصوصی ادمین‌هاست؛ چیزی در کانال تیم منتشر نشد."
                )
            for batch in batches:
                detail = f"- {batch.get('developer')} · {batch.get('review_id')}"
                ids = batch.get("task_ids") or []
                if ids:
                    detail += f" · {', '.join(str(item) for item in ids)}"
                if batch.get("hours"):
                    total = sum(
                        float(item)
                        for item in batch.get("hours") or []
                        if isinstance(item, (int, float)) and not isinstance(item, bool)
                    )
                    if total:
                        detail += f" · {_persian_hours(total)}"
                if batch.get("round"):
                    detail += f" (دور {batch.get('round')})"
                if batch.get("escalated"):
                    detail += " · ارجاع‌شده"
                lines.append(detail)
            if any(batch.get("escalated") for batch in batches):
                lines.append(
                    "این پیشنهادها بیش از یک روز کاری بدون تصمیم مانده‌اند و در گزارش "
                    "روزانه به‌عنوان استثنای ارجاع‌شده ثبت می‌شوند."
                )
        elif action == "review_expiry_warning":
            close_date = language.format_date(
                date.fromisoformat(str(head.payload.get("close_date")))
            )
            lines.append(
                f"آخرین روز کاری اسپرینت است؛ در پایان اسپرینت، {close_date}، "
                "پیشنهادهای تصمیم‌نشده منقضی می‌شوند "
                "و هیچ چیزی در Jira نوشته یا منتقل نمی‌شود:"
            )
            for item in head.payload.get("items") or []:
                ids = ", ".join(str(entry) for entry in item.get("task_ids") or [])
                line = f"- {item.get('review_id')} · {ids}"
                hours = [
                    entry
                    for entry in item.get("hours") or []
                    if isinstance(entry, (int, float)) and not isinstance(entry, bool)
                ]
                if hours:
                    line += f" · {_persian_hours(sum(hours))}"
                lines.append(line)
            if head.payload.get("overload"):
                lines.append(
                    "یکی از این پیشنهادها هنوز منتظر تأیید اضافه‌بار شماست؛ "
                    "با `consent overload` اضافه‌بار را تأیید کنید تا مدیر بتواند تصمیم بگیرد."
                )
        elif action == "day2_escalation":
            lines.append("بدون ارسال:")
            no_submission = head.payload.get("no_submission") or []
            if no_submission:
                for entry in no_submission:
                    lines.append(f"- {entry.get('developer')}: {entry.get('detail')}")
            else:
                lines.append("- —")
            lines.append("")
            lines.append("در انتظار تأیید:")
            awaiting = head.payload.get("awaiting_consent") or []
            if awaiting:
                for entry in awaiting:
                    round_number = entry.get("round")
                    suffix = f" (دور {round_number})" if round_number else ""
                    lines.append(
                        f"- {entry.get('developer')} · {entry.get('review_id')}{suffix}"
                    )
            else:
                lines.append("- —")
            lines.append("")
            lines.append(
                "این ارجاع خصوصی ادمین‌هاست؛ در کانال تیم منتشر نشد."
            )
        elif action == "provisional_sprint":
            developers = ", ".join(head.payload.get("developers") or [])
            lines.append(
                f"اسپرینت {head.payload.get('provisional_sprint')} هنوز ثبت نشده، "
                f"اما این پیش‌نویس‌ها وجود دارند: {developers}. آن را ثبت کنید یا "
                "پیش‌نویس‌ها را جابه‌جا کنید."
            )
        elif action == "carry_reply":
            lines.append(
                f"پاسخ انتقال شما تا {head.payload.get('deadline')} مانده:"
            )
            for item in head.payload.get("tasks") or []:
                lines.append(
                    f"- {item.get('task_id')} · {item.get('jira_key')} · "
                    f"{item.get('title')}"
                )
            lines.append(
                f"با `{carry_engine.REPLY_FORM}` پاسخ دهید. سکوت آخرین مقدار "
                "باقی‌مانده را نگه می‌دارد و چیزی نمی‌نویسد."
            )
        elif action == "carry_decision_open":
            lines.append(
                "پیشنهادهای انتقال تا تیک بستن منتظر تصمیم مدیر هستند "
                f"({head.payload.get('close_tick')}):"
            )
            for item in head.payload.get("proposals") or []:
                lines.append(
                    f"- {item.get('task_id')} · {item.get('kind')} · "
                    f"پیشنهادی {_hours_text(item.get('proposed_remaining'))}"
                )
            lines.append(
                "برای هر تسک با `carry decide --task-id <id> --decision "
                "approve|modify|reject|cancel` تصمیم بگیرید. انتقال Jira خودکار است."
            )
        elif action == "peer_deadline":
            lines.append("درخواست‌های همتا که هنوز منتظر شما هستند:")
            for item in entries:
                payload = item.payload
                lines.append(
                    f"- {payload.get('request_id')} از {payload.get('creator')} · "
                    f"{payload.get('title')} · "
                    f"{_hours_text(payload.get('hours_needed'))} · "
                    f"مهلت {language.format_moment(payload.get('deadline_at'))}"
                )
            lines.append(
                "تا مهلت بپذیرید، یک بار پیشنهاد متقابل بدهید یا رد کنید. پرسش "
                "مهلت را جابه‌جا نمی‌کند: آن را با request question بپرسید."
            )
        elif action == "peer_counter_deadline":
            lines.append("پاسخ‌های پیشنهاد متقابل شما موعدشان رسیده:")
            for item in entries:
                payload = item.payload
                lines.append(
                    f"- {payload.get('request_id')} · {payload.get('title')} · "
                    f"پیشنهاد متقابل {_hours_text(payload.get('counter_hours'))} · "
                    f"مهلت {language.format_moment(payload.get('deadline_at'))}"
                )
            lines.append(
                "پیشنهاد متقابل را با request accept-counter بپذیرید یا درخواست را "
                "پس بگیرید."
            )
        elif action == "peer_escalation":
            lines.append(
                "یک درخواست همتا مهلتش گذشته و به تصمیم مدیر نیاز دارد. "
                "این پیام خصوصی ادمین‌هاست؛ در کانال تیم منتشر نشد."
            )
            for item in entries:
                payload = item.payload
                lines.append("")
                if str(payload.get("escalation_source")) == "declined":
                    lines.append(
                        f"- {payload.get('request_id')} · {payload.get('creator')} → "
                        f"{payload.get('target')} · "
                        f"{_hours_text(payload.get('hours_needed'))}"
                    )
                    lines.append(f"  کار: {payload.get('title')}")
                    lines.append(f"  {_capacity_line(payload.get('capacity'))}")
                    lines.append(
                        f"  کد دلیل رد: {payload.get('decline_code') or '—'} · "
                        f"باند: {payload.get('reason_band')} · "
                        f"مهلت اعتراض: {language.format_moment(payload.get('contest_deadline'))}"
                    )
                    lines.append(
                        f"  یادداشت مسئول: {payload.get('decline_note') or '—'}"
                    )
                    lines.append(
                        f"  اعتراض‌کننده: {payload.get('contest_by')} · "
                        f"دلیل: {payload.get('contest_reason')}"
                    )
                    if str(payload.get("reason_band")) == "wrong_ask":
                        lines.append(
                            f"  تصمیم: request uphold --request-id "
                            f"{payload.get('request_id')} --reason \"<why>\" "
                            "(جایگزینی روی این باند مجاز نیست)"
                        )
                    else:
                        lines.append(
                            f"  تصمیم: request override --request-id "
                            f"{payload.get('request_id')} --reason \"<why>\" "
                            f"یا request uphold --request-id {payload.get('request_id')} "
                            "--reason \"<why>\""
                        )
                    lines.append("  تمدید پس از رد ممکن نیست.")
                    continue
                lines.append(
                    f"- {payload.get('request_id')} · {payload.get('creator')} → "
                    f"{payload.get('target')} · {_hours_text(payload.get('hours_needed'))} "
                    f"· مهلت {language.format_moment(payload.get('deadline_at'))}"
                )
                lines.append(f"  کار: {payload.get('title')}")
                lines.append(f"  {_capacity_line(payload.get('capacity'))}")
                lines.append(
                    f"  تصمیم جایگزین: request override --request-id {payload.get('request_id')} "
                    "--reason \"<why>\""
                )
                lines.append(
                    f"  یک بار تمدید: request extend --request-id {payload.get('request_id')}"
                )
                lines.append(
                    f"  لغو: request cancel --request-id {payload.get('request_id')} "
                    "--reason \"<why>\""
                )

    references = [f"ref: {item.ref}" for item in items]
    return "\n".join(lines + ([""] if references else []) + references)


# ── One sprint ──────────────────────────────────────────────────────────────


def _recover(
    transport: Any, reminder: notify.Reminder
) -> dict[str, Any] | None:
    return transport.find_dm_post(reminder.recipient, reminder.ref)


def _process(
    vault: Path,
    context: Mapping[str, Any],
    reminders: Sequence[notify.Reminder],
    *,
    now: datetime,
    dry_run: bool,
    transport: Any,
) -> tuple[list[dict[str, Any]], list[str]]:
    sprint = str(context["name"])
    ledger = notify.NotificationLedger(vault, sprint)
    results: list[dict[str, Any]] = []
    warnings: list[str] = []

    def record(action: str, item: notify.Reminder, **extra: Any) -> None:
        results.append(
            {
                "action": action,
                "sprint": sprint,
                "recipient": item.recipient,
                "kind": item.kind,
                "key": item.key,
                "due_at": _iso(item.due_at),
                "ref": item.ref,
                **extra,
            }
        )

    groups: dict[tuple[str, str], list[notify.Reminder]] = {}
    for item in sorted(reminders, key=lambda reminder: (reminder.recipient, reminder.flow, reminder.due_at, reminder.key)):
        entry = ledger.find(item.key)
        if entry is not None and entry.get("state") in ("sent", "skipped"):
            continue
        if item.due_at > now:
            continue

        status = str(item.payload.get("readiness") or "")
        if item.kind == "intake_reminder" and status in ("ready", "no_tasks"):
            if dry_run:
                record("skip", item, reason="ready")
            else:
                ledger.ensure(item)
                ledger.mark_skipped(item.key, reason="ready", at=now)
                record("skip", item, reason="ready")
            continue
        if item.kind == "intake_reminder" and status == "exempt":
            if dry_run:
                record("skip", item, reason="exempt")
            else:
                ledger.ensure(item)
                ledger.mark_skipped(item.key, reason="exempt", at=now)
                record("skip", item, reason="exempt")
            continue

        if now > item.deadline:
            if dry_run:
                record("skip", item, reason="deadline_passed")
            else:
                ledger.ensure(item)
                ledger.mark_skipped(item.key, reason="deadline_passed", at=now)
                record("skip", item, reason="deadline_passed")
            continue

        if entry is not None and entry.get("state") == "sending" and not notify.is_stale_sending(
            entry, now
        ):
            # Another sweep is either sending this or just died; it is not ours.
            continue

        if not calendar.is_working_day(
            now.date(), workdays=context["workdays"], holidays=context["holidays"]
        ):
            continue
        if not item.allowed_outside_window and not calendar.window_contains(
            item.window, now
        ):
            continue

        if entry is not None and not dry_run and (
            entry.get("state") == "failed" or notify.is_stale_sending(entry, now)
        ):
            try:
                found = _recover(transport, item)
            except mattermost.MattermostUnavailable as exc:
                warnings.append(f"{item.key}: جست‌وجوی بازیابی ناموفق بود ({exc})")
                found = None
            if found is not None:
                message_id = str(found.get("id") or "")
                channel_id = str(found.get("channel_id") or "")
                if not dry_run:
                    ledger.adopt(item.key, message_id=message_id, channel_id=channel_id, at=now)
                record("recover", item, message_id=message_id, channel_id=channel_id)
                continue

        groups.setdefault((item.flow, item.recipient), []).append(item)

    for (flow, recipient), items in sorted(groups.items(), key=lambda pair: pair[0]):
        if dry_run:
            for item in items:
                record("send_dm", item, flow=flow)
            continue
        message = render_message(items, context)
        try:
            for item in items:
                ledger.begin(item, at=now)
        except notify.NotificationError as exc:
            warnings.append(
                f"{flow} → {recipient}: دفتر اعلان قابل نوشتن نیست ({exc.message})؛ "
                "چیزی ارسال نشد"
            )
            for item in items:
                record("ledger_error", item, flow=flow, error=exc.message)
            continue
        try:
            post = transport.send_dm(recipient, message)
        except mattermost.MattermostUnavailable as exc:
            for item in items:
                ledger.mark_failed(item.key, error=str(exc), at=now)
                record("failed", item, flow=flow, error=str(exc))
            warnings.append(f"{flow} → {recipient}: ارسال ناموفق بود ({exc})")
            continue
        message_id = str(post.get("id") or "")
        channel_id = str(post.get("channel_id") or "")
        for item in items:
            ledger.mark_sent(
                item.key, message_id=message_id, channel_id=channel_id, at=now
            )
            record("sent", item, flow=flow, message_id=message_id, channel_id=channel_id)

    return results, warnings


# ── Commands ────────────────────────────────────────────────────────────────


_NUDGE_SLOTS = {"0900": calendar.MORNING_SLOT, "1700": calendar.EVENING_SLOT}


def _drop_covered_nudges(
    reminders: Sequence[notify.Reminder],
    first_notices: Mapping[str, datetime],
) -> list[notify.Reminder]:
    """One DM per slot: a delivered proposal notice covers the slot it landed in."""
    kept: list[notify.Reminder] = []
    for item in reminders:
        slot = _NUDGE_SLOTS.get(item.sequence)
        is_adhoc = any(
            str(batch.get("kind")) == "adhoc"
            for batch in item.payload.get("batches") or []
            if isinstance(batch, Mapping)
        )
        if is_adhoc and slot is not None:
            sent = first_notices.get(item.recipient)
            if sent is not None and sent.time() >= slot:
                continue
        kept.append(item)
    return kept


def _summarise(results: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {"sent": 0, "recovered": 0, "failed": 0, "skipped": 0, "planned": 0}
    for item in results:
        action = item.get("action")
        if action == "sent":
            counts["sent"] += 1
        elif action == "recover":
            counts["recovered"] += 1
        elif action in ("failed", "ledger_error"):
            counts["failed"] += 1
        elif action == "skip":
            counts["skipped"] += 1
        elif action == "send_dm":
            counts["planned"] += 1
    return counts


def _build_reminders(
    vault: Path,
    context: Mapping[str, Any],
    *,
    now: datetime,
    admins: Sequence[str],
    mapping: Mapping[str, Mapping[str, Any]],
    dry_run: bool,
) -> tuple[list[notify.Reminder], list[dict[str, Any]], list[str]]:
    drafts = review_commands.load_drafts(vault, str(context["name"]))
    warnings: list[str] = []
    escalated = _escalate_overdue(
        vault, context, drafts, now=now, dry_run=dry_run, warnings=warnings
    )
    exemptions = review_commands.load_exemptions(vault, str(context["name"]))
    exempt = review_commands._exempt_developers(exemptions)
    readiness = {
        developer: review_engine.evaluate_readiness(
            metadata, developer=developer, exempt=developer in exempt
        )
        for developer, metadata in drafts.items()
    }
    record = review_commands.load_review(review_commands.review_path(vault, str(context["name"])))
    carry_record = carry_commands.load_record(
        carry_commands.carry_path(vault, str(context["name"]))
    )

    reminders = _intake_reminders(context, drafts, readiness, mapping)
    reminders += _pending_reminders(context, drafts, mapping)
    reminders += _awaiting_consent_reminders(
        context, record, admins, mapping, now=now
    )
    reminders += _escalation_reminders(context, readiness, record, admins, mapping)
    reminders += _peer_reminders(context, drafts, mapping, admins, now=now)
    reminders += _carry_reminders(context, carry_record, mapping, admins, now=now)
    reminders += _expiry_warning_reminders(context, record, mapping, now=now)
    return reminders, escalated, warnings


def deliver_awaiting_consent(
    vault: Path,
    *,
    now: datetime,
    dry_run: bool,
    config_path: str | None,
    env: Mapping[str, str] | None,
    transport: Any = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Send only the 00:05 primary-batch nudge; the tick calls this.

    It is the one reminder allowed outside a preferred window, so the tick does
    not need the whole sweep (and must not run catch-up from inside itself). A
    mid-sprint proposal never gets a 00:05 ping: its slots are 09:00 and 17:00.
    """
    source = dict(env) if env is not None else dict(os.environ)
    admins = rbac.admins(source)
    if not admins:
        return [], []
    bridge = transport
    if bridge is None and not dry_run:
        bridge = mattermost.transport_for(source)
    team = draft_commands.load_team_mapping(vault)
    contexts, warnings = _load_contexts(vault, now=now, config_path=config_path)
    results: list[dict[str, Any]] = []
    for context in contexts:
        local_now = now.astimezone(context["timezone"])
        record = review_commands.load_review(
            review_commands.review_path(vault, str(context["name"]))
        )
        reminders = _awaiting_consent_reminders(
            context, record, admins, team, now=local_now
        )
        if not reminders:
            continue
        processed, process_warnings = _process(
            vault,
            context,
            reminders,
            now=local_now,
            dry_run=dry_run,
            transport=bridge,
        )
        results.extend(processed)
        warnings.extend(process_warnings)
    return results, warnings


def sweep(
    vault: Path,
    *,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: Mapping[str, str] | None = None,
) -> envelope.Envelope:
    source = dict(env) if env is not None else dict(os.environ)
    state, effective_dry_run = feature.gate(vault, dry_run)
    default_timezone = _default_timezone(vault, config_path)
    now = calendar.parse_now(now_value, default_timezone)
    config_file = capacity_engine.resolve_config_path(vault, config_path)
    config = capacity_engine.load_config(config_file)

    contexts, warnings = _load_contexts(
        vault, now=now, config_path=config_path, include_recent_closed=True
    )
    registry_names = {
        str(raw.get("name") or "") for raw in draft_commands._registry_sprints(vault) or []
    }
    team = draft_commands.load_team_mapping(vault)
    admins = rbac.admins(source)
    transport = mattermost.transport_for(source) if not effective_dry_run else None

    lock: locking.FileLock | None = None
    if not effective_dry_run:
        lock_record = Path(vault) / SWEEP_LOCK_RELATIVE
        lock = locking.FileLock(lock_record, timeout=0)
        try:
            lock.acquire()
        except LockTimeout:
            lock = None
            return envelope.ok(
                "پویش یادآورها رد شد: پویش دیگری قفل سراسری را در دست دارد",
                data={
                    "now": _iso(now),
                    "mode": state.mode,
                    "locked": True,
                    "sprints": [],
                    "counts": _summarise([]),
                    "results": [],
                },
                warnings=warnings,
            )

    results: list[dict[str, Any]] = []
    sprint_summaries: list[dict[str, Any]] = []
    catch_up: dict[str, Any] | None = None
    try:
        # The 09:00 slot catches up a missed tick when a due sprint is still
        # planned. It re-enters the same global lock held above, runs once, and
        # the tick's own state write makes a second sweep a no-op.
        registry_file = configfile.sprint_registry_path(Path(vault), config_path)
        due, decision = tick_engine.catch_up_decision(
            vault, now=now, registry=registry_file, from_sweep=True
        )
        if due:
            try:
                catch_up = tick_engine.run(
                    vault,
                    now=now,
                    dry_run=effective_dry_run,
                    config_path=config_path,
                    env=source,
                    registry=str(registry_file),
                    catch_up=True,
                )
                catch_up["ran"] = not catch_up.get("locked")
                catch_up["catch_up_decision"] = dict(decision)
                warnings.extend(catch_up.get("warnings") or [])
                contexts, reload_warnings = _load_contexts(
                    vault, now=now, config_path=config_path
                )
                warnings.extend(reload_warnings)
            except TaskError as exc:
                warnings.append(
                    f"تیک جبرانی ناموفق بود ({exc.message})؛ پویش ادامه یافت"
                )
                catch_up = {
                    "ran": False,
                    "error": exc.message,
                    "catch_up_decision": dict(decision),
                }
        else:
            catch_up = {"ran": False, "catch_up_decision": dict(decision)}

        for context in contexts:
            local_now = now.astimezone(context["timezone"])
            sprint_label = str(context["name"])
            if context.get("closed"):
                flushed: list[dict[str, Any]] = []
                if not effective_dry_run:
                    flushed, flush_warnings = notify.flush_due(
                        vault,
                        sprint=sprint_label,
                        now=local_now,
                        workdays=context["workdays"],
                        holidays=context["holidays"],
                        transport=transport,
                        rebuild=lambda entry, sprint=sprint_label: (
                            review_commands.rebuild_decision_notice(
                                vault, sprint=sprint, entry=entry
                            )
                        ),
                        rebuild_kinds=("review_decision",),
                    )
                    results.extend(flushed)
                    warnings.extend(flush_warnings)
                sprint_summaries.append(
                    {
                        "sprint": sprint_label,
                        "reminders": 0,
                        "closed": True,
                        "counts": _summarise(flushed),
                    }
                )
                continue
            if not effective_dry_run:
                # A first message a command deferred (or failed) carries its own
                # text; deliver it before the sweep builds today's reminders.
                flushed, flush_warnings = notify.flush_due(
                    vault,
                    sprint=sprint_label,
                    now=local_now,
                    workdays=context["workdays"],
                    holidays=context["holidays"],
                    transport=transport,
                    rebuild=lambda entry, sprint=sprint_label: (
                        review_commands.rebuild_decision_notice(
                            vault, sprint=sprint, entry=entry
                        )
                    ),
                    rebuild_kinds=("review_decision",),
                )
                results.extend(flushed)
                warnings.extend(flush_warnings)
                review_record = review_commands.load_review(
                    review_commands.review_path(vault, sprint_label)
                )
                open_ids = [
                    str(batch.get("review_id"))
                    for batch in (review_record or {}).get("batches") or []
                    if isinstance(batch, Mapping) and batch.get("decision") is None
                ]
                notify.skip_decided(
                    vault,
                    sprint=sprint_label,
                    open_review_ids=open_ids,
                    at=local_now,
                )
            first_notices = notify.notice_deliveries(
                vault,
                sprint=sprint_label,
                kind="adhoc_consent",
                sequence=("first", "ready"),
                day=local_now.date(),
            )
            carry_open = _carry_open_if_due(
                vault,
                context,
                now=local_now,
                dry_run=effective_dry_run,
                config_path=config_path,
                env=source,
                warnings=warnings,
            )
            reminders, escalated, build_warnings = _build_reminders(
                vault,
                context,
                now=local_now,
                admins=admins,
                mapping=team,
                dry_run=effective_dry_run,
            )
            reminders = _drop_covered_nudges(reminders, first_notices)
            warnings.extend(build_warnings)
            if carry_open and carry_open.get("status") == "opened":
                opened = {str(name) for name in carry_open.get("developers") or []}
                suppressed = [
                    item
                    for item in reminders
                    if item.flow == "carry" and item.recipient in opened
                ]
                if suppressed:
                    # D12: at most one message per flow per recipient per sweep;
                    # the carry-open DM went first, so the reply nudge waits.
                    reminders = [
                        item
                        for item in reminders
                        if not (item.flow == "carry" and item.recipient in opened)
                    ]
                    warnings.append(
                        f"{context['name']}: در هر پویش یک پیام انتقال برای هر توسعه‌دهنده؛ "
                        f"{len(suppressed)} یادآور پاسخ کنار گذاشته شد"
                    )
            processed, sprint_warnings = _process(
                vault,
                context,
                reminders,
                now=local_now,
                dry_run=effective_dry_run,
                transport=transport,
            )
            warnings.extend(sprint_warnings)
            results.extend(processed)
            sprint_summaries.append(
                {
                    "sprint": str(context["name"]),
                    "reminders": len(reminders),
                    "escalated": escalated,
                    "carry_open": carry_open,
                    "counts": _summarise(processed),
                }
            )

        # Provisional sprints live outside the registry, so they get their own
        # pass with one ledger per provisional sprint folder.
        provisional = _provisional_reminders(
            vault,
            registry_names=registry_names,
            admins=admins,
            mapping=team,
            workdays=config.workdays,
            timezone=default_timezone,
            now=now,
        )
        by_sprint: dict[str, list[notify.Reminder]] = {}
        for item in provisional:
            by_sprint.setdefault(item.sprint, []).append(item)
        for sprint_name in sorted(by_sprint):
            context = {
                "name": sprint_name,
                "timezone": default_timezone,
                "workdays": config.workdays,
                "holidays": [],
            }
            processed, sprint_warnings = _process(
                vault,
                context,
                by_sprint[sprint_name],
                now=now,
                dry_run=effective_dry_run,
                transport=transport,
            )
            warnings.extend(sprint_warnings)
            results.extend(processed)
            sprint_summaries.append(
                {
                    "sprint": sprint_name,
                    "reminders": len(by_sprint[sprint_name]),
                    "counts": _summarise(processed),
                }
            )

        # The writer is idempotent and now part of every sweep, so an accepted
        # mid-sprint task lands minutes later instead of waiting for 00:05.
        writes, write_warnings = tick_engine.retry_writes(
            vault,
            registry=registry_file,
            now=now,
            dry_run=effective_dry_run,
            config_path=config_path,
            env=source,
        )
        warnings.extend(write_warnings)
    finally:
        if lock is not None:
            lock.release()

    counts = _summarise(results)
    if not effective_dry_run:
        try:
            tick_engine.record_sweep(vault, now=now, result="ok")
        except (TaskError, OSError) as exc:
            warnings.append(f"فایل وضعیت زمان‌بند به‌روز نشد ({exc})")
    data = {
        "now": _iso(now),
        "mode": state.mode,
        "locked": False,
        "sprints": sprint_summaries,
        "counts": counts,
        "results": results,
        "writes": writes,
        "catch_up": catch_up,
    }
    if effective_dry_run:
        return envelope.ok(
            "اجرای آزمایشی: پویش یادآورها برنامه‌ریزی شد؛ چیزی ارسال یا نوشته نشد",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": results},
            data=data,
            warnings=warnings,
        )
    return envelope.ok(
        f"پویش یادآورها: {counts['sent']} ارسال‌شده، {counts['recovered']} بازیابی‌شده، "
        f"{counts['failed']} ناموفق، {counts['skipped']} رد‌شده",
        data=data,
        warnings=warnings,
    )


def status(vault: Path) -> envelope.Envelope:
    state = feature.read(vault)
    rows: list[dict[str, Any]] = []
    warnings: list[str] = list(state.warnings)
    root = Path(vault) / SPRINT_ROOT
    for path in sorted(root.glob("*/planning/notifications.yaml")):
        sprint = path.parents[1].name
        try:
            entries = notify.NotificationLedger(vault, sprint).load()
        except TaskError as exc:
            warnings.append(f"{sprint}: {exc.message}")
            continue
        counts = {name: 0 for name in notify.STATES}
        for entry in entries:
            counts[str(entry.get("state"))] = counts.get(str(entry.get("state")), 0) + 1
        sent = [entry for entry in entries if entry.get("state") == "sent"]
        rows.append(
            {
                "sprint": sprint,
                "path": str(path),
                "entries": len(entries),
                "states": counts,
                "last_sent_at": max(
                    (str(entry.get("sent_at")) for entry in sent if entry.get("sent_at")),
                    default=None,
                ),
                "last_attempt_at": max(
                    (
                        str(entry.get("last_attempt_at"))
                        for entry in entries
                        if entry.get("last_attempt_at")
                    ),
                    default=None,
                ),
            }
        )
    return envelope.ok(
        f"دفتر اعلان: {len(rows)} اسپرینت، حالت {state.mode}",
        data={"mode": state.mode, "source": state.source, "sprints": rows},
        warnings=warnings,
    )
