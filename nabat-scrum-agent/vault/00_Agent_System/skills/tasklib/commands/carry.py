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

from .. import atomic, carry, envelope, feature, intake, language, locking, model, notify, rbac, writer
from .. import plan as plan_engine
from .. import scheduler as calendar
from ..errors import TaskError, UsageError
from ..model import iso_moment as _iso
from ..transports import mattermost
from ..transports.fixture import FixtureWriteTransport
from ..transports.jira import JiraTransport, JiraUnavailable
from . import capacity as capacity_commands
from . import capture
from . import draft as draft_commands
from . import review as review_commands

SKILL = "task-approval"

CARRY_NOT_FOUND = "CARRY_NOT_FOUND"
CARRY_CLOSED = "CARRY_CLOSED"
CARRY_AMBIGUOUS = "CARRY_AMBIGUOUS"
CARRY_REPLY_INVALID = "CARRY_REPLY_INVALID"
CARRY_JIRA_UNAVAILABLE = "CARRY_JIRA_UNAVAILABLE"
STALE_PROPOSAL = "STALE_PROPOSAL"
CARRY_NOT_ESTIMATE = "CARRY_NOT_ESTIMATE"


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
            language.failure(
                "پرونده بازبینی انتقال خوانده نشد",
                "این خطا را به مدیر سیستم بگویید تا پرونده را بررسی کند",
            ),
            code=CARRY_NOT_FOUND,
            details={"path": str(path), "error": str(exc)},
        ) from exc
    metadata = document.metadata if isinstance(document.metadata, dict) else {}
    if not metadata:
        raise TaskError(
            language.failure(
                "پرونده بازبینی انتقال سرصفحه ندارد",
                "این خطا را به مدیر سیستم بگویید تا پرونده را بررسی کند",
            ),
            code=CARRY_NOT_FOUND,
            details={"path": str(path)},
        )
    return model.jsonable(metadata)


def save_record(vault: Path, sprint: str, record: Mapping[str, Any]) -> None:
    path = carry_path(vault, sprint)
    previous = _audit_length(path)
    with locking.FileLock(path, path=lock_path(vault, sprint)):
        atomic.atomic_write_text(path, carry.render_document(record))
    try:
        from .. import metrics as metrics_engine

        metrics_engine.emit_for_carry(vault, record, from_seq=previous + 1)
    except Exception:  # noqa: BLE001 - metrics never rolls back the transition
        pass


def _audit_length(path: Path) -> int:
    if not Path(path).is_file():
        return 0
    try:
        document = frontmatter.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return 0
    audit = document.metadata.get("audit") if isinstance(document.metadata, dict) else None
    return len(audit) if isinstance(audit, list) else 0


def _context(vault: Path, sprint: str, config_path: str | None) -> dict[str, Any]:
    return review_commands.sprint_context(vault, sprint, config_path=config_path)


def _estimate_hours(context: Mapping[str, Any], raw: Any) -> float | None:
    """Convert one carry estimate phrase at the boundary; the original stands."""
    if raw is None:
        return None
    config = context.get("config")
    rate = float(getattr(config, "estimate_hours_per_day", intake.DEFAULT_ESTIMATE_HOURS_PER_DAY))
    try:
        return intake.parse_estimate(raw, hours_per_day=rate).hours
    except intake.EstimateError as error:
        raise TaskError(
            language.failure(
                f"ساعت «{raw}» برای بازبینی انتقال خوانده نشد: {error.what_failed}",
                "یک عدد مثبت با گام 0.5 یا عبارت روز بفرستید؛ مقادیر مجاز: "
                f"{intake.ACCEPTED_HOURS}",
            ),
            code=CARRY_REPLY_INVALID,
            details={"hours": raw, "accepted": intake.ACCEPTED_HOURS},
        ) from error


def _raw_sprint(vault: Path, name: str) -> Mapping[str, Any]:
    for sprint in draft_commands._registry_sprints(Path(vault)) or []:
        if str(sprint.get("name") or "") == name:
            return sprint
    return {}


def _role(actor: str, env: Mapping[str, str] | None) -> str:
    if rbac.normalize(actor) == "scheduler":
        return "scheduler"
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
        language.failure(
            f"`{task_id}` در فهرست کاندیدهای بازبینی انتقال این اسپرینت نیست",
            "شناسه تسک را با `carry status` بررسی کنید",
        ),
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


def _deliver_open_messages(
    vault: Path,
    *,
    sprint: str,
    record: Mapping[str, Any],
    schedule: carry.Schedule,
    now: datetime,
    env: Mapping[str, str] | None,
    defer_outside_window: bool,
) -> list[dict[str, Any]]:
    """Send the carry-open DMs and the admin nudge through the ledger.

    Idempotent: a sent or skipped entry is left alone, a failed or stale
    ``sending`` entry is recovered by its ``ref`` before any resend. The report
    itself is a management-channel post and stays with ``open_review``.
    """
    if schedule.reply_deadline is not None and now > schedule.reply_deadline:
        return []
    developers = carry.developers_of(record.get("candidates") or [])
    if not developers:
        return []
    mapping = draft_commands.load_team_mapping(vault)
    transport = _transport(env)
    results: list[dict[str, Any]] = []
    deadline = schedule.reply_deadline or schedule.close_tick
    for developer in developers:
        message = carry.render_dm(
            developer,
            carry.candidates_for(record.get("candidates") or [], developer),
            sprint=sprint,
            reply_deadline=schedule.reply_deadline,
        )
        results.append(
            {
                "audience": "developer",
                "recipient": developer,
                **notify.deliver_dm(
                    vault,
                    sprint=sprint,
                    recipient=developer,
                    kind="carry_open",
                    body=message,
                    now=now,
                    due_at=schedule.open_at,
                    deadline=deadline,
                    transport=transport,
                    window=calendar.preferred_window_for(mapping, developer),
                    defer_outside_window=defer_outside_window,
                    payload={"action": "carry_open", "sprint": sprint},
                ),
            }
        )
    admins = rbac.admins(dict(env) if env is not None else None)
    nudge = (
        f"بازبینی انتقال {sprint} باز است: "
        f"{len(record.get('candidates') or [])} کاندید، "
        f"{len(developers)} توسعه‌دهنده. "
        f"پاسخ‌ها تا {carry.isoformat(schedule.reply_deadline) or 'پیش از بستن'} سررسیدند؛ "
        "با `carry decide` برای هر تسک تصمیم بگیر."
    )
    for admin in admins:
        results.append(
            {
                "audience": "admin",
                "recipient": admin,
                **notify.deliver_dm(
                    vault,
                    sprint=sprint,
                    recipient=admin,
                    kind="carry_open",
                    body=nudge,
                    now=now,
                    due_at=schedule.open_at,
                    deadline=schedule.close_tick,
                    transport=transport,
                    window=calendar.preferred_window_for(mapping, admin),
                    defer_outside_window=defer_outside_window,
                    payload={"action": "carry_open", "sprint": sprint},
                ),
            }
        )
    return results


def _audit_deliveries(
    record: dict[str, Any],
    results: list[dict[str, Any]],
    *,
    at: str,
    actor: str,
    role: str,
) -> bool:
    changed = False
    for result in results:
        if result.get("status") not in ("sent", "recovered"):
            continue
        entry = result.get("entry") or {}
        record["audit"].append(
            carry.audit_entry(
                record,
                at=at,
                by=actor,
                role=role,
                action="carry.dm_sent",
                detail=(
                    f"{result.get('audience')}={result.get('recipient')}; "
                    f"message_id={entry.get('message_id')}"
                ),
            )
        )
        changed = True
    return changed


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
    defer_outside_window: bool = False,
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
                    f"اجرای آزمایشی: {sprint_name} روز کاری ندارد؛ چیزی باز نمی‌شد",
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
            f"{sprint_name} روز کاری ندارد؛ بازبینی انتقالی باز نشد",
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
            f"بازبینی انتقال {sprint_name} در {_iso(schedule.open_at)} باز می‌شود",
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
            defer_outside_window=defer_outside_window,
        )

    raw = _raw_sprint(vault, sprint_name)
    jql = carry.candidate_jql(sprint_name, raw.get("jira_sprint_id"))
    try:
        issues = carry.search_issues(jira_transport_for(env), jql)
    except (JiraUnavailable, ValueError) as exc:
        raise TaskError(
            language.failure(
                "Jira could not be read, so no carry-over candidates were recorded",
                "دسترسی Jira و مقدار `jira` در `config.yaml` را بررسی کنید؛ "
                "این خطا را به مدیر سیستم بگویید",
                reader="operator",
            ),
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
            f"اجرای آزمایشی: بازبینی انتقال {sprint_name} باز می‌شد",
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
                language.failure(
                    "the management report was not posted; the carry-over record is stored "
                    f"({exc})",
                    "عضویت ربات در کانال مدیریت را بررسی کنید و گزارش را دوباره بفرستید؛ "
                    "این خطا را به مدیر سیستم بگویید",
                    reader="operator",
                )
            )

    deliveries: list[dict[str, Any]] = []
    if send:
        deliveries = _deliver_open_messages(
            vault,
            sprint=sprint_name,
            record=record,
            schedule=schedule,
            now=now,
            env=env,
            defer_outside_window=defer_outside_window,
        )
        for result in deliveries:
            if result.get("status") == "failed":
                warnings.append(
                    language.failure(
                        f"the carry-open DM to {result.get('recipient')} failed: "
                        f"{result.get('error')}",
                        "پنجره پیام خصوصی و اتصال Mattermost را بررسی کنید؛ "
                        "پویش بعدی دوباره تلاش می‌کند",
                        reader="operator",
                    )
                )
        if _audit_deliveries(record, deliveries, at=at, actor=actor_name, role=role):
            record["updated_at"] = _iso(now)
            save_record(vault, sprint_name, record)

    data["report"] = {
        "text": text,
        "message_id": (posted or {}).get("id"),
        "permalink": (posted or {}).get("permalink"),
    }
    message = (
        f"{sprint_name}: بازبینی انتقال باز شد با {len(candidates)} کاندید، "
        f"{len(dms)} توسعه‌دهنده و {len(unmatched)} مورد بی‌تطبیق"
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
    defer_outside_window: bool = False,
) -> envelope.Envelope:
    """Idempotent re-entry: never reopen, never resend, refresh unclarified."""
    warnings: list[str] = []
    at = _iso(now)
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: بازبینی انتقال {sprint} از قبل باز است؛ چیزی تغییر نمی‌کرد",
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
            f"بازبینی انتقال {sprint} بسته است",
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
                warnings.append(
                    language.failure(
                        f"the stored carry-over report could not be posted: {exc}",
                        "عضویت ربات در کانال مدیریت را بررسی کنید؛ این خطا را به مدیر سیستم بگویید",
                        reader="operator",
                    )
                )

    if send and not effective_dry_run:
        deliveries = _deliver_open_messages(
            vault,
            sprint=sprint,
            record=record,
            schedule=schedule,
            now=now,
            env=env,
            defer_outside_window=defer_outside_window,
        )
        if _audit_deliveries(record, deliveries, at=at, actor=actor, role=role):
            changed = True
        for result in deliveries:
            if result.get("status") == "failed":
                warnings.append(
                    language.failure(
                        f"the carry-open DM to {result.get('recipient')} failed: "
                        f"{result.get('error')}",
                        "پنجره پیام خصوصی و اتصال Mattermost را بررسی کنید؛ "
                        "پویش بعدی دوباره تلاش می‌کند",
                        reader="operator",
                    )
                )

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
        f"بازبینی انتقال {sprint} از قبل باز است", data=data, warnings=warnings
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
            language.failure(
                "فقط می‌توانید به بازبینی انتقال خودتان پاسخ دهید",
                "برای همکار غایب، مدیر با `carry propose` پیشنهاد می‌دهد",
            ),
            details={"actor": actor_name, "developer": writer, "command": "carry propose"},
        )

    path = carry_path(vault, sprint_name)
    record = load_record(path)
    if record is None:
        raise TaskError(
            language.failure(
                f"برای `{sprint_name}` هنوز بازبینی انتقالی باز نشده است",
                "زمان باز شدن بازبینی را با `carry status` ببینید و اگر لازم است با مدیر هماهنگ کنید",
            ),
            code=CARRY_NOT_FOUND,
            details={"sprint": sprint_name, "path": str(path)},
        )
    if record.get("closed_at"):
        raise TaskError(
            language.failure(
                f"بازبینی انتقال `{sprint_name}` بسته شده است",
                "برای ثبت تصمیم تازه با مدیر هماهنگ کنید",
            ),
            code=CARRY_CLOSED,
            details={"sprint": sprint_name, "closed_at": record.get("closed_at")},
        )

    candidates = carry.candidates_for(record.get("candidates") or [], writer)
    if not candidates:
        raise TaskError(
            language.failure(
                f"برای `{writer}` در {sprint_name} کاندید انتقالی نیست",
                "بازبینی انتقال را با `carry status` ببینید و اگر لازم است با مدیر هماهنگ کنید",
            ),
            code=CARRY_REPLY_INVALID,
            details={
                "developer": writer,
                "sprint": sprint_name,
                "errors": [f"هیچ تسک کاندیدی برای {writer} نیست"],
            },
        )

    parsed = carry.parse_reply(
        reply,
        candidates,
        hours_per_day=float(
            getattr(
                context.get("config"),
                "estimate_hours_per_day",
                intake.DEFAULT_ESTIMATE_HOURS_PER_DAY,
            )
        ),
    )
    if parsed.unknown_tasks:
        raise TaskError(
            language.failure(
                "در پاسخ، تسکی نام برده شده که کاندید انتقال نیست",
                "شناسه‌ها را بررسی کنید و پاسخ را دوباره بفرستید؛ چیزی ثبت نشد",
            ),
            code=CARRY_AMBIGUOUS,
            details={
                "developer": writer,
                "unknown_tasks": parsed.unknown_tasks,
                "candidates": [str(item.get("task_id")) for item in candidates],
            },
        )
    if not parsed.ok:
        raise TaskError(
            language.failure(
                "پاسخ بازبینی انتقال معتبر نیست",
                "خطاهای فهرست‌شده را اصلاح کنید و پاسخ را دوباره بفرستید؛ چیزی ثبت نشد",
            ),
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
            "پیشنهاد انتقال تجزیه‌شده را بررسی کن، سپس تأیید کن",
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
            "اجرای آزمایشی: پاسخ انتقال ثبت می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": [{"action": "carry_collect", **data}]},
            data=data,
        )
    return envelope.ok(
        f"{len(proposals)} پیشنهاد انتقال برای {writer} ثبت شد", data=data
    )


def _confirmation_text(entries: list[carry.ParsedReply]) -> str:
    lines = ["این چیزی است که فهمیدم — تأیید یا اصلاح کنید:"]
    for entry in entries:
        lines.append(f"- {entry.task_id}: {entry.kind} → {carry.hours(entry.proposed_remaining)}")
    lines.append("برای ثبت، `confirm` را بفرست، یا خط همان تسک را اصلاح کن.")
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
            language.failure(
                f"برای `{sprint_name}` هنوز بازبینی انتقالی باز نشده است",
                "زمان باز شدن بازبینی را با `carry status` ببینید و اگر لازم است با مدیر هماهنگ کنید",
            ),
            code=CARRY_NOT_FOUND,
            details={"sprint": sprint_name, "path": str(path)},
        )
    if record.get("closed_at"):
        raise TaskError(
            language.failure(
                f"بازبینی انتقال `{sprint_name}` بسته شده است",
                "برای ثبت تصمیم تازه با مدیر هماهنگ کنید",
            ),
            code=CARRY_CLOSED,
            details={"sprint": sprint_name, "closed_at": record.get("closed_at")},
        )
    candidate = _candidate(record, task_id)
    if str(candidate.get("assignee")) != writer:
        raise TaskError(
            language.failure(
                f"تسک `{task_id}` به `{writer}` سپرده نشده است",
                "شناسه تسک را با `carry status` بررسی کنید",
            ),
            code=CARRY_REPLY_INVALID,
            details={"task_id": task_id, "assignee": candidate.get("assignee")},
        )

    last_known = candidate.get("last_known_remaining")
    hours_value = _estimate_hours(context, hours)
    proposed = carry._number(hours_value) if hours_value is not None else None
    if kind in ("valid",):
        proposed = last_known
    elif kind in ("reduced", "extend"):
        if proposed is None:
            raise UsageError(
                f"--hours is required for a {kind} proposal",
                details={"kind": kind, "accepted": intake.ACCEPTED_HOURS},
            )
        if not carry._is_half_step(float(proposed)) or float(proposed) <= 0:
            raise TaskError(
                language.failure(
                    "ساعت پیشنهادی برای بازبینی انتقال عدد معتبری نیست",
                    "یک عدد مثبت با گام 0.5 بفرستید؛ مقادیر مجاز: "
                    f"{intake.ACCEPTED_HOURS}",
                ),
                code=CARRY_REPLY_INVALID,
                details={"hours": hours, "accepted": intake.ACCEPTED_HOURS},
            )
        if kind == "reduced" and float(proposed) >= float(last_known):
            raise TaskError(
                language.failure(
                    f"`reduced` باید کمتر از آخرین مقدار `{task_id}` باشد "
                    f"({carry.hours(last_known)})",
                    "`valid` یا `extend` را با ساعت درست بفرستید",
                ),
                code=CARRY_REPLY_INVALID,
                details={"task_id": task_id, "hours": proposed, "last_known": last_known},
            )
        if kind == "extend" and float(proposed) <= float(last_known):
            raise TaskError(
                language.failure(
                    f"`extend` باید بیشتر از آخرین مقدار `{task_id}` باشد "
                    f"({carry.hours(last_known)})",
                    "`valid` یا `reduced` را با ساعت درست بفرستید",
                ),
                code=CARRY_REPLY_INVALID,
                details={"task_id": task_id, "hours": proposed, "last_known": last_known},
            )
    elif kind == "blocked":
        proposed = last_known
        if not str(note or "").strip():
            raise TaskError(
                language.failure(
                    f"پیشنهاد مسدود برای `{task_id}` دلیل ندارد",
                    "دلیل مسدودی را با `--note` بفرستید",
                ),
                code=CARRY_REPLY_INVALID,
                details={"task_id": task_id},
            )
    elif kind == "scope_changed":
        proposed = last_known
        if not str(note or "").strip():
            raise TaskError(
                language.failure(
                    f"پیشنهاد تغییر دامنه برای `{task_id}` یادداشت ندارد",
                    "دامنه تازه را با `--note` بفرستید",
                ),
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
            f"ثبت مدیر: {kind}"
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
            "اجرای آزمایشی: پیشنهاد انتقال ارائه‌شده توسط ادمین ثبت می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": [{"action": "carry_propose", **data}]},
            data=data,
        )
    return envelope.ok(
        f"پیشنهاد {kind} ارائه‌شده توسط ادمین برای {task_id} ثبت شد", data=data
    )


# ── decisions, Jira apply, and successor import ─────────────────────────────


def _draft_task(
    vault: Path, sprint: str, developer: str, task_id: str
) -> tuple[Path, dict[str, Any], dict[str, Any]] | None:
    path = draft_commands.draft_path(vault, sprint, developer)
    if not path.is_file():
        return None
    metadata, _body = draft_commands.load_draft(path)
    for task in metadata.get("tasks") or []:
        if isinstance(task, dict) and str(task.get("id")) == str(task_id):
            return path, metadata, task
    return None


def _save_draft(path: Path, metadata: dict[str, Any], *, actor: str) -> None:
    capture.finish(metadata, actor=actor, material_change=False)
    draft_commands.save_draft(path, metadata)


def _successor_raw(
    vault: Path, closing: Mapping[str, Any], requested: str | None = None
) -> Mapping[str, Any] | None:
    if requested:
        ref = capacity_commands._resolve_sprint(vault, requested)
        return _raw_sprint(vault, str(ref["name"]))
    number = closing.get("number")
    sprints = draft_commands._registry_sprints(vault) or []
    if isinstance(number, int) and not isinstance(number, bool):
        for sprint in sprints:
            if sprint.get("number") == number + 1:
                return sprint
    closing_start = closing.get("start_date")
    candidates: list[Mapping[str, Any]] = []
    for sprint in sprints:
        if str(sprint.get("name")) == str(closing.get("name")):
            continue
        start = sprint.get("start_date")
        if isinstance(start, str) and isinstance(closing_start, str) and start > closing_start:
            candidates.append(sprint)
    if candidates:
        return sorted(candidates, key=lambda item: str(item.get("start_date")))[0]
    return None


def _successor_context(
    vault: Path,
    closing: Mapping[str, Any],
    config_path: str | None,
    requested: str | None = None,
) -> dict[str, Any] | None:
    try:
        raw = _successor_raw(vault, closing, requested)
    except TaskError:
        return None
    if raw is None:
        return None
    try:
        return review_commands.sprint_context(
            vault, str(raw.get("name")), config_path=config_path
        )
    except TaskError:
        return None


def _grace_deadline(context: Mapping[str, Any] | None) -> datetime | None:
    if context is None:
        return None
    return carry.grace_deadline(
        start_date=context["start_date"],
        end_date=context["end_date"],
        workdays=context["workdays"],
        holidays=context["holidays"],
        timezone=context["timezone"],
    )


def _mark_missed_review(
    vault: Path,
    record: dict[str, Any],
    *,
    now: datetime,
    successor: Mapping[str, Any] | None,
    actor: str,
    dry_run: bool,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """Record ``carry.review_missed`` after the two-working-day grace."""
    if successor is None or record.get("review_missed_at"):
        return []
    deadline = _grace_deadline(successor)
    if deadline is None or now <= deadline:
        return []
    at = _iso(now)
    missed: list[str] = []
    decided: set[str] = set()
    for proposal in record.get("proposals") or []:
        if not isinstance(proposal, dict):
            continue
        decided.add(str(proposal.get("task_id")))
        if str(proposal.get("decision") or "none") != "none":
            continue
        proposal["decision"] = "not_approved"
        proposal["decided_by"] = actor
        proposal["decided_at"] = at
        proposal["apply_status"] = "skipped"
        proposal["last_error"] = None
        missed.append(str(proposal.get("task_id")))
        record.setdefault("audit", []).append(
            carry.audit_entry(
                record,
                at=at,
                by=actor,
                role=_role(actor, env),
                action="carry.review_missed",
                task_id=str(proposal.get("task_id")),
                detail="two working days after the successor start; no estimate change",
            )
        )
    for candidate in record.get("candidates") or []:
        if not isinstance(candidate, Mapping):
            continue
        task_id = str(candidate.get("task_id"))
        if task_id in decided:
            continue
        missed.append(task_id)
        record.setdefault("audit", []).append(
            carry.audit_entry(
                record,
                at=at,
                by=actor,
                role=_role(actor, env),
                action="carry.review_missed",
                task_id=task_id,
                detail="unclarified at the grace deadline; no estimate change",
            )
        )
    if not missed:
        return []
    record["review_missed_at"] = at
    if not dry_run:
        for task_id in missed:
            closing = str(record.get("sprint") or "")
            candidate = carry.candidate_for(record, task_id) or {}
            developer = str(candidate.get("assignee") or "")
            found = _draft_task(vault, closing, developer, task_id) if developer else None
            if found is None:
                continue
            path, metadata, task = found
            existing = task.get("carry") if isinstance(task.get("carry"), dict) else {}
            existing["status"] = "not_approved"
            existing["apply_status"] = "skipped"
            task["carry"] = existing
            _save_draft(path, metadata, actor=actor)
    return missed


def _apply_carry_status(
    task: dict[str, Any],
    *,
    proposal: Mapping[str, Any],
    status: str,
    apply_status: str,
    at: str | None,
    reviewer: str,
    last_error: str | None = None,
    attempts: int | None = None,
) -> None:
    block = task.get("carry") if isinstance(task.get("carry"), dict) else {}
    previous = block.get("attempts")
    count = int(previous) if isinstance(previous, int) else 0
    block.update(
        {
            "status": status,
            "apply_status": apply_status,
            "reviewed_by": reviewer,
            "reviewed_at": at,
            "applied_at": at if apply_status == "applied" else block.get("applied_at"),
            "attempts": (count + 1) if attempts is None else attempts,
            "last_error": last_error,
        }
    )
    task["carry"] = block


def decide(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    task_id: str,
    decision: str,
    hours: float | None = None,
    reason: str | None = None,
    base_revision: str | None = None,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: Mapping[str, str] | None = None,
) -> envelope.Envelope:
    """One per-task admin decision: approve, modify, reject, or cancel."""
    admin_name = rbac.require_admin(admin, dict(env) if env is not None else None)
    command = str(decision or "").strip().lower()
    if command not in carry.DECISION_COMMANDS:
        raise UsageError(
            f"--decision must be one of {', '.join(carry.DECISION_COMMANDS)}",
            details={"accepted": list(carry.DECISION_COMMANDS), "value": decision},
        )
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = _context(vault, sprint, config_path)
    sprint_name = str(context["name"])
    now = review_commands.parse_now(now_value, context["timezone"])
    at = _iso(now)
    path = carry_path(vault, sprint_name)
    record = load_record(path)
    if record is None:
        raise TaskError(
            language.failure(
                f"برای `{sprint_name}` هنوز بازبینی انتقالی باز نشده است",
                "زمان باز شدن بازبینی را با `carry status` ببینید و اگر لازم است با مدیر هماهنگ کنید",
            ),
            code=CARRY_NOT_FOUND,
            details={"sprint": sprint_name, "path": str(path)},
        )
    proposal = carry.proposal_for(record, task_id)
    candidate = carry.candidate_for(record, task_id) or {}
    if proposal is None:
        raise TaskError(
            language.failure(
                f"برای `{task_id}` پیشنهاد انتقالی برای تصمیم‌گیری نیست",
                "پیشنهادها را با `carry status` ببینید",
            ),
            code=CARRY_NOT_FOUND,
            details={"sprint": sprint_name, "task_id": task_id, "reason": "no_proposal"},
        )
    successor = _successor_context(vault, context, config_path)
    missed = _mark_missed_review(
        vault,
        record,
        now=now,
        successor=successor,
        actor=admin_name,
        dry_run=effective_dry_run,
        env=env,
    )
    if record.get("review_missed_at"):
        raise TaskError(
            language.failure(
                "مهلت دو روز کاری بازبینی انتقال گذشته است و تغییر برآورد پذیرفته نمی‌شود",
                "برای تغییر دیرهنگام با مدیر هماهنگ کنید",
            ),
            code=CARRY_CLOSED,
            details={
                "sprint": sprint_name,
                "task_id": task_id,
                "review_missed_at": record.get("review_missed_at"),
            },
        )
    if missed and str(proposal.get("decision") or "none") in ("none", "not_approved"):
        raise TaskError(
            language.failure(
                "مهلت دو روز کاری بازبینی انتقال گذشته است و تغییر برآورد پذیرفته نمی‌شود",
                "برای تغییر دیرهنگام با مدیر هماهنگ کنید",
            ),
            code=CARRY_CLOSED,
            details={"sprint": sprint_name, "task_id": task_id, "missed": missed},
        )

    winner = str(proposal.get("decision") or "none")
    if winner == "not_approved" and str(proposal.get("decided_by") or "") in (
        "",
        "system",
        "agent",
        "task-scheduler",
    ):
        # A close-time silence marker never blocks a late carry edit inside the
        # grace window; the explicit decision replaces it.
        winner = "none"
    if winner != "none":
        raise TaskError(
            language.failure(
                f"برای `{task_id}` پیش‌تر تصمیم انتقال ثبت شده است (`{winner}`)",
                "برای تصمیم تازه با مدیر هماهنگ کنید",
            ),
            code="ALREADY_DECIDED",
            details={
                "task_id": task_id,
                "winner": winner,
                "decided_by": proposal.get("decided_by"),
                "decided_at": proposal.get("decided_at"),
            },
        )
    version = str(proposal.get("proposal_version") or "")
    if base_revision is not None and str(base_revision) != version:
        raise TaskError(
            language.failure(
                "پیشنهاد انتقال پس از مطالعه شما تغییر کرده است",
                "آن را دوباره بخوانید و تصمیم را تکرار کنید",
            ),
            code=STALE_PROPOSAL,
            details={
                "task_id": task_id,
                "base_revision": base_revision,
                "current_proposal_version": version,
            },
        )
    if str(proposal.get("kind")) in carry.REPORT_ONLY_KINDS and command in ("approve", "modify"):
        raise TaskError(
            language.failure(
                f"پیشنهاد `{task_id}` از نوع `{proposal.get('kind')}` است نه ویرایش برآورد",
                "اگر کار نباید منتقل شود آن را لغو کنید",
            ),
            code=CARRY_NOT_ESTIMATE,
            details={"task_id": task_id, "kind": proposal.get("kind")},
        )

    last_known = carry._number(proposal.get("last_known_remaining"))
    approved = carry._number(proposal.get("proposed_remaining"))
    if command == "approve":
        effective = approved
        status = "approved"
    elif command == "modify":
        if hours is None or not str(hours).strip():
            raise UsageError(
                "--hours is required with --decision modify",
                details={"accepted": intake.ACCEPTED_HOURS},
            )
        value = float(_estimate_hours(context, hours))
        if value <= 0 or not carry._is_half_step(value):
            raise TaskError(
                language.failure(
                    "ساعت تصمیم اصلاحی عدد معتبری نیست",
                    "یک عدد مثبت با گام 0.5 بفرستید",
                ),
                code=CARRY_REPLY_INVALID,
                details={"hours": hours},
            )
        effective = carry._number(value)
        status = "approved"
    elif command == "reject":
        effective = last_known
        status = "rejected"
    else:  # cancel
        effective = last_known
        status = "skipped"

    if effective is None:
        raise TaskError(
            language.failure(
                f"برای `{task_id}` ساعت باقی‌مانده‌ای ثبت نشده است",
                "با مدیر هماهنگ کنید تا مقدار تسک در Jira اصلاح شود",
            ),
            code=CARRY_REPLY_INVALID,
            details={"task_id": task_id},
        )

    target = copy.deepcopy(record) if effective_dry_run else record
    target_proposal = carry.proposal_for(target, task_id)
    assert target_proposal is not None
    target_proposal["decision"] = carry.DECISION_FOR_COMMAND[command]
    target_proposal["decided_by"] = admin_name
    target_proposal["decided_at"] = at
    target_proposal["late"] = carry.is_late(target, now)
    target_proposal["last_error"] = None
    if command == "modify":
        target_proposal["proposed_remaining"] = effective
    if command == "cancel":
        target_proposal["apply_status"] = "pending"
    elif command == "reject":
        target_proposal["apply_status"] = "skipped"
    else:
        target_proposal["apply_status"] = "pending"

    note = str(reason or "").strip() or (
        str(proposal.get("scope_note") or "").strip() if command == "cancel" else ""
    )
    target.setdefault("audit", []).append(
        carry.audit_entry(
            target,
            at=at,
            by=admin_name,
            role="manager",
            action="carry.decided",
            task_id=task_id,
            detail=(
                f"decision={carry.DECISION_FOR_COMMAND[command]}; "
                f"remaining={carry.hours(effective)}"
                + (f"; reason={note}" if note else "")
            ),
        )
    )
    if target_proposal["late"]:
        target.setdefault("audit", []).append(
            carry.audit_entry(
                target,
                at=at,
                by=admin_name,
                role="manager",
                action="carry.late_edit",
                task_id=task_id,
                detail=f"after {target.get('close_tick')}; applies in the successor sprint",
            )
        )
    if not effective_dry_run:
        target["updated_at"] = at

    developer = str(candidate.get("assignee") or "")
    draft_written = False
    if developer:
        found = _draft_task(vault, sprint_name, developer, task_id)
        if found is not None:
            draft_path, metadata, task = found
            block = task.get("carry") if isinstance(task.get("carry"), dict) else {}
            block.update(
                {
                    "from_sprint": sprint_name,
                    "original_hours": candidate.get("original_hours"),
                    "last_known_remaining": last_known,
                    "proposed_remaining": effective,
                    "kind": proposal.get("kind"),
                    "progress_note": proposal.get("progress_note"),
                    "blocked_reason": proposal.get("blocked_reason"),
                    "scope_note": proposal.get("scope_note"),
                    "source": proposal.get("source"),
                    "supplied_by": proposal.get("supplied_by"),
                    "proposal_id": proposal.get("proposal_version"),
                    "proposal_version": proposal.get("proposal_version"),
                    "replied_at": proposal.get("replied_at"),
                    "status": status,
                    "reviewed_by": admin_name,
                    "reviewed_at": at,
                    "apply_status": target_proposal["apply_status"],
                    "attempts": block.get("attempts") or 0,
                    "last_error": None,
                }
            )
            task["carry"] = block
            if command == "cancel":
                task["state"] = "cancelled"
                task["updated_at"] = at
                task["updated_by"] = admin_name
                jira = task.get("jira") if isinstance(task.get("jira"), dict) else {}
                jira["pending_action"] = "cancel"
                jira["cancel_reason"] = note or "تغییر دامنه؛ از بازبینی انتقال لغو شد"
                jira["gate_reason"] = None
                task["jira"] = jira
            if not effective_dry_run:
                _save_draft(draft_path, metadata, actor=admin_name)
                draft_written = True
            elif effective_dry_run:
                pass

    data = {
        "status": "recorded",
        "sprint": sprint_name,
        "task_id": task_id,
        "decision": carry.DECISION_FOR_COMMAND[command],
        "effective_remaining": effective,
        "late_carry_edit": bool(target_proposal["late"]),
        "proposal": dict(target_proposal),
        "path": str(path),
        "draft_written": draft_written,
    }

    cancel_outcome: dict[str, Any] | None = None
    if command == "cancel":
        if effective_dry_run:
            cancel_outcome = {
                "status": "planned",
                "task_id": task_id,
                "jira_key": candidate.get("jira_key"),
            }
        else:
            if not draft_written:
                save_record(vault, sprint_name, target)
            cancel_outcome = _apply_cancel_decision(
                vault,
                sprint=sprint_name,
                context=context,
                record=target,
                proposal=target_proposal,
                candidate=candidate,
                admin=admin_name,
                at=at,
                reason=note,
                dry_run=False,
                config_path=config_path,
                env=env,
            )
            data["apply_status"] = target_proposal.get("apply_status")
        data["cancel"] = cancel_outcome

    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: تصمیم {command} برای {task_id} ثبت می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": [{"action": "carry_decide", **data}]},
            data=data,
        )

    if not (command == "cancel"):
        target["updated_at"] = at
        save_record(vault, sprint_name, target)
    elif draft_written:
        target["updated_at"] = at
        save_record(vault, sprint_name, target)

    return envelope.ok(
        f"{task_id}: تصمیم انتقال به‌صورت {data['decision']} ثبت شد"
        + (" (ویرایش دیرهنگام انتقال)" if data["late_carry_edit"] else ""),
        data=data,
    )


def _apply_cancel_decision(
    vault: Path,
    *,
    sprint: str,
    context: Mapping[str, Any],
    record: dict[str, Any],
    proposal: dict[str, Any],
    candidate: Mapping[str, Any],
    admin: str,
    at: str,
    reason: str,
    dry_run: bool,
    config_path: str | None,
    env: Mapping[str, str] | None,
) -> dict[str, Any]:
    """Post-approval cancellation through the one writer."""
    task_id = str(proposal.get("task_id"))
    developer = str(candidate.get("assignee") or "")
    note = reason or "از بازبینی انتقال لغو شد"
    if not developer:
        return {"status": "failed", "task_id": task_id, "reason": "needs_assignee"}
    found = _draft_task(vault, sprint, developer, task_id)
    if found is None:
        return {"status": "failed", "task_id": task_id, "reason": "draft_not_found"}
    path, metadata, task = found
    jira = task.get("jira") if isinstance(task.get("jira"), dict) else {}
    jira["pending_action"] = "cancel"
    jira["cancel_reason"] = note
    jira["gate_reason"] = None
    task["jira"] = jira
    task["state"] = "cancelled"
    if dry_run:
        return {
            "status": "planned",
            "task_id": task_id,
            "jira_key": jira.get("key"),
            "cancel_mode": "vault_only" if not jira.get("key") else "writer",
        }
    _save_draft(path, metadata, actor=admin)
    sprint_context = writer.sprint_context(vault, str(context["name"]))
    config = writer.load_config(vault, config_path)
    transport = writer.transport_for(dict(env) if env is not None else None)
    review_record = review_commands.load_review(
        review_commands.review_path(vault, str(context["name"]))
    )
    try:
        result = writer.write_task(
            vault=vault,
            sprint=sprint_context,
            config=config,
            metadata=metadata,
            task=task,
            record=review_record,
            transport=transport,
            dry_run=False,
            retries=1,
            persist=None,
        )
    except Exception as exc:  # a failed cancel keeps the decision for a retry
        proposal["apply_status"] = "failed"
        proposal["last_error"] = f"{type(exc).__name__}: {exc}"
        _apply_carry_status(
            task,
            proposal=proposal,
            status="skipped",
            apply_status="failed",
            at=None,
            reviewer=admin,
            last_error=proposal["last_error"],
        )
        _save_draft(path, metadata, actor=admin)
        return {
            "status": "failed",
            "task_id": task_id,
            "error": proposal["last_error"],
            "result": None,
        }
    applied = result.status == "cancelled"
    proposal["apply_status"] = "applied" if applied else "failed"
    proposal["applied_at"] = at if applied else None
    proposal["last_error"] = None if applied else "; ".join(result.warnings) or result.status
    _apply_carry_status(
        task,
        proposal=proposal,
        status="skipped",
        apply_status=proposal["apply_status"],
        at=at if applied else None,
        reviewer=admin,
        last_error=proposal["last_error"],
    )
    _save_draft(path, metadata, actor=admin)
    return {
        "status": proposal["apply_status"],
        "task_id": task_id,
        "jira_key": jira.get("key"),
        "cancel_mode": jira.get("cancel_mode"),
        "result": result.to_data(),
    }



def _update_successor_late(
    vault: Path,
    *,
    closing: str,
    candidate: Mapping[str, Any],
    proposal: Mapping[str, Any],
    remaining: Any,
    admin: str,
    at: str,
    successor: Mapping[str, Any],
    config_path: str | None,
) -> dict[str, Any] | None:
    developer = str(candidate.get("assignee") or "")
    key = str(candidate.get("jira_key") or "")
    if not developer:
        return None
    path = draft_commands.draft_path(vault, str(successor["name"]), developer)
    if not path.is_file():
        return None
    metadata, _body = draft_commands.load_draft(path)
    target: dict[str, Any] | None = None
    for task in metadata.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        jira = task.get("jira") if isinstance(task.get("jira"), dict) else {}
        block = task.get("carry") if isinstance(task.get("carry"), dict) else {}
        if key and str(jira.get("key") or "") == key:
            target = task
            break
        if (
            str(block.get("from_sprint") or "") == closing
            and str(block.get("proposal_version") or "")
            == str(proposal.get("proposal_version") or "")
        ):
            target = task
            break
    if target is None:
        return None
    previous = target.get("hours_needed")
    target["hours_needed"] = remaining
    target["updated_at"] = at
    target["updated_by"] = admin
    block = target.get("carry") if isinstance(target.get("carry"), dict) else {}
    block.update(
        {
            "status": "applied",
            "apply_status": "applied",
            "applied_at": at,
            "reviewed_by": admin,
            "reviewed_at": at,
            "last_error": None,
        }
    )
    target["carry"] = block
    review = metadata.get("review") if isinstance(metadata.get("review"), dict) else {}
    review["late_consent"] = True
    review["consent_at"] = at
    review["sprint_started_at"] = str(successor["start_date"]) + "T00:00:00"
    metadata["review"] = review
    capture.finish(metadata, actor=admin, material_change=True)
    audit = metadata.get("audit") if isinstance(metadata.get("audit"), list) else []
    audit.append(
        {
            "seq": len(audit) + 1,
            "at": at,
            "by": admin,
            "role": "manager",
            "action": "carry.late_edit",
            "task_id": str(target.get("id")),
            "detail": f"late_carry_edit; {carry.hours(previous)}->{carry.hours(remaining)}; {key}",
        }
    )
    metadata["audit"] = audit
    review_commands._recompute_capacity(
        vault,
        successor,
        metadata,
        config_path=config_path,
        actor=admin,
    )
    draft_commands.save_draft(path, metadata)
    if key:
        writer.update_overview(
            vault,
            sprint_name=str(successor["name"]),
            task=target,
            key=key,
        )
    return {
        "sprint": successor["name"],
        "task_id": target.get("id"),
        "previous_hours": previous,
        "hours_needed": remaining,
        "late_carry_edit": True,
        "review": {
            "late_consent": True,
            "consent_at": at,
            "sprint_started_at": review.get("sprint_started_at"),
        },
    }


def apply(
    vault: Path,
    *,
    sprint: str,
    actor: str,
    task_id: str | None = None,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: Mapping[str, str] | None = None,
) -> envelope.Envelope:
    """Apply approved carry-over estimates to Jira: description block + comment."""
    admin_name = rbac.require_admin(actor, dict(env) if env is not None else None)
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = _context(vault, sprint, config_path)
    sprint_name = str(context["name"])
    now = review_commands.parse_now(now_value, context["timezone"])
    at = _iso(now)
    path = carry_path(vault, sprint_name)
    record = load_record(path)
    if record is None:
        raise TaskError(
            language.failure(
                f"برای `{sprint_name}` هنوز بازبینی انتقالی باز نشده است",
                "زمان باز شدن بازبینی را با `carry status` ببینید و اگر لازم است با مدیر هماهنگ کنید",
            ),
            code=CARRY_NOT_FOUND,
            details={"sprint": sprint_name, "path": str(path)},
        )
    successor = _successor_context(vault, context, config_path)
    missed = _mark_missed_review(
        vault,
        record,
        now=now,
        successor=successor,
        actor=admin_name,
        dry_run=effective_dry_run,
        env=env,
    )
    late = carry.is_late(record, now)
    closing_raw = _raw_sprint(vault, sprint_name)
    allowed_sprint_ids: list[str] = []
    if closing_raw.get("jira_sprint_id"):
        allowed_sprint_ids.append(str(closing_raw["jira_sprint_id"]))
    if late and successor is not None:
        successor_raw = _raw_sprint(vault, str(successor["name"]))
        if successor_raw.get("jira_sprint_id"):
            allowed_sprint_ids.append(str(successor_raw["jira_sprint_id"]))

    targets = []
    for proposal in record.get("proposals") or []:
        if not isinstance(proposal, dict):
            continue
        if task_id is not None and str(proposal.get("task_id")) != str(task_id):
            continue
        decision = str(proposal.get("decision") or "none")
        apply_status = str(proposal.get("apply_status") or "none")
        if decision in ("approved", "modified", "cancelled") and apply_status in (
            "none",
            "pending",
            "failed",
        ):
            targets.append(proposal)
    targets.sort(key=lambda item: str(item.get("task_id")))
    if task_id is not None and not targets:
        raise TaskError(
            language.failure(
                f"برای `{task_id}` تصمیم تأییدشده یا لغوشده‌ای برای اعمال نیست",
                "تصمیم‌ها را با `carry status` ببینید",
            ),
            code=CARRY_NOT_FOUND,
            details={"sprint": sprint_name, "task_id": task_id},
        )

    transport = jira_transport_for(env)
    vault_sync_pending: list[str] = []
    applied: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    warnings: list[str] = [] if not missed else [
        language.failure(
            "مهلت دو روز کاری بازبینی انتقال گذشت",
            "تصمیم‌های ثبت‌نشده با `carry.review_missed` ثبت شدند؛ برای تغییر دیرهنگام با مدیر هماهنگ کنید",
        )
    ]
    split: list[dict[str, Any]] = []
    draft_changes: dict[Path, dict[str, Any]] = {}

    for proposal in targets:
        candidate = carry.candidate_for(record, str(proposal.get("task_id"))) or {}
        developer = str(candidate.get("assignee") or "")
        if str(proposal.get("decision")) == "cancelled":
            outcome = _apply_cancel_decision(
                vault,
                sprint=sprint_name,
                context=context,
                record=record,
                proposal=proposal,
                candidate=candidate,
                admin=admin_name,
                at=at,
                reason=str(proposal.get("scope_note") or proposal.get("blocked_reason") or ""),
                dry_run=effective_dry_run,
                config_path=config_path,
                env=env,
            )
            entry = {
                "task_id": proposal.get("task_id"),
                "jira_key": candidate.get("jira_key"),
                "status": outcome.get("status"),
                "apply_status": proposal.get("apply_status"),
            }
            if outcome.get("status") in ("applied", "planned"):
                applied.append(entry)
            else:
                failed.append(entry)
                split.append(
                    {
                        "task_id": proposal.get("task_id"),
                        "deliverable": "jira_cancel",
                        "status": "failed",
                        "fix": "`carry apply` را دوباره اجرا کنید؛ تصمیم حفظ می‌شود",
                    }
                )
            continue
        if effective_dry_run:
            entry = {
                "task_id": proposal.get("task_id"),
                "jira_key": candidate.get("jira_key"),
                "status": "planned",
                "remaining": carry.effective_remaining(proposal),
                "late": late,
                # Read-only preview: the write tool names live only in the
                # transport and the writer, so the plan names the effect.
                "calls": ["jira_get_issue", "managed_description_update", "carry_comment"],
            }
            applied.append(entry)
            continue
        remaining = carry.effective_remaining(proposal)
        if not isinstance(remaining, (int, float)) or isinstance(remaining, bool):
            proposal["apply_status"] = "failed"
            proposal["last_error"] = language.failure(
                "این پیشنهاد ساعت باقی‌مانده عددی ندارد",
                "مقدار تسک را در Jira بررسی کنید و پیشنهاد را دوباره ثبت کنید",
            )
            failed.append(
                {
                    "task_id": proposal.get("task_id"),
                    "jira_key": candidate.get("jira_key"),
                    "status": "failed",
                    "error_class": writer.VALIDATION,
                    "last_error": proposal["last_error"],
                }
            )
            continue
        result = writer.apply_carry(
            transport,
            task={
                "id": proposal.get("task_id"),
                "hours_needed": candidate.get("original_hours"),
                "carry": {"original_hours": candidate.get("original_hours")},
            },
            key=str(candidate.get("jira_key") or ""),
            proposal_id=str(proposal.get("proposal_version") or ""),
            remaining=remaining,
            approver=admin_name,
            at=at,
            allowed_sprint_ids=allowed_sprint_ids,
            retries=1,
        )
        proposal["last_error"] = result.last_error
        if result.status == "applied":
            proposal["apply_status"] = "applied"
            proposal["applied_at"] = at
            applied.append(
                {
                    "task_id": proposal.get("task_id"),
                    "jira_key": result.key,
                    "status": "applied",
                    "old_remaining": result.old_remaining,
                    "new_remaining": result.new_remaining,
                    "comment_added": result.comment_added,
                    "comment_adopted": result.comment_adopted,
                }
            )
        elif result.status == "skipped":
            proposal["apply_status"] = "skipped"
            skipped.append(
                {
                    "task_id": proposal.get("task_id"),
                    "jira_key": result.key,
                    "status": "skipped",
                    "reason": result.reason,
                }
            )
        else:
            proposal["apply_status"] = "failed"
            failed.append(
                {
                    "task_id": proposal.get("task_id"),
                    "jira_key": result.key,
                    "status": "failed",
                    "error_class": result.error_class,
                    "last_error": result.last_error,
                }
            )
            split.append(
                {
                    "task_id": proposal.get("task_id"),
                    "deliverable": "jira",
                    "status": "failed",
                    "fix": "`carry apply` را دوباره اجرا کنید؛ تصمیم حفظ می‌شود",
                }
            )
        if developer:
            found = _draft_task(vault, sprint_name, developer, str(proposal.get("task_id")))
            if found is not None:
                draft_path, metadata, task = found
                decision = str(proposal.get("decision") or "none")
                if proposal.get("apply_status") == "applied":
                    carry_status = "applied"
                elif decision == "rejected":
                    carry_status = "rejected"
                elif decision in ("approved", "modified"):
                    carry_status = "approved"
                else:
                    carry_status = "skipped"
                _apply_carry_status(
                    task,
                    proposal=proposal,
                    status=carry_status,
                    apply_status=str(proposal.get("apply_status")),
                    at=at if proposal.get("apply_status") == "applied" else None,
                    reviewer=admin_name,
                    last_error=proposal.get("last_error"),
                )
                draft_changes[draft_path] = metadata
        if proposal.get("apply_status") == "applied" and late and successor is not None:
            try:
                updated = _update_successor_late(
                    vault,
                    closing=sprint_name,
                    candidate=candidate,
                    proposal=proposal,
                    remaining=carry.effective_remaining(proposal),
                    admin=admin_name,
                    at=at,
                    successor=successor,
                    config_path=config_path,
                )
            except OSError as exc:
                updated = None
                vault_sync_pending.append(
                    str(
                        draft_commands.draft_path(
                            vault,
                            str(successor["name"]),
                            str(candidate.get("assignee")),
                        )
                    )
                )
                warnings.append(
                    language.failure(
                        f"Jira was updated but the successor Draft could not be saved: {exc}",
                        "پرونده‌های vault را بررسی کنید؛ همگام‌سازی بعدی این تغییر را کامل می‌کند",
                        reader="operator",
                    )
                )
            if updated is not None:
                applied[-1]["late"] = updated

    if not effective_dry_run:
        for draft_path, metadata in draft_changes.items():
            try:
                _save_draft(draft_path, metadata, actor=admin_name)
            except OSError as exc:
                vault_sync_pending.append(str(draft_path))
                warnings.append(
                    language.failure(
                        f"Jira was updated but the Draft could not be saved: {exc}",
                        "پرونده‌های vault را بررسی کنید؛ همگام‌سازی بعدی این تغییر را کامل می‌کند",
                        reader="operator",
                    )
                )
        record["vault_sync"] = "pending" if vault_sync_pending else None
        record["updated_at"] = at
        try:
            save_record(vault, sprint_name, record)
        except OSError as exc:
            vault_sync_pending.append(str(path))
            warnings.append(
                language.failure(
                    f"Jira was updated but the carry record could not be saved: {exc}",
                    "پرونده‌های vault را بررسی کنید؛ همگام‌سازی بعدی این تغییر را کامل می‌کند",
                    reader="operator",
                )
            )

    notifications = [
        {
            "recipient": admin_name,
            "role": "manager",
            "message": f"{sprint_name} اعمال انتقال: {len(applied)} اعمال‌شده، "
            f"{len(failed)} ناموفق، {len(skipped)} رد‌شده",
        }
    ] + [
        {
            "recipient": str(
                (carry.candidate_for(record, str(item.get("task_id"))) or {}).get(
                    "assignee"
                )
                or ""
            ),
            "role": "developer",
            "message": f"{item.get('task_id')}: تخمین انتقال به‌روزرسانی نشد؛ "
            "`carry apply` را دوباره اجرا کن",
        }
        for item in failed
    ] + [
        {
            "recipient": Path(item).stem,
            "role": "developer",
            "message": "Jira به‌روزرسانی شد اما همگام‌سازی vault در انتظار است؛ "
            "اجرای بعدی آن را هماهنگ می‌کند.",
        }
        for item in vault_sync_pending
        if Path(item).parent.name == "drafts"
    ]
    data = {
        "sprint": sprint_name,
        "late": late,
        "applied": applied,
        "skipped": skipped,
        "failed": failed,
        "missed": missed,
        "notifications": notifications,
        "vault_sync": "pending" if vault_sync_pending else "synced",
        "vault_sync_pending": vault_sync_pending,
        "split": split,
        "path": str(path),
    }
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: {len(targets)} تصمیم انتقال اعمال می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": applied},
            data=data,
            warnings=warnings,
        )
    if failed:
        warnings.append(
            language.failure(
                "بخشی از به‌روزرسانی‌های انتقال در Jira ناموفق ماند",
                "`carry apply` را دوباره اجرا کنید؛ تصمیم‌ها حفظ شده‌اند",
            )
        )
    return envelope.ok(
        f"{sprint_name}: {len(applied)} به‌روزرسانی انتقال اعمال شد، "
        f"{len(skipped)} رد شد، {len(failed)} ناموفق",
        data=data,
        warnings=warnings,
    )


def _carried_task(
    *,
    source: Mapping[str, Any],
    candidate: Mapping[str, Any],
    proposal: Mapping[str, Any] | None,
    task_id: str,
    successor: Mapping[str, Any],
    closing: str,
    at: str,
) -> dict[str, Any]:
    task = copy.deepcopy(dict(source))
    remaining = carry.effective_remaining(proposal)
    if remaining is None:
        remaining = candidate.get("last_known_remaining")
    if remaining is None:
        remaining = task.get("hours_needed")
    decision = str((proposal or {}).get("decision") or "none")
    if decision == "applied" or str((proposal or {}).get("apply_status")) == "applied":
        carry_status = "applied"
    elif decision in ("approved", "modified"):
        carry_status = "approved"
    elif decision == "rejected":
        carry_status = "rejected"
    elif decision == "not_approved":
        carry_status = "not_approved"
    elif decision == "cancelled":
        carry_status = "skipped"
    else:
        carry_status = "unclarified"
    source_jira = source.get("jira") if isinstance(source.get("jira"), Mapping) else {}
    source_carry = source.get("carry") if isinstance(source.get("carry"), Mapping) else {}
    task.update(
        {
            "id": task_id,
            "assignee": str(candidate.get("assignee")),
            "hours_needed": remaining,
            "origin": "carried",
            "phase": "carryover",
            "state": "written",
            "dedup_status": "clear",
            "dedup_reason": None,
            "dedup_candidates": [],
            "dedup_resolution": "new",
            "dedup_resolution_key": None,
            "dedup_override": False,
            "dedup_resolved_by": "agent",
            "dedup_resolved_at": at,
            "dedup_log_ref": None,
            "manager_consent": "approved",
            "manager_consent_by": str((proposal or {}).get("decided_by") or "agent"),
            "manager_consent_at": str((proposal or {}).get("decided_at") or at),
            "manager_consent_round": 1,
            "consent_source": "previous_sprint",
            "self_consented": False,
            "assignee_confirmation": {"state": "not_required", "at": None, "note": None},
            "jira": {
                **(dict(source_jira)),
                "key": str(candidate.get("jira_key")),
                "write_status": "written",
                "pending_action": None,
                "gate_reason": None,
                "written_at": source_jira.get("written_at") or at,
                "last_error": None,
                "attempts": 0,
                "vault_sync": None,
                "overview_sync": "pending",
            },
            "carry": {
                **(dict(source_carry)),
                "from_sprint": closing,
                "original_hours": candidate.get("original_hours"),
                "last_known_remaining": candidate.get("last_known_remaining"),
                "proposed_remaining": remaining,
                "kind": (proposal or {}).get("kind"),
                "progress_note": (proposal or {}).get("progress_note"),
                "blocked_reason": (proposal or {}).get("blocked_reason"),
                "scope_note": (proposal or {}).get("scope_note"),
                "source": (proposal or {}).get("source"),
                "supplied_by": (proposal or {}).get("supplied_by"),
                "proposal_id": (proposal or {}).get("proposal_version"),
                "proposal_version": (proposal or {}).get("proposal_version"),
                "replied_at": (proposal or {}).get("replied_at"),
                "status": carry_status,
                "reviewed_by": (proposal or {}).get("decided_by"),
                "reviewed_at": (proposal or {}).get("decided_at"),
                "apply_status": str((proposal or {}).get("apply_status") or "skipped"),
                "applied_at": (proposal or {}).get("applied_at"),
                "last_error": (proposal or {}).get("last_error"),
            },
            "created_at": at,
            "updated_at": at,
            "updated_by": "agent",
        }
    )
    if successor.get("jira_sprint_id"):
        task["jira"]["sprint_id"] = str(successor["jira_sprint_id"])
    task["consent_hash"] = plan_engine.task_hash(task)
    return task


def import_carry(
    vault: Path,
    *,
    sprint: str,
    actor: str,
    successor: str | None = None,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: Mapping[str, str] | None = None,
) -> envelope.Envelope:
    """Import the carried tasks into the successor sprint's Drafts."""
    actor_name = rbac.normalize(actor) or "agent"
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = _context(vault, sprint, config_path)
    sprint_name = str(context["name"])
    now = review_commands.parse_now(now_value, context["timezone"])
    at = _iso(now)
    path = carry_path(vault, sprint_name)
    record = load_record(path)
    if record is None:
        raise TaskError(
            language.failure(
                f"برای `{sprint_name}` هنوز بازبینی انتقالی باز نشده است",
                "زمان باز شدن بازبینی را با `carry status` ببینید و اگر لازم است با مدیر هماهنگ کنید",
            ),
            code=CARRY_NOT_FOUND,
            details={"sprint": sprint_name, "path": str(path)},
        )
    target_context = _successor_context(vault, context, config_path, successor)
    missed = _mark_missed_review(
        vault,
        record,
        now=now,
        successor=target_context,
        actor=actor_name,
        dry_run=effective_dry_run,
        env=env,
    )
    if target_context is None:
        entry = {
            "sprint": None,
            "imported_at": at,
            "status": "deferred",
            "reason": "awaiting_next_sprint",
            "tasks": [],
        }
        data = {
            "sprint": sprint_name,
            "status": "awaiting_next_sprint",
            "successor": None,
            "imported": [],
            "deferred": entry,
            "missed": missed,
            "path": str(path),
        }
        if effective_dry_run:
            return envelope.ok(
                "اجرای آزمایشی: اسپرینت جانشینی وجود ندارد؛ انتقال به تعویق می‌افتاد",
                code="DRY_RUN",
                dry_run=True,
                details={"planned": [entry]},
                data=data,
            )
        record.setdefault("imports", []).append(entry)
        record["updated_at"] = at
        record.setdefault("audit", []).append(
            carry.audit_entry(
                record,
                at=at,
                by=actor_name,
                role=_role(actor_name, env),
                action="carry.import_deferred",
                detail="awaiting_next_sprint",
            )
        )
        save_record(vault, sprint_name, record)
        return envelope.ok(
            f"{sprint_name}: اسپرینت جانشینی وجود ندارد، بنابراین انتقال به تعویق افتاد",
            data=data,
        )

    successor_name = str(target_context["name"])
    if successor_name == sprint_name:
        raise UsageError(
            "--successor must be a different sprint than the closing sprint",
            details={"sprint": sprint_name, "successor": successor_name},
        )
    template = draft_commands.read_template(vault)
    drafts: dict[str, tuple[Path, dict[str, Any]]] = {}
    imported: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    new_tasks: list[tuple[Path, dict[str, Any], dict[str, Any]]] = []
    candidate_rows: list[dict[str, Any]] = []

    for candidate in sorted(
        (item for item in record.get("candidates") or [] if isinstance(item, Mapping)),
        key=lambda item: str(item.get("task_id")),
    ):
        old_task_id = str(candidate.get("task_id"))
        developer = str(candidate.get("assignee") or "")
        key = str(candidate.get("jira_key") or "")
        proposal = carry.proposal_for(record, old_task_id)
        decision = str((proposal or {}).get("decision") or "none")
        if decision == "cancelled":
            skipped.append(
                {
                    "task_id": old_task_id,
                    "jira_key": key,
                    "status": "skipped",
                    "reason": "cancelled",
                }
            )
            continue
        found = _draft_task(vault, sprint_name, developer, old_task_id)
        if found is None:
            skipped.append(
                {
                    "task_id": old_task_id,
                    "jira_key": key,
                    "status": "skipped",
                    "reason": "source_task_missing",
                }
            )
            continue
        _source_path, _source_metadata, source_task = found
        if developer not in drafts:
            draft_path = draft_commands.draft_path(vault, successor_name, developer)
            if draft_path.is_file():
                metadata, _body = draft_commands.load_draft(draft_path)
            else:
                identity = draft_commands.Identity(
                    actor=draft_commands.Person(
                        username=actor_name,
                        display_name=actor_name,
                        mapped=True,
                        admin=rbac.is_admin(actor_name, dict(env) if env else None),
                    ),
                    developer=draft_commands.Person(
                        username=developer,
                        display_name=(
                            draft_commands.load_team_mapping(vault)
                            .get(developer, {})
                            .get("display_name")
                            or developer
                        ),
                        mapped=True,
                        admin=False,
                    ),
                )
                metadata = draft_commands.build_draft(
                    identity,
                    draft_commands.SprintRef(
                        name=successor_name,
                        number=target_context.get("number"),
                        registered=True,
                    ),
                    template,
                    at=at,
                )
            drafts[developer] = (draft_path, metadata)
        draft_path, metadata = drafts[developer]
        existing = None
        for task in metadata.get("tasks") or []:
            if not isinstance(task, Mapping):
                continue
            jira = task.get("jira") if isinstance(task.get("jira"), Mapping) else {}
            block = task.get("carry") if isinstance(task.get("carry"), Mapping) else {}
            same_key = bool(key) and str(jira.get("key") or "") == key
            same_carry = (
                str(block.get("from_sprint") or "") == sprint_name
                and str(block.get("proposal_version") or "")
                == str((proposal or {}).get("proposal_version") or "")
            )
            if same_key or same_carry:
                existing = task
                break
        if existing is not None:
            skipped.append(
                {
                    "task_id": old_task_id,
                    "new_task_id": existing.get("id"),
                    "jira_key": key,
                    "status": "skipped",
                    "reason": "already_imported",
                }
            )
            continue
        new_id = model.next_task_id(developer, metadata.get("tasks") or [])
        task = _carried_task(
            source=source_task,
            candidate=candidate,
            proposal=proposal,
            task_id=new_id,
            successor={**dict(target_context), **_raw_sprint(vault, successor_name)},
            closing=sprint_name,
            at=at,
        )
        metadata.setdefault("tasks", []).append(task)
        new_tasks.append((draft_path, metadata, task))
        candidate_rows.append(
            {
                "task_id": new_id,
                "old_task_id": old_task_id,
                "jira_key": key,
                "status": "imported",
                "carry_status": (task.get("carry") or {}).get("status"),
            }
        )
        imported.append(
            {
                "task_id": new_id,
                "old_task_id": old_task_id,
                "jira_key": key,
                "developer": developer,
                "hours_needed": task.get("hours_needed"),
                "carry_status": (task.get("carry") or {}).get("status"),
                "capacity": None,
            }
        )

    if not effective_dry_run:
        touched: dict[Path, dict[str, Any]] = {}
        for draft_path, metadata, _task in new_tasks:
            if draft_path in touched:
                continue
            capture.finish(metadata, actor=actor_name, material_change=True)
            try:
                review_commands._recompute_capacity(
                    vault,
                    target_context,
                    metadata,
                    config_path=config_path,
                    actor=actor_name,
                )
            except TaskError as exc:
                skipped.append(
                    {
                        "task_id": None,
                        "jira_key": None,
                        "status": "skipped",
                        "reason": f"capacity: {exc.message}",
                    }
                )
            draft_commands.save_draft(draft_path, metadata)
            touched[draft_path] = metadata
            for entry in imported:
                if entry["task_id"] in [
                    str(task.get("id")) for task in metadata.get("tasks") or []
                ]:
                    entry["capacity"] = {
                        "capacity_hours": metadata.get("capacity_hours"),
                        "planned_hours": metadata.get("planned_hours"),
                        "utilization_pct": metadata.get("utilization_pct"),
                        "capacity_status": metadata.get("capacity_status"),
                    }
        for draft_path, metadata, task in new_tasks:
            writer.update_overview(
                vault,
                sprint_name=successor_name,
                task=task,
                key=str((task.get("jira") or {}).get("key") or ""),
            )
        entry = {
            "sprint": successor_name,
            "imported_at": at,
            "status": "imported" if candidate_rows else "skipped",
            "tasks": candidate_rows,
        }
        record.setdefault("imports", []).append(entry)
        record["imported_into"] = successor_name
        record["updated_at"] = at
        for row in candidate_rows:
            record.setdefault("audit", []).append(
                carry.audit_entry(
                    record,
                    at=at,
                    by=actor_name,
                    role=_role(actor_name, env),
                    action="task.carried_in",
                    task_id=str(row["task_id"]),
                    detail=(
                        f"from {sprint_name} {row['old_task_id']}; "
                        f"{row['jira_key']}; {carry.hours(next((item['hours_needed'] for item in imported if item['task_id'] == row['task_id']), None))}"
                    ),
                )
            )
        save_record(vault, sprint_name, record)

    data = {
        "sprint": sprint_name,
        "status": "imported" if imported else "nothing_to_import",
        "successor": successor_name,
        "imported": imported,
        "skipped": skipped,
        "missed": missed,
        "path": str(path),
    }
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: {len(imported)} تسک منتقل‌شده به {successor_name} وارد می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": imported},
            data=data,
        )
    return envelope.ok(
        f"{sprint_name}: {len(imported)} تسک منتقل‌شده به {successor_name} وارد شد",
        data=data,
    )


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
            language.failure(
                f"برای `{sprint}` هنوز بازبینی انتقالی باز نشده است",
                "زمان باز شدن بازبینی را با `carry status` ببینید و اگر لازم است با مدیر هماهنگ کنید",
            ),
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
        f"بازبینی انتقال {record.get('sprint')}: "
        f"{summary['candidate_count']} کاندید، "
        f"{summary['proposal_count']} پیشنهاد، "
        f"{summary['unclarified_count']} در انتظار شفاف‌سازی",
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
            "imports": record.get("imports") or [],
            "imported_into": record.get("imported_into"),
            "review_missed_at": record.get("review_missed_at"),
        },
    )
