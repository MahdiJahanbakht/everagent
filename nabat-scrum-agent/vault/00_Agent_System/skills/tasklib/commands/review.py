"""``review open``, ``accept``, ``accept-all``, ``show``, ``status``, ``exempt``.

The pure readiness, send-moment, batch, and report rules live in
:mod:`tasklib.review`. This command layer owns identity, the sprint context, the
record lock, Draft writes, the review record, and the Mattermost post.
"""

from __future__ import annotations

import copy
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

import frontmatter
import yaml

from .. import (
    atomic,
    capacity as capacity_engine,
    configfile,
    dedup,
    diagnostics,
    envelope,
    feature,
    intake,
    language,
    locking,
    metrics as metrics_engine,
    model,
    notify,
    plan as plan_engine,
    rbac,
    review as review_engine,
    writer,
)
from .. import scheduler as calendar
from ..errors import TaskError, UsageError
from ..model import iso_moment as _iso
from ..transports import mattermost
from . import capacity as capacity_commands
from . import capture as capture_commands
from . import draft as draft_commands

SKILL = "task-approval"
SPRINT_ROOT = "01_Sprints"
DRAFTS_FOLDER = "drafts"
PLANNING_FOLDER = "planning"
REVIEW_FILE = "manager-review.md"
EXEMPTIONS_FILE = "exemptions.yaml"

REVIEW_NOT_FOUND = "REVIEW_NOT_FOUND"
REVIEW_NOT_READY = "REVIEW_NOT_READY"
ALREADY_REPORTED = "ALREADY_REPORTED"
REVIEW_BATCH_NOT_FOUND = "REVIEW_BATCH_NOT_FOUND"
STALE_PLAN = "STALE_PLAN"
FIELD_NOT_EDITABLE = "FIELD_NOT_EDITABLE"
ROUND_CAP_REACHED = "ROUND_CAP_REACHED"
OVERLOAD_CONSENT_REQUIRED = "OVERLOAD_CONSENT_REQUIRED"


# ── Person-facing copy (S4 voice) ───────────────────────────────────────────

# Every person-reader failure in this module speaks «problem؛ action» through
# ``language.failure``; operator diagnostics keep their exact English text and
# the ``--flag`` usage errors stay English for the agent (ADR 0004). These
# helpers exist only because the same sentence is raised from several commands.


def _no_review(sprint_name: str) -> str:
    """No manager-review record exists yet for this sprint."""
    return language.failure(
        f"برای `{sprint_name}` هنوز بازبینی مدیری ثبت نشده است",
        "اول `review open` را برای این اسپرینت اجرا کنید",
    )


def _record_unreadable() -> str:
    """The stored review record cannot be parsed; an operator repairs it."""
    return language.failure(
        "the stored manager-review record cannot be parsed or has no frontmatter",
        "این خطا را به مدیر سیستم بگویید تا سند بازبینی را بررسی کند",
        reader="operator",
    )


def _already_decided(subject: str, reason: Any) -> str:
    """A batch holding ``subject`` already carries a decision."""
    return language.failure(
        f"{subject} قبلاً `{reason}` شده است",
        "اولین تصمیم معتبر همین است؛ با `review show` وضعیت دسته‌ها را ببینید",
    )


def _invalid_draft(action: str) -> str:
    """The write would leave the Draft invalid, so nothing is written."""
    return language.failure(
        f"این {action} پیش‌نویس را نامعتبر می‌ساخت و چیزی نوشته نشد",
        "این خطا را به مدیر سیستم بگویید تا پیش‌نویس را بررسی کند",
    )


def _stale_revision() -> str:
    """The Draft moved under the caller's ``--base-revision``."""
    return language.failure(
        "پیش‌نویس پس از خواندن شما تغییر کرده است",
        "آن را دوباره بخوانید و همین درخواست را تکرار کنید",
    )


# ── Paths ───────────────────────────────────────────────────────────────────


def review_path(vault: Path, sprint: str) -> Path:
    sprint_name = draft_commands._safe_sprint_name(sprint)
    return vault / SPRINT_ROOT / sprint_name / PLANNING_FOLDER / REVIEW_FILE


def exemptions_path(vault: Path, sprint: str) -> Path:
    sprint_name = draft_commands._safe_sprint_name(sprint)
    return vault / SPRINT_ROOT / sprint_name / PLANNING_FOLDER / EXEMPTIONS_FILE


def _review_document(record: Mapping[str, Any]) -> str:
    front = yaml.safe_dump(
        dict(record), sort_keys=False, allow_unicode=True, default_flow_style=False
    )
    body = review_engine.render_record_body(record)
    return f"---\n{front}---\n\n{body}"


def save_review(path: Path, record: Mapping[str, Any]) -> None:
    atomic.atomic_write_text(path, _review_document(record))


def load_review(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        document = frontmatter.loads(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise TaskError(
            _record_unreadable(),
            code="REVIEW_NOT_FOUND",
            reader="operator",
            details={"path": str(path), "error": str(exc)},
        ) from exc
    metadata = document.metadata if isinstance(document.metadata, dict) else {}
    if not metadata:
        raise TaskError(
            _record_unreadable(),
            code="REVIEW_NOT_FOUND",
            reader="operator",
            details={"path": str(path)},
        )
    return model.jsonable(metadata)


def load_exemptions(vault: Path, sprint: str) -> dict[str, Any]:
    path = exemptions_path(vault, sprint)
    if not path.is_file():
        return {"schema_version": 1, "sprint": sprint, "exemptions": []}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {"schema_version": 1, "sprint": sprint, "exemptions": []}
    if not isinstance(raw, Mapping):
        return {"schema_version": 1, "sprint": sprint, "exemptions": []}
    entries = raw.get("exemptions")
    return {
        "schema_version": 1,
        "sprint": str(raw.get("sprint") or sprint),
        "exemptions": [dict(item) for item in entries or [] if isinstance(item, Mapping)],
    }


def _save_exemptions(vault: Path, sprint: str, document: Mapping[str, Any]) -> None:
    path = exemptions_path(vault, sprint)
    atomic.atomic_write_text(
        path,
        yaml.safe_dump(
            dict(document), sort_keys=False, allow_unicode=True, default_flow_style=False
        ),
    )


# ── Sprint context and clock ────────────────────────────────────────────────


def _raw_sprint(vault: Path, name: str) -> Mapping[str, Any]:
    for sprint in draft_commands._registry_sprints(vault) or []:
        if str(sprint.get("name") or "") == name:
            return sprint
    return {}


def _holiday_dates(calendar: capacity_engine.CalendarInput) -> list[date]:
    days: list[date] = []
    for entry in calendar.team_holidays or []:
        if not isinstance(entry, Mapping):
            continue
        try:
            days.append(date.fromisoformat(str(entry.get("date"))))
        except (TypeError, ValueError):
            continue
    return days


def sprint_context(
    vault: Path, sprint: str, *, config_path: str | None = None
) -> dict[str, Any]:
    ref = capacity_commands._resolve_sprint(vault, sprint)
    raw = _raw_sprint(vault, str(ref["name"]))
    config_file = capacity_engine.resolve_config_path(vault, config_path)
    timezone_name = configfile.sprint_timezone_name(
        vault, str(raw.get("timezone") or "").strip() or None, config_file
    )
    from zoneinfo import ZoneInfo

    timezone = ZoneInfo(timezone_name)
    config = capacity_engine.load_config(config_file)
    calendar = capacity_engine.load_calendar(vault, str(ref["name"]))
    return {
        "name": str(ref["name"]),
        "number": ref.get("number"),
        "start_date": ref["start_date"],
        "end_date": ref["end_date"],
        "method": str(ref.get("method") or "scrum"),
        "status": str(ref.get("status") or ""),
        "timezone_name": timezone_name,
        "timezone": timezone,
        "config": config,
        "calendar": calendar,
        "workdays": tuple(calendar.workdays or config.workdays),
        "holidays": _holiday_dates(calendar),
    }


def parse_now(value: str | None, timezone: Any) -> datetime:
    if value is None or not str(value).strip():
        return datetime.now(timezone)
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise UsageError(
            "--now must be an ISO date-time, for example 2026-12-02T10:00:00+03:30",
            details={"now": value},
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone)
    return parsed


def _parse_moment(value: Any, timezone: Any) -> datetime | None:
    """Lenient read for an optional stored timestamp; ``None`` when unusable."""
    if not value or not str(value).strip():
        return None
    try:
        moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone)
    return moment


# ── Drafts and the active set ───────────────────────────────────────────────


def draft_paths(vault: Path, sprint: str) -> list[Path]:
    folder = vault / SPRINT_ROOT / draft_commands._safe_sprint_name(sprint) / DRAFTS_FOLDER
    if not folder.is_dir():
        return []
    return sorted(path for path in folder.glob("*.md") if path.is_file())


def _candidate_developers(
    vault: Path, sprint: str, drafts: Mapping[str, Mapping[str, Any]]
) -> list[str]:
    names: set[str] = set(drafts)
    for metadata in drafts.values():
        for task in metadata.get("tasks") or []:
            if isinstance(task, Mapping):
                assignee = rbac.normalize(task.get("assignee"))
                if assignee:
                    names.add(assignee)
        for request in metadata.get("requests") or []:
            if isinstance(request, Mapping):
                target = rbac.normalize(request.get("target"))
                if target:
                    names.add(target)
    return sorted(names)


def load_drafts(vault: Path, sprint: str) -> dict[str, dict[str, Any]]:
    drafts: dict[str, dict[str, Any]] = {}
    for path in draft_paths(vault, sprint):
        developer = rbac.normalize(path.stem)
        try:
            metadata, _body = draft_commands.load_draft(path)
        except TaskError:
            continue
        if developer:
            drafts[developer] = metadata
    return drafts


def _exempt_developers(document: Mapping[str, Any]) -> set[str]:
    names: set[str] = set()
    for entry in document.get("exemptions") or []:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("active", True) is False:
            continue
        developer = rbac.normalize(entry.get("developer"))
        if developer:
            names.add(developer)
    return names


def _evaluate(
    drafts: Mapping[str, Mapping[str, Any]],
    developers: Sequence[str],
    *,
    exempt: set[str],
) -> list[review_engine.Readiness]:
    results: list[review_engine.Readiness] = []
    for developer in developers:
        results.append(
            review_engine.evaluate_readiness(
                drafts.get(developer),
                developer=developer,
                exempt=developer in exempt,
            )
        )
    return results


def _developers_in_batches(record: Mapping[str, Any] | None) -> set[str]:
    if not record:
        return set()
    return {
        str(batch.get("developer"))
        for batch in record.get("batches") or []
        if isinstance(batch, Mapping)
    }


# ── Report data helpers ─────────────────────────────────────────────────────




def _exceptions(readiness: Sequence[review_engine.Readiness]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in readiness:
        exception = item.exception()
        if exception is not None:
            result.append(exception)
    return result


def _batch_data(batch: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "review_id": batch.get("review_id"),
        "developer": batch.get("developer"),
        "round": batch.get("round"),
        "kind": batch.get("kind"),
        "plan_version": batch.get("plan_version"),
        "task_ids": [item.get("id") for item in batch.get("tasks") or []],
        "decision": batch.get("decision"),
        "state": batch.get("state"),
        "paused": _paused_batch(batch),
        "opened_at": batch.get("opened_at"),
    }


def _record_data(path: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    batches = [item for item in record.get("batches") or [] if isinstance(item, Mapping)]
    primary = record.get("primary_report") if isinstance(record.get("primary_report"), Mapping) else None
    return {
        "path": str(path),
        "sprint": record.get("sprint"),
        "sprint_number": record.get("sprint_number"),
        "timezone": record.get("timezone"),
        "primary_report": primary,
        "batches": [_batch_data(batch) for batch in batches],
        "open_batches": sum(1 for batch in batches if batch.get("decision") is None),
        "accepted_batches": sum(1 for batch in batches if batch.get("decision") == "accepted"),
        "exceptions": (primary or {}).get("exceptions") or [],
        "report_log": [
            {"kind": item.get("kind"), "at": item.get("at"), "review_id": item.get("review_id")}
            for item in record.get("report_log") or []
            if isinstance(item, Mapping)
        ],
        "created_at": record.get("created_at"),
        "updated_at": record.get("updated_at"),
    }


# ── Broadcast (the transport seam) ──────────────────────────────────────────


def _post_report(vault: Path, text: str, env: Mapping[str, str] | None) -> dict[str, Any]:
    transport = mattermost.transport_for(dict(env) if env is not None else None)
    return transport.send_report(text)


def _post_and_record(
    vault: Path,
    path: Path,
    record: dict[str, Any],
    text: str,
    *,
    env: Mapping[str, str] | None,
    primary: bool,
    failure_note: str,
    batches: Sequence[dict[str, Any]] = (),
) -> tuple[str, dict[str, Any] | None, list[str]]:
    """Post one stored report and record its id; a failure stays partial.

    The record was already saved before this call, so a transport failure loses
    nothing and a retry can repost the same stored text.
    """
    warnings: list[str] = []
    try:
        posted = _post_report(vault, text, env)
    except mattermost.MattermostUnavailable as exc:
        warnings.append(f"{failure_note}: {exc}")
        return "partial", None, warnings
    _record_message(record, posted, primary=primary, batches=batches)
    record["updated_at"] = model.now_iso()
    with locking.lock_for(path):
        save_review(path, record)
    return "sent", posted, warnings


def _nudge_admins(
    vault: Path,
    sprint: str,
    *,
    now: datetime,
    deadline: datetime,
    text: str,
    admins: Sequence[str],
    env: Mapping[str, str] | None,
) -> list[dict[str, Any]]:
    """DM each admin a short nudge, never the full report, through the ledger."""
    if not admins:
        return []
    mapping = draft_commands.load_team_mapping(vault)
    transport = mattermost.transport_for(dict(env) if env is not None else None)
    results: list[dict[str, Any]] = []
    for admin in admins:
        results.append(
            notify.deliver_dm(
                vault,
                sprint=sprint,
                recipient=admin,
                kind="report_nudge",
                body=text,
                now=now,
                deadline=deadline,
                transport=transport,
                window=calendar.preferred_window(mapping.get(admin)),
                defer_outside_window=True,
                payload={"action": "report_nudge", "sprint": sprint},
            )
        )
    return results


def _primary_nudge_text(sprint: str) -> str:
    return (
        f"Nabat · {sprint} بازبینی مدیر\n"
        "گزارش اصلی در کانال مدیریت منتشر شد. برای هر توسعه‌دهنده تصمیم بگیرید: "
        "accept <developer>، edit <task-id> <field> <value>، یا "
        "send-back <developer> <note>."
    )


def _nudge_primary_admins(
    vault: Path,
    sprint: str,
    *,
    now: datetime,
    context: Mapping[str, Any],
    env: Mapping[str, str] | None,
) -> list[str]:
    admins = rbac.admins(dict(env) if env is not None else None)
    if not admins:
        return []
    results = _nudge_admins(
        vault,
        sprint,
        now=now,
        deadline=calendar.deadline_end(now.date(), context["timezone"]),
        text=_primary_nudge_text(sprint),
        admins=admins,
        env=env,
    )
    warnings: list[str] = []
    for result in results:
        if result.get("status") == "failed":
            warnings.append(
                f"یادآور گزارش اصلی برای {result.get('recipient')} فرستاده نشد: "
                f"{result.get('error')}"
            )
    return warnings


# ── open ────────────────────────────────────────────────────────────────────


def proposal_ref(review_id: Any) -> str:
    return f"nabat-proposal/{review_id}"


def _post_proposal_notice(
    vault: Path,
    path: Path,
    batch: Mapping[str, Any],
    text: str,
    *,
    at: datetime,
    env: Mapping[str, str] | None,
    warnings: list[str],
) -> dict[str, Any]:
    """Post the proposal notice and record its id inside the batch lock.

    The clock that matters starts before this call: the task and the batch are
    already committed. A channel failure is a loud warning and never a silent
    success; a retry adopts the existing post by its ref instead of posting
    twice.
    """
    review_id = batch.get("review_id")
    report = batch.get("report") if isinstance(batch.get("report"), Mapping) else {}
    if report.get("message_id"):
        return dict(report)
    notice = {
        "message_id": None,
        "channel_id": None,
        "permalink": None,
        "posted_at": None,
        "post_error": None,
    }
    body = str(text).rstrip() + f"\n\nref: {proposal_ref(review_id)}"
    posted: Mapping[str, Any] | None = None
    if report.get("post_error"):
        try:
            transport = mattermost.transport_for(dict(env) if env is not None else None)
            posted = transport.find_channel_post(proposal_ref(review_id))
        except mattermost.MattermostUnavailable:
            posted = None
    if posted is None:
        try:
            transport = mattermost.transport_for(dict(env) if env is not None else None)
            posted = transport.send_report(body)
        except mattermost.MattermostUnavailable as exc:
            notice["post_error"] = str(exc)
            warnings.append(
                "ارسال پیشنهاد به کانال مدیریت ناموفق بود "
                f"({exc})؛ پیام‌های خصوصی ادمین‌ها هنوز تلاش می‌شوند"
            )
            _record_notice(path, review_id, notice)
            return notice
    notice.update(
        {
            "message_id": posted.get("id"),
            "channel_id": posted.get("channel_id"),
            "permalink": posted.get("permalink"),
            "posted_at": _iso(at),
        }
    )
    _record_notice(path, review_id, notice)
    return notice


def _record_notice(path: Path, review_id: Any, notice: Mapping[str, Any]) -> None:
    with locking.lock_for(path):
        record = load_review(path)
        if record is None:
            return
        for item in record.get("batches") or []:
            if isinstance(item, dict) and str(item.get("review_id")) == str(review_id):
                report = item.get("report") if isinstance(item.get("report"), dict) else {}
                report.update({key: notice.get(key) for key in (
                    "message_id",
                    "channel_id",
                    "permalink",
                    "posted_at",
                    "post_error",
                )})
                item["report"] = report
                break
        record["updated_at"] = model.now_iso()
        save_review(path, record)


def _paused_batch(batch: Mapping[str, Any]) -> bool:
    return bool(batch.get("paused")) or str(batch.get("state") or "") == "awaiting_consent"


def _notified_section(vault: Path, sprint: str, record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Who was told, when, and how: the channel post, then each private DM.

    It joins the review record with the notification ledger, so the section is
    evidence rather than a promise: a ``pending`` row names its real due slot, a
    ``failed`` row carries its last error, and a self-decision shows ``skipped``.
    """
    try:
        entries = notify.NotificationLedger(vault, sprint).load()
    except notify.NotificationError:
        entries = []
    decisions_by_review: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        if str(entry.get("kind")) != "review_decision":
            continue
        payload = entry.get("payload") if isinstance(entry.get("payload"), Mapping) else {}
        ids = [str(payload.get("review_id") or "")]
        ids.extend(str(item) for item in payload.get("review_ids") or [])
        row = {
            "recipient": entry.get("recipient"),
            "action": payload.get("action"),
            "task_id": payload.get("task_id"),
            "state": entry.get("state"),
            "due_at": entry.get("due_at"),
            "sent_at": entry.get("sent_at"),
            "message_id": entry.get("message_id"),
            "skip_reason": entry.get("skip_reason"),
            "attempts": entry.get("attempts"),
            "last_error": entry.get("last_error"),
        }
        for review_id in dict.fromkeys(item for item in ids if item):
            decisions_by_review.setdefault(review_id, []).append(dict(row))
    rows: list[dict[str, Any]] = []
    for batch in record.get("batches") or []:
        if not isinstance(batch, Mapping):
            continue
        review_id = str(batch.get("review_id"))
        adhoc = str(batch.get("kind")) == "adhoc"
        report = batch.get("report") if isinstance(batch.get("report"), Mapping) else {}
        admins = []
        if adhoc:
            for entry in entries:
                if entry.get("kind") != "adhoc_consent":
                    continue
                payload = entry.get("payload") if isinstance(entry.get("payload"), Mapping) else {}
                if str(payload.get("review_id") or "") != review_id:
                    continue
                admins.append(
                    {
                        "recipient": entry.get("recipient"),
                        "sequence": entry.get("sequence"),
                        "state": entry.get("state"),
                        "due_at": entry.get("due_at"),
                        "sent_at": entry.get("sent_at"),
                        "message_id": entry.get("message_id"),
                        "skip_reason": entry.get("skip_reason"),
                        "attempts": entry.get("attempts"),
                        "last_error": entry.get("last_error"),
                    }
                )
        admins.sort(key=lambda item: (str(item.get("recipient")), str(item.get("sequence"))))
        decisions = decisions_by_review.get(review_id, [])
        decisions.sort(key=lambda item: (str(item.get("recipient")), str(item.get("due_at"))))
        rows.append(
            {
                "review_id": review_id,
                "developer": batch.get("developer"),
                "state": batch.get("state"),
                "paused": _paused_batch(batch),
                "channel": {
                    "posted_at": report.get("posted_at") or report.get("sent_at"),
                    "message_id": report.get("message_id"),
                    "channel_id": report.get("channel_id"),
                    "permalink": report.get("permalink"),
                    "error": report.get("post_error"),
                }
                if adhoc
                else None,
                "admins": admins,
                "decisions": decisions,
            }
        )
    return rows


def _unsent_notices(vault: Path, sprint: str, *, now: datetime) -> list[dict[str, Any]]:
    """Decision notices still undelivered after the sweep, for the daily report."""
    try:
        entries = notify.NotificationLedger(vault, sprint).load()
    except notify.NotificationError:
        return []
    rows: list[dict[str, Any]] = []
    for entry in entries:
        if str(entry.get("kind")) != "review_decision":
            continue
        state = str(entry.get("state") or "")
        if state not in ("pending", "failed", "sending"):
            continue
        due = _parse_moment(entry.get("due_at"), now.tzinfo)
        overdue = due is None or due <= now
        if state != "failed" and not overdue:
            continue
        payload = entry.get("payload") if isinstance(entry.get("payload"), Mapping) else {}
        rows.append(
            {
                "key": entry.get("key"),
                "recipient": entry.get("recipient"),
                "action": payload.get("action"),
                "review_id": payload.get("review_id"),
                "state": state,
                "due_at": entry.get("due_at"),
                "attempts": entry.get("attempts"),
                "last_error": entry.get("last_error"),
            }
        )
    rows.sort(key=lambda item: (str(item.get("recipient")), str(item.get("due_at"))))
    return rows


def _proposal_rows(
    context: Mapping[str, Any],
    record: Mapping[str, Any],
    *,
    now: datetime,
) -> list[dict[str, Any]]:
    """One row per undecided proposal, for the daily report.

    ``escalated`` is true once one full working day passed without a decision;
    there is no artificial deadline, so ``close_date`` is the only terminal.
    """
    rows: list[dict[str, Any]] = []
    for batch in record.get("batches") or []:
        if not isinstance(batch, Mapping) or batch.get("decision") is not None:
            continue
        if str(batch.get("kind")) != "adhoc":
            continue
        report = batch.get("report") if isinstance(batch.get("report"), Mapping) else {}
        opened = _parse_moment(
            batch.get("opened_at") or report.get("posted_at") or report.get("sent_at"),
            context["timezone"],
        )
        elapsed = (
            calendar.working_days_elapsed(
                opened,
                now,
                workdays=context["workdays"],
                holidays=context["holidays"],
            )
            if opened is not None
            else 0
        )
        tasks = [item for item in batch.get("tasks") or [] if isinstance(item, Mapping)]
        hours = sum(
            float(item.get("hours") or 0)
            for item in tasks
            if isinstance(item.get("hours"), (int, float))
            and not isinstance(item.get("hours"), bool)
        )
        rows.append(
            {
                "review_id": batch.get("review_id"),
                "developer": batch.get("developer"),
                "kind": batch.get("kind"),
                "state": "awaiting_consent" if _paused_batch(batch) else "awaiting_decision",
                "task_ids": [str(item.get("id")) for item in tasks],
                "hours": round(hours, 2),
                "waiting_since": opened.replace(microsecond=0).isoformat()
                if opened is not None
                else None,
                "working_days": elapsed,
                "escalated": elapsed >= 1 and now.time() >= calendar.MORNING_SLOT,
                "close_date": context["end_date"].isoformat(),
            }
        )
    rows.sort(key=lambda item: (str(item.get("developer")), str(item.get("review_id"))))
    return rows


def _open_core(
    vault: Path,
    *,
    sprint: str,
    developer: str | None,
    now: datetime,
    send: bool,
    effective_dry_run: bool,
    context: Mapping[str, Any],
    env: Mapping[str, str] | None,
    actor: str,
) -> envelope.Envelope:
    sprint_name = str(context["name"])
    path = review_path(vault, sprint_name)
    record = load_review(path)
    exemptions = load_exemptions(vault, sprint_name)
    exempt = _exempt_developers(exemptions)
    drafts = load_drafts(vault, sprint_name)
    candidates = _candidate_developers(vault, sprint_name, drafts)
    if developer:
        target = rbac.normalize(developer)
        if not target:
            raise UsageError("--developer must not be empty", details={"developer": developer})
        candidates = [target]
    readiness = _evaluate(drafts, candidates, exempt=exempt)

    already = _developers_in_batches(record)
    primary_sent = bool(record and record.get("primary_report"))

    # A sent-back developer may open the next numbered round. A round-3
    # escalation stays blocked until an admin accepts, edits, or cancels.
    reopenable: set[str] = set()
    escalated: set[str] = set()
    for name in already:
        draft = drafts.get(name)
        review = draft.get("review") if isinstance(draft, Mapping) else None
        review = review if isinstance(review, Mapping) else {}
        if review.get("escalated"):
            escalated.add(name)
            continue
        latest = _latest_batch(record, name)
        if latest is not None and latest.get("decision") == "sent_back":
            reopenable.add(name)

    requested = rbac.normalize(developer) if developer else None
    if requested and requested in escalated:
        raise TaskError(
            language.failure(
                f"دور اصلاح `{requested}` به سقف "
                f"{review_engine.MAX_REFINEMENT_ROUNDS} دور رسیده است",
                "دسته را با `review accept`، `review edit` یا `review cancel-task` "
                "تعیین تکلیف کنید",
            ),
            code=ROUND_CAP_REACHED,
            details={
                "sprint": sprint_name,
                "developer": requested,
                "round": _latest_batch(record or {}, requested).get("round")
                if _latest_batch(record or {}, requested)
                else None,
                "reason": "round_cap",
            },
        )
    if requested and requested in already and requested not in reopenable:
        raise TaskError(
            language.failure(
                f"برای `{requested}` در این اسپرینت دسته بازبینی باز شده است",
                "دسته موجود را با `review status` ببینید یا پس از تصمیم دوباره تلاش کنید",
            ),
            code=ALREADY_REPORTED,
            details={
                "sprint": sprint_name,
                "developer": requested,
                "reason": "developer_already_in_batch",
            },
        )
    already_blocking = already - reopenable - escalated
    kind = "supplemental" if primary_sent else "primary"
    ready_with_tasks = [
        item
        for item in readiness
        if item.has_batch and item.developer not in already_blocking
    ]
    ready_no_tasks = [
        item
        for item in readiness
        if item.status == "no_tasks" and item.developer not in already_blocking
    ]
    exceptions = _exceptions(readiness)
    if primary_sent:
        # A developer already inside a decided batch is not a supplemental
        # exception; a sent-back or escalated developer still is.
        exceptions = [
            exception
            for exception in exceptions
            if str(exception.get("developer")) not in already_blocking
        ]
    pending_readiness = [
        item for item in readiness if item.developer not in already_blocking
    ]
    all_ready = all(
        item.status in ("ready", "no_tasks", "exempt") for item in pending_readiness
    )

    if developer and readiness and readiness[0].status == "exception":
        first = readiness[0]
        raise TaskError(
            language.failure(
                f"`{first.developer}` برای دسته تکمیلی آماده نیست: {first.detail}",
                "علت را برطرف کنید و دوباره `review open` را اجرا کنید",
            ),
            code=REVIEW_NOT_READY,
            details={
                "developer": first.developer,
                "kind": first.exception_kind,
                "detail": first.detail,
            },
        )

    send_at, send_mode = review_engine.send_moment(
        now,
        all_ready=all_ready,
        start_date=context["start_date"],
        timezone=context["timezone"],
        workdays=context["workdays"],
        holidays=context["holidays"],
    )

    base_data = {
        "sprint": sprint_name,
        "sprint_number": context["number"],
        "developers": [item.to_data() for item in readiness],
        "exceptions": exceptions,
        "kind": kind,
        "ready": [item.developer for item in ready_with_tasks],
        "no_tasks": [item.developer for item in ready_no_tasks],
        "fallback_at": _iso(
            review_engine.fallback_moment(
                context["start_date"],
                timezone=context["timezone"],
                workdays=context["workdays"],
                holidays=context["holidays"],
            )
        ),
        # #30 owns the notification ledger and DM recovery; the payload is
        # returned here so the exception DMs can be delivered without a second
        # readiness computation.
        "notifications": [
            {
                "audience": "admins",
                "channel": "dm",
                "kind": "review_exception",
                "developer": exception.get("developer"),
                "detail": exception.get("detail"),
                "recipients": rbac.admins(env),
            }
            for exception in exceptions
        ],
    }

    if send_at is None:
        raise TaskError(
            language.failure(
                "دروازه بازبینی هنوز منتظر است و مهلت جایگزین `T-1` نرسیده",
                "آماده‌شدن توسعه‌دهنده‌ها را بررسی کنید و دوباره تلاش کنید",
            ),
            code=REVIEW_NOT_READY,
            details={
                **base_data,
                "waiting": [
                    item.developer
                    for item in readiness
                    if item.status not in ("ready", "no_tasks", "exempt")
                ],
            },
        )

    if send_at > now:
        return envelope.ok(
            f"بازبینی مدیر برای {sprint_name} برای {_iso(send_at)} زمان‌بندی شد",
            data={
                **base_data,
                "status": "scheduled",
                "send_at": _iso(send_at),
                "send_mode": send_mode,
                "sent": False,
                "message_id": None,
            },
        )

    # A repeat call with no new ready developer retries a stored-but-unsent report.
    if primary_sent and not ready_with_tasks:
        primary = record.get("primary_report") if isinstance(record.get("primary_report"), Mapping) else {}
        if send and not primary.get("message_id"):
            text = _stored_report_text(record, "primary_report")
            if text:
                transport_status, posted, warnings = _post_and_record(
                    vault,
                    path,
                    record,
                    text,
                    env=env,
                    primary=True,
                    failure_note="گزارش ذخیره شد اما ارسال نشد",
                )
                if transport_status == "partial":
                    return envelope.ok(
                        f"بازبینی مدیر برای {sprint_name} ذخیره شد؛ ارسال به کانال مدیریت ناموفق بود",
                        data={**base_data, "status": "partial", "transport_status": "partial", "sent": False},
                        warnings=warnings,
                    )
                nudge_warnings = _nudge_primary_admins(
                    vault, sprint_name, now=now, context=context, env=env
                )
                warnings.extend(nudge_warnings)
                return envelope.ok(
                    f"بازبینی مدیر برای {sprint_name} منتشر شد",
                    data={
                        **base_data,
                        "status": "resent",
                        "transport_status": "sent",
                        "sent": True,
                        "message_id": posted.get("id"),
                        "permalink": posted.get("permalink"),
                        "review_path": str(path),
                    },
                    warnings=warnings,
                )
        raise TaskError(
            language.failure(
                "گزارش اصلی این اسپرینت قبلاً ثبت شده است",
                "برای توسعه‌دهنده‌ای که تازه آماده شده دسته تکمیلی را با "
                "`review open --developer <name>` باز کنید",
            ),
            code=ALREADY_REPORTED,
            details={**base_data, "existing": _record_data(path, record)},
        )

    # Work on copies: dry-run returns the plan without touching a single file.
    records = {name: copy.deepcopy(metadata) for name, metadata in drafts.items()}
    record = copy.deepcopy(record) if record else review_engine.new_record(
        sprint=sprint_name,
        sprint_number=context["number"],
        timezone=str(context["timezone_name"]),
        at=model.now_iso(),
    )
    record.setdefault("batches", [])
    record.setdefault("report_log", [])

    sent_at_iso = _iso(send_at)
    batches: list[dict[str, Any]] = []
    blocks: list[tuple[review_engine.Readiness, Mapping[str, Any] | None]] = []
    for item in readiness:
        if item.status == "no_tasks" and item.developer not in already_blocking:
            blocks.append((item, None))
            continue
        if not item.has_batch or item.developer in already_blocking:
            continue
        metadata = records.get(item.developer)
        if metadata is None:
            continue
        latest = _latest_batch(record or {}, item.developer)
        if latest is not None and latest.get("decision") == "sent_back":
            round_number = int(latest.get("round") or 1) + 1
        else:
            round_number = int((metadata.get("review") or {}).get("round") or 1)
        batch_kind = "primary" if kind == "primary" else "supplemental"
        batch = review_engine.build_batch(
            metadata,
            sprint=sprint_name,
            developer=item.developer,
            round_number=round_number,
            kind=batch_kind,
            tasks=item.tasks,
            sent_at=sent_at_iso,
        )
        review_engine.apply_open(metadata, batch, developer=item.developer, actor=actor)
        batches.append(batch)
        displayed = copy.copy(item)
        displayed.metadata = metadata
        displayed.tasks = list(item.tasks)
        blocks.append((displayed, batch))

    team_metrics = None
    pending_proposals = None
    if kind == "primary":
        try:
            metrics_view = metrics_engine.sprint_metrics(vault, sprint_name)
            team_metrics = metrics_view.get("team")
            pending_proposals = metrics_view.get("pending_proposals")
        except TaskError:
            # Metrics are a management surface, never a reason to block review.
            team_metrics = None
            pending_proposals = None

    if not batches and not ready_no_tasks:
        text = review_engine.render_notice(
            sprint=sprint_name,
            sprint_number=context["number"],
            start_date=context["start_date"],
            end_date=context["end_date"],
            method=context["method"],
            sent_at=send_at,
            exceptions=exceptions,
        )
    else:
        text = review_engine.render_report(
            sprint=sprint_name,
            sprint_number=context["number"],
            start_date=context["start_date"],
            end_date=context["end_date"],
            method=context["method"],
            sent_at=send_at,
            blocks=blocks,
            exceptions=exceptions,
            kind=kind,
            developer=developer,
            team_metrics=team_metrics,
            pending_proposals=pending_proposals,
        )
    body_sha = review_engine.digest_text(text)
    for batch in batches:
        batch["report"]["sent_at"] = sent_at_iso
        batch["report"]["body_sha256"] = body_sha

    if kind == "primary":
        review_id = f"{sprint_name}:primary"
    elif len(batches) == 1:
        review_id = str(batches[0].get("review_id"))
    else:
        review_id = f"{sprint_name}:supplemental"
    entry_kind = "primary_report" if kind == "primary" else "supplemental_report"

    planned = {
        "action": "open_review",
        "kind": kind,
        "path": str(path),
        "send_at": sent_at_iso,
        "send_mode": send_mode,
        "batches": [
            {"review_id": batch["review_id"], "developer": batch["developer"]}
            for batch in batches
        ],
        "exceptions": exceptions,
        "would_post": {"channel": mattermost.management_channel(env), "text": text},
    }
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: بازبینی مدیر از نوع {kind} برای {sprint_name} باز می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": [planned]},
            data={**base_data, "status": "planned", "send_at": sent_at_iso, "send_mode": send_mode},
        )

    if kind == "primary":
        record["primary_report"] = {
            "sent_at": sent_at_iso,
            "send_at": sent_at_iso,
            "message_id": None,
            "permalink": None,
            "channel_id": None,
            "body_sha256": body_sha,
            "exceptions": [
                {**exception, "notified_at": sent_at_iso} for exception in exceptions
            ],
        }
    record["batches"].extend(batches)
    record["report_log"].append(
        review_engine.report_log_entry(
            review_id=review_id, at=sent_at_iso, kind=entry_kind, text=text
        )
    )
    record["sprint"] = sprint_name
    record["sprint_number"] = context["number"]
    record["timezone"] = str(context["timezone_name"])
    record["updated_at"] = model.now_iso()

    with locking.lock_for(path):
        for batch in batches:
            name = str(batch.get("developer"))
            metadata = records.get(name)
            target = draft_commands.draft_path(vault, sprint_name, name)
            if metadata is not None and target.is_file():
                draft_commands.save_draft(target, metadata)
        save_review(path, record)

    warnings: list[str] = []
    transport_status = "not_sent"
    posted: dict[str, Any] | None = None
    if send:
        transport_status, posted, post_warnings = _post_and_record(
            vault,
            path,
            record,
            text,
            env=env,
            primary=(kind == "primary"),
            failure_note=(
                "سند بازبینی و دسته ذخیره شدند اما ارسال به کانال مدیریت ناموفق بود"
            ),
            batches=batches,
        )
        warnings.extend(post_warnings)
        if transport_status == "sent" and kind == "primary":
            warnings.extend(
                _nudge_primary_admins(
                    vault, sprint_name, now=now, context=context, env=env
                )
            )

    data = {
        **base_data,
        "status": "opened",
        "review_path": str(path),
        "send_at": sent_at_iso,
        "send_mode": send_mode,
        "sent": transport_status == "sent",
        "transport_status": transport_status,
        "message_id": (posted or {}).get("id"),
        "permalink": (posted or {}).get("permalink"),
        "batches": [_batch_data(batch) for batch in batches],
        "report": text,
        "report_text": text,
        "report_sha256": body_sha,
    }
    diagnostics.log(
        "review.opened",
        sprint=sprint_name,
        kind=kind,
        batches=len(batches),
        transport=transport_status,
    )
    message = (
        f"{sprint_name}: بازبینی مدیر از نوع {kind} برای "
        f"{len(batches)} توسعه‌دهنده با {len(exceptions)} استثنا باز شد"
    )
    if transport_status == "partial":
        message += "؛ گزارش ذخیره شده و ارسال دوباره تلاش می‌شود"
    return envelope.ok(message, data=data, warnings=warnings)


def _stored_report_text(record: Mapping[str, Any], kind: str) -> str | None:
    for entry in record.get("report_log") or []:
        if isinstance(entry, Mapping) and entry.get("kind") == kind:
            return str(entry.get("text") or "")
    return None


def _record_message(
    record: dict[str, Any],
    posted: Mapping[str, Any],
    *,
    primary: bool,
    batches: Sequence[dict[str, Any]] = (),
) -> None:
    if primary:
        report = record.get("primary_report") if isinstance(record.get("primary_report"), dict) else {}
        report.update(
            {
                "message_id": posted.get("id"),
                "permalink": posted.get("permalink"),
                "channel_id": posted.get("channel_id"),
            }
        )
        record["primary_report"] = report
    for batch in batches or record.get("batches") or []:
        if not isinstance(batch, dict):
            continue
        report = batch.get("report") if isinstance(batch.get("report"), dict) else {}
        report.update(
            {
                "message_id": posted.get("id"),
                "permalink": posted.get("permalink"),
                "channel_id": posted.get("channel_id"),
            }
        )
        batch["report"] = report


def open_review(
    vault: Path,
    *,
    sprint: str,
    actor: str,
    developer: str | None = None,
    now_value: str | None = None,
    send: bool = True,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
    kind: str = "primary",
) -> envelope.Envelope:
    if kind not in ("primary", "adhoc"):
        raise UsageError(
            "--kind must be primary or adhoc",
            details={"kind": kind, "accepted": ["primary", "adhoc"]},
        )
    actor_name = rbac.require_admin(actor, env)
    _state, effective_dry_run = feature.gate(vault, dry_run)
    if kind == "adhoc":
        if not developer:
            raise UsageError(
                "--kind adhoc needs --developer: an ad-hoc batch is per developer",
                details={"kind": kind},
            )
        return open_adhoc(
            vault,
            sprint=sprint,
            actor=actor_name,
            developer=developer,
            now_value=now_value,
            send=send,
            dry_run=dry_run,
            config_path=config_path,
            env=env,
            require_admin=False,
        )
    context = sprint_context(vault, sprint, config_path=config_path)
    moment = parse_now(now_value, context["timezone"])
    return _open_core(
        vault,
        sprint=str(context["name"]),
        developer=developer,
        now=moment,
        send=send,
        effective_dry_run=effective_dry_run,
        context=context,
        env=env,
        actor=actor_name,
    )


# ── ad-hoc review ───────────────────────────────────────────────────────────


def _self_consent_roles(
    admin: str, *, developer: str, tasks: Sequence[Mapping[str, Any]]
) -> list[str]:
    """The ways one admin is also the subject of a batch (D2).

    Own work is developer or assignee. Being the creator alone no longer
    excludes or marks a decision: an admin who assigned a task to someone else
    approves it like any other admin.
    """
    roles: list[str] = []
    if admin and admin == rbac.normalize(developer):
        roles.append("developer")
    for task in tasks:
        if not isinstance(task, Mapping):
            continue
        if admin and admin == rbac.normalize(task.get("assignee")) and "assignee" not in roles:
            roles.append("assignee")
    return roles


def _batch_task_rows(
    metadata: Mapping[str, Any], batch: Mapping[str, Any]
) -> list[Mapping[str, Any]]:
    wanted = {
        str(item.get("id"))
        for item in batch.get("tasks") or []
        if isinstance(item, Mapping)
    }
    return [
        task
        for task in metadata.get("tasks") or []
        if isinstance(task, Mapping) and str(task.get("id")) in wanted
    ]


def _next_round(
    record: Mapping[str, Any], developer: str, *, review_round: int | None
) -> int:
    """The next consent-cycle number: no id is ever reused for a developer."""
    rounds = [
        int(batch.get("round") or 0)
        for batch in record.get("batches") or []
        if isinstance(batch, Mapping) and str(batch.get("developer")) == developer
    ]
    if rounds:
        return max(rounds) + 1
    return max(1, int(review_round or 1))


def _next_refinement(metadata: Mapping[str, Any]) -> int:
    """One send-back consumes one refinement round (three per sprint)."""
    review = metadata.get("review") if isinstance(metadata.get("review"), Mapping) else {}
    return int(review.get("refinement_rounds") or 0) + 1


def _escalates(batch: Mapping[str, Any], refinement_rounds: int) -> bool:
    """D8: the round-3 send-back escalates. D10: an ad-hoc fourth does."""
    if str(batch.get("kind") or "primary") == "adhoc":
        return refinement_rounds > review_engine.MAX_REFINEMENT_ROUNDS
    return refinement_rounds >= review_engine.MAX_REFINEMENT_ROUNDS


def _adhoc_selection(
    metadata: Mapping[str, Any], task_ids: Sequence[str] | None
) -> list[Mapping[str, Any]]:
    wanted = {str(item) for item in task_ids or []}
    selected = [
        task
        for task in metadata.get("tasks") or []
        if isinstance(task, Mapping)
        and task.get("state") != "cancelled"
        and (not wanted or str(task.get("id")) in wanted)
        and (wanted or task.get("state") == "ready")
    ]
    selected.sort(key=plan_engine._suffix)
    return selected


def _open_batch_for(record: Mapping[str, Any] | None, developer: str) -> Mapping[str, Any] | None:
    for batch in (record or {}).get("batches") or []:
        if (
            isinstance(batch, Mapping)
            and str(batch.get("developer")) == developer
            and batch.get("decision") is None
        ):
            return batch
    return None


def _adhoc_guard(
    metadata: Mapping[str, Any],
    record: Mapping[str, Any] | None,
    *,
    developer: str,
) -> None:
    """Refuse a batch the developer cannot open; one open batch is no refusal.

    Each mid-sprint proposal opens its own batch holding only its task. The
    kind-agnostic "a batch is already open" guard no longer applies on this
    path: `review accept-all` clears a queue in one action. The refinement cap
    still refuses.
    """
    review = metadata.get("review") if isinstance(metadata.get("review"), Mapping) else {}
    if review.get("escalated"):
        raise TaskError(
            language.failure(
                f"دسته `{developer}` در سقف دور اصلاح ارجاع شده است",
                "با `review accept`، `review edit` یا `review cancel-task` "
                "تصمیم نهایی را بگیرید",
            ),
            code=ROUND_CAP_REACHED,
            details={"developer": developer, "reason": "round_cap"},
        )


def _adhoc_gate(
    metadata: Mapping[str, Any],
    selected: Sequence[Mapping[str, Any]],
    *,
    developer: str,
    allow_paused: bool = False,
) -> list[str]:
    """Validate the gate and return the overload reasons to pause on."""
    if not selected:
        raise TaskError(
            language.failure(
                f"`{developer}` تسک آماده‌ای برای بازبینی موردی ندارد",
                "تسک را با `task edit` آماده کنید و دوباره تلاش کنید",
            ),
            code=REVIEW_NOT_READY,
            details={"developer": developer, "reason": "no_tasks"},
        )
    for task in selected:
        if task.get("state") != "ready":
            raise TaskError(
                language.failure(
                    f"تسک `{task.get('id')}` در وضعیت `{task.get('state')}` است و فقط "
                    "تسک آماده وارد بازبینی موردی می‌شود",
                    "تسک را آماده کنید و دوباره تلاش کنید",
                ),
                code=REVIEW_NOT_READY,
                details={
                    "developer": developer,
                    "task_id": task.get("id"),
                    "state": task.get("state"),
                },
            )
        missing = intake.missing_fields(task, developer)
        if missing:
            raise TaskError(
                language.failure(
                    f"تسک `{task.get('id')}` هنوز این فیلدها را ندارد: "
                    + ", ".join(f"`{name}`" for name in missing),
                    "فیلدها را با `task edit` کامل کنید",
                ),
                code="TASK_INCOMPLETE",
                details={"task_id": task.get("id"), "missing_fields": missing},
            )
        reasons = dedup.blocking_reasons(task)
        if reasons:
            raise TaskError(
                language.failure(
                    f"تسک `{task.get('id')}` تکراری‌زدایی حل‌نشده دارد ("
                    + ", ".join(f"`{reason}`" for reason in reasons)
                    + ")",
                    "تصمیم تکراری‌زدایی را با `dedup decide` بگیرید",
                ),
                code="DEDUP_REQUIRED",
                details={"task_id": task.get("id"), "reasons": reasons},
            )
    # The overload question is about the whole plan, not only this batch: a
    # 4h proposal can push a 54h plan past a 54h capacity.
    gate = plan_engine.review_gate(metadata)
    if plan_engine.GATE_ZERO_CAPACITY in gate.reasons:
        raise TaskError(
            language.failure(
                "ظرفیت اسپرینت صفر است و کار موردی قابل بازبینی نیست",
                "ظرفیت را اصلاح کنید یا تسک را لغو کنید",
            ),
            code="REVIEW_BLOCKED",
            details={"developer": developer, "reasons": gate.reasons, "gate": gate.to_dict()},
        )
    overload = [
        reason
        for reason in gate.reasons
        if reason
        in (
            plan_engine.GATE_OVERLOAD_UNCONSENTED,
            plan_engine.GATE_CONSENT_STALE,
        )
    ]
    if overload and not allow_paused:
        raise TaskError(
            language.failure(
                "کار موردی از ظرفیت اسپرینت بیشتر است",
                "با `consent overload` اضافه‌بار را تأیید کنید یا ساعت‌ها را کم کنید",
            ),
            code=OVERLOAD_CONSENT_REQUIRED,
            details={"developer": developer, "reasons": gate.reasons, "gate": gate.to_dict()},
        )
    capacity_reasons = [
        reason
        for reason in gate.reasons
        if reason
        in (
            plan_engine.GATE_CAPACITY_PENDING,
            plan_engine.GATE_CAPACITY_STALE,
            plan_engine.GATE_CAPACITY_UNCOMPUTED,
        )
    ]
    if capacity_reasons:
        raise TaskError(
            language.failure(
                "ظرفیت برنامه موردی محاسبه نشده است",
                "با `capacity compute` آن را محاسبه کنید و دوباره تلاش کنید",
            ),
            code="STALE_CAPACITY",
            details={"developer": developer, "reasons": gate.reasons, "gate": gate.to_dict()},
        )
    other = [
        reason for reason in gate.reasons if reason not in overload + capacity_reasons
    ]
    if other:
        raise TaskError(
            language.failure(
                "دروازه بازبینی موردی مسدود است: " + ", ".join(other),
                "علت‌های فهرست‌شده را برطرف کنید و دوباره تلاش کنید",
            ),
            code="REVIEW_BLOCKED",
            details={"developer": developer, "reasons": gate.reasons, "gate": gate.to_dict()},
        )
    return overload


def _build_adhoc(
    context: Mapping[str, Any],
    metadata: Mapping[str, Any],
    record: Mapping[str, Any],
    *,
    developer: str,
    selected: Sequence[Mapping[str, Any]],
    at: str,
) -> tuple[dict[str, Any], str]:
    review = metadata.get("review") if isinstance(metadata.get("review"), Mapping) else {}
    round_number = _next_round(
        record,
        developer,
        review_round=review.get("round") if isinstance(review.get("round"), int) else 1,
    )
    batch = review_engine.build_batch(
        metadata,
        sprint=str(context["name"]),
        developer=developer,
        round_number=round_number,
        kind="adhoc",
        tasks=selected,
        sent_at=at,
    )
    readiness = review_engine.Readiness(
        developer=developer,
        status="ready",
        detail=f"{len(selected)} تسک موردی آماده",
        tasks=list(selected),
        metadata=metadata,
    )
    text = review_engine.render_report(
        sprint=str(context["name"]),
        sprint_number=context.get("number"),
        start_date=context["start_date"],
        end_date=context["end_date"],
        method=str(context["method"]),
        sent_at=datetime.fromisoformat(at),
        blocks=[(readiness, batch)],
        exceptions=[],
        kind="adhoc",
        developer=developer,
    )
    return batch, text


def _persian_hours(value: Any) -> str:
    """Team copy spells hours in Persian: «8 ساعت» with Latin digits (D7)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "—"
    number = float(value)
    label = f"{int(number)}" if number.is_integer() else f"{number:g}"
    return f"{label} ساعت"


def _adhoc_dm_text(
    sprint: str,
    developer: str,
    batch: Mapping[str, Any],
    *,
    paused: bool = False,
) -> str:
    lines = [
        f"Nabat · {sprint} بازبینی موردی",
        f"{developer} در میانه اسپرینت فعال کار اضافه کرد:",
    ]
    for item in batch.get("tasks") or []:
        lines.append(f"- {item.get('id')} · {_persian_hours(item.get('hours'))}")
    if paused:
        lines.append(
            f"این پیشنهاد تا تأیید اضافه‌بار {developer} تصمیم‌پذیر نیست؛ "
            f"{developer} با `consent overload` آن را تأیید می‌کند و پس از آن "
            "پیام «آماده تصمیم» می‌آید. تا آن زمان تصمیمی لازم نیست."
        )
    else:
        lines.append(
            "به‌صورت خصوصی تصمیم بگیرید: `review accept --developer "
            f"{developer}` | `review edit` | `review send-back` | `review cancel-task`. "
            "هرگز در کانال تیم منتشر نمی‌شود."
        )
    return "\n".join(lines)


def _adhoc_channel_text(
    sprint: str, developer: str, batch: Mapping[str, Any], *, paused: bool = False
) -> str:
    """The management post that starts the latency clock."""
    lines = [f"Nabat · {sprint} پیشنهاد میان‌اسپرینت · {developer}"]
    for item in batch.get("tasks") or []:
        lines.append(f"- {item.get('id')} · {_persian_hours(item.get('hours'))}")
    if paused:
        lines.append(
            f"در انتظار تأیید اضافه‌بار {developer}؛ پس از `consent overload` "
            "دسته باز می‌شود و تصمیم مدیر لازم است."
        )
    else:
        lines.append("منتظر تصمیم مدیر. تصمیم در پیام خصوصی است، نه در کانال تیم.")
    return "\n".join(lines)


def _hours_text(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "—"
    number = float(value)
    return f"{int(number)}h" if number.is_integer() else f"{number}h"


def open_adhoc(
    vault: Path,
    *,
    sprint: str,
    actor: str,
    developer: str,
    task_ids: Sequence[str] | None = None,
    now_value: str | None = None,
    send: bool = True,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
    require_admin: bool = True,
    preview: Mapping[str, Any] | None = None,
    allow_paused: bool = False,
) -> envelope.Envelope:
    """Open one developer's ad-hoc proposal batch and post its notice.

    Reused by ``adhoc request`` (the developer creates the task and the batch in
    one step) and by ``review open --kind adhoc`` (an admin opens it later). It
    never approves: the manager's ``review accept`` is the consent, and the
    batch carries only its own tasks, capacity snapshot hash, and task hashes.

    ``allow_paused`` is the proposal path: over capacity, the batch is still
    created so both notices go out, but it is marked ``awaiting_consent`` and
    cannot be decided until the developer runs ``consent overload``.
    """
    actor_name = (
        rbac.require_admin(actor, env)
        if require_admin
        else (rbac.normalize(actor) or "")
    )
    if not actor_name:
        raise UsageError("--actor must not be empty", details={"actor": actor})
    developer_name = rbac.normalize(developer)
    if not developer_name:
        raise UsageError("--developer must not be empty", details={"developer": developer})
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    sprint_name = str(context["name"])
    if str(context.get("status") or "").lower() in ("completed", "closed"):
        raise TaskError(
            language.failure(
                f"اسپرینت `{sprint_name}` در وضعیت `{context.get('status')}` است و "
                "بازبینی موردی برای آن باز نمی‌شود",
                "برای اسپرینت جاری یا برنامه‌ریزی‌شده درخواست بدهید",
            ),
            code="ADHOC_NOT_OPEN",
            details={
                "sprint": sprint_name,
                "developer": developer_name,
                "reason": "sprint_completed",
            },
        )
    moment = parse_now(now_value, context["timezone"])
    at = _iso(moment)
    path = review_path(vault, sprint_name)
    draft_file = draft_commands.draft_path(vault, sprint_name, developer_name)
    deadline = calendar.deadline_end(context["end_date"], context["timezone"])

    def prepare(
        metadata: Mapping[str, Any], record: Mapping[str, Any]
    ) -> tuple[dict[str, Any], str, list[str]]:
        selected = _adhoc_selection(metadata, task_ids)
        _adhoc_guard(metadata, record, developer=developer_name)
        overload = _adhoc_gate(
            metadata, selected, developer=developer_name, allow_paused=allow_paused
        )
        batch, text = _build_adhoc(
            context, metadata, record, developer=developer_name, selected=selected, at=at
        )
        body_sha = review_engine.digest_text(text)
        batch["report"]["sent_at"] = at
        batch["report"]["body_sha256"] = body_sha
        batch["opened_at"] = at
        if overload:
            batch["paused"] = True
            batch["state"] = "awaiting_consent"
            batch["paused_reasons"] = list(overload)
        return batch, text, list(overload)

    if preview is not None:
        metadata = copy.deepcopy(dict(preview))
    else:
        metadata, _body = draft_commands.load_draft(draft_file)
    record = load_review(path) or review_engine.new_record(
        sprint=sprint_name,
        sprint_number=context["number"],
        timezone=str(context["timezone_name"]),
        at=model.now_iso(),
    )
    record = copy.deepcopy(record)
    record.setdefault("batches", [])
    record.setdefault("report_log", [])

    batch, text, overload = prepare(metadata, record)
    paused = bool(overload)
    recipients = rbac.admins(dict(env) if env is not None else None)
    planned = {
        "action": "open_adhoc_review",
        "path": str(draft_file),
        "review_path": str(path),
        "review_id": batch["review_id"],
        "developer": developer_name,
        "task_ids": [item.get("id") for item in batch.get("tasks") or []],
        "paused": paused,
        "would_post": _adhoc_channel_text(
            sprint_name, developer_name, batch, paused=paused
        ),
        "would_dm": {
            "recipients": recipients,
            "text": _adhoc_dm_text(
                sprint_name, developer_name, batch, paused=paused
            ),
        },
    }
    base_data = {
        "sprint": sprint_name,
        "sprint_number": context["number"],
        "kind": "adhoc",
        "developer": developer_name,
        "batch": _batch_data(batch),
        "task_ids": planned["task_ids"],
        "report": text,
        "report_text": text,
        "report_sha256": batch["report"]["body_sha256"],
        "paused": paused,
    }
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: بازبینی موردی برای {developer_name} · {sprint_name} باز می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": [planned]},
            data={**base_data, "status": "planned", "sent": False},
        )

    with locking.lock_for(path):
        record = load_review(path) or review_engine.new_record(
            sprint=sprint_name,
            sprint_number=context["number"],
            timezone=str(context["timezone_name"]),
            at=model.now_iso(),
        )
        record.setdefault("batches", [])
        record.setdefault("report_log", [])
        if preview is None:
            metadata, _body = draft_commands.load_draft(draft_file)
        else:
            metadata = copy.deepcopy(dict(preview))
        batch, text, overload = prepare(metadata, record)
        paused = bool(overload)
        review_engine.apply_open(metadata, batch, developer=developer_name, actor=actor_name)
        # The ad-hoc batch freezes only its own task, but the overload consent
        # is about the whole plan. The Draft's review record must bind to the
        # same plan version the consent uses, or a valid consent reads as stale.
        plan_review = metadata.get("review") if isinstance(metadata.get("review"), dict) else {}
        plan_review["plan_version"] = plan_engine.review_gate(metadata).plan_version
        metadata["review"] = plan_review
        report = model.validate_draft(metadata)
        if not report.valid:
            raise TaskError(
                _invalid_draft("بازبینی موردی"),
                code="DRAFT_INVALID",
                details={"path": str(draft_file), **report.to_data()},
            )
        draft_commands.save_draft(draft_file, metadata)
        record["batches"].append(batch)
        record["report_log"].append(
            review_engine.report_log_entry(
                review_id=str(batch.get("review_id")),
                at=at,
                kind="adhoc_report",
                text=text,
            )
        )
        record["sprint"] = sprint_name
        record["sprint_number"] = context["number"]
        record["timezone"] = str(context["timezone_name"])
        record["updated_at"] = model.now_iso()
        save_review(path, record)

    warnings: list[str] = []
    # The notice comes first: a channel failure is a warning, never a silent
    # success, and the admin DMs are still attempted.
    notice = _post_proposal_notice(
        vault,
        path,
        batch,
        _adhoc_channel_text(sprint_name, developer_name, batch, paused=paused)
        + "\n\n"
        + text,
        at=moment,
        env=env,
        warnings=warnings,
    ) if send else {
        "message_id": None,
        "channel_id": None,
        "permalink": None,
        "posted_at": None,
        "post_error": None,
    }

    mapping = draft_commands.load_team_mapping(vault)
    dm_text = _adhoc_dm_text(sprint_name, developer_name, batch, paused=paused)
    delivery: dict[str, dict[str, Any]] = {}
    transport_status = "not_sent"
    if send and recipients:
        transport = mattermost.transport_for(dict(env) if env is not None else None)
        counts = {"sent": 0, "queued": 0, "failed": 0, "skipped": 0}
        sole_admin = len(recipients) == 1
        for admin in recipients:
            if admin == developer_name and not sole_admin:
                notify.skip_notice(
                    vault,
                    sprint=sprint_name,
                    recipient=admin,
                    kind="adhoc_consent",
                    body=dm_text,
                    now=moment,
                    deadline=deadline,
                    sequence=f"first:{batch.get('review_id')}",
                    reason="developer",
                    payload={
                        "action": "adhoc_consent",
                        "developer": developer_name,
                        "review_id": batch.get("review_id"),
                        "paused": paused,
                    },
                )
                delivery[admin] = {"status": "skipped", "reason": "developer"}
                counts["skipped"] += 1
                continue
            result = notify.deliver_dm(
                vault,
                sprint=sprint_name,
                recipient=admin,
                kind="adhoc_consent",
                body=dm_text,
                now=moment,
                deadline=deadline,
                transport=transport,
                window=calendar.preferred_window(mapping.get(admin)),
                defer_outside_window=True,
                sequence=f"first:{batch.get('review_id')}",
                workdays=context["workdays"],
                holidays=context["holidays"],
                payload={
                    "action": "adhoc_consent",
                    "developer": developer_name,
                    "review_id": batch.get("review_id"),
                    "paused": paused,
                },
            )
            status = str(result.get("status"))
            if status in ("sent", "recovered", "already_sent"):
                counts["sent"] += 1
                delivery[admin] = {
                    "status": "sent",
                    "message_id": (result.get("entry") or {}).get("message_id"),
                }
            elif status == "queued":
                counts["queued"] += 1
                delivery[admin] = {
                    "status": "queued",
                    "due_at": result.get("due_at"),
                    "key": result.get("key"),
                }
            elif status == "in_flight":
                counts["sent"] += 1
                delivery[admin] = {"status": "sent", "message_id": None}
            else:
                counts["failed"] += 1
                delivery[admin] = {"status": "failed", "error": result.get("error")}
                warnings.append(
                    f"پیام خصوصی پیشنهاد موردی برای {admin} فرستاده نشد: "
                    f"{result.get('error')}"
                )
        if counts["sent"] and not counts["failed"] and not counts["queued"]:
            transport_status = "sent"
        elif counts["sent"] and counts["failed"]:
            transport_status = "partial"
        elif counts["failed"] and not counts["sent"] and not counts["queued"]:
            transport_status = "failed"
        elif counts["queued"] or counts["failed"]:
            transport_status = "queued" if not counts["sent"] else "partial"
        else:
            transport_status = "skipped"

    diagnostics.log(
        "review.adhoc_opened",
        sprint=sprint_name,
        developer=developer_name,
        review_id=batch.get("review_id"),
        tasks=len(planned["task_ids"]),
        transport=transport_status,
        paused=paused,
    )
    data = {
        **base_data,
        "status": "opened",
        "review_path": str(path),
        "send_at": at,
        "sent": transport_status in ("sent", "partial", "queued"),
        "transport_status": transport_status,
        "message_id": notice.get("message_id"),
        "permalink": notice.get("permalink"),
        "notice": dict(notice),
        "delivery": delivery,
        "batch": _batch_data(batch),
        "review": _batch_data(batch),
    }
    if paused:
        message = (
            f"{sprint_name}: پیشنهاد میان‌اسپرینت {developer_name} با "
            f"{len(planned['task_ids'])} تسک ثبت شد؛ در انتظار تأیید اضافه‌بار توسعه‌دهنده"
        )
    else:
        message = (
            f"{sprint_name}: بازبینی موردی برای {developer_name} با "
            f"{len(planned['task_ids'])} تسک باز شد"
        )
    return envelope.ok(message, data=data, warnings=warnings)


# ── accept ──────────────────────────────────────────────────────────────────


def _find_paused_batches(
    record: Mapping[str, Any], developer: str
) -> list[Mapping[str, Any]]:
    return [
        batch
        for batch in record.get("batches") or []
        if isinstance(batch, Mapping)
        and str(batch.get("developer")) == developer
        and batch.get("decision") is None
        and _paused_batch(batch)
    ]


def open_consented(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """Open every overload-gated proposal whose consent just landed.

    Called by ``consent overload``. The manual ``review open`` step is gone: the
    batch becomes decidable, a short "ready to decide" line goes to the
    management channel, and each admin gets the matching private DM through the
    ledger (immediate inside the window, queued outside it).
    """
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    sprint_name = str(context["name"])
    developer_name = rbac.normalize(developer)
    path = review_path(vault, sprint_name)
    draft_file = draft_commands.draft_path(vault, sprint_name, developer_name)
    moment = parse_now(now_value, context["timezone"])
    at = _iso(moment)
    record = load_review(path)
    if record is None:
        return envelope.ok(
            f"{sprint_name}: پیشنهاد منتظر تأیید اضافه‌باری برای {developer_name} نیست",
            data={"sprint": sprint_name, "developer": developer_name, "batches": []},
        )
    paused = _find_paused_batches(record, developer_name)
    if not paused:
        return envelope.ok(
            f"{sprint_name}: پیشنهاد منتظری برای {developer_name} باز نشد",
            data={"sprint": sprint_name, "developer": developer_name, "batches": []},
        )
    metadata, _body = draft_commands.load_draft(draft_file)
    opened: list[dict[str, Any]] = []
    for batch in paused:
        live = _live_batch_tasks(metadata, batch)
        if _overload_reasons(metadata, None):
            # Consent is not bound to the current plan version: the pause stays.
            continue
        opened.append(
            {
                "review_id": batch.get("review_id"),
                "task_ids": [
                    item.get("id") for item in batch.get("tasks") or []
                ],
                "path": str(draft_file),
            }
        )
    data = {
        "sprint": sprint_name,
        "developer": developer_name,
        "batches": opened,
        "paused": not opened,
    }
    if not opened:
        return envelope.ok(
            f"{sprint_name}: تأیید اضافه‌بار به نسخه فعلی برنامه گره نخورد؛ پیشنهاد "
            f"{developer_name} بسته ماند",
            data=data,
        )
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: {len(opened)} پیشنهاد {developer_name} برای تصمیم باز می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": opened},
            data={**data, "dry_run": True},
        )

    with locking.lock_for(path):
        record = load_review(path) or {}
        for item in opened:
            target = _record_batch(record, item["review_id"])
            if target is None:
                continue
            target["paused"] = False
            target["paused_reasons"] = []
            target["state"] = "open"
            target["opened_at"] = at
            record.setdefault("report_log", []).append(
                review_engine.report_log_entry(
                    review_id=str(item["review_id"]),
                    at=at,
                    kind="adhoc_ready",
                    text=f"تأیید اضافه‌بار {developer_name} ثبت شد",
                )
            )
        record["updated_at"] = model.now_iso()
        save_review(path, record)

    warnings: list[str] = []
    if record:
        for item in opened:
            target = _record_batch(record, item["review_id"])
            if target is None:
                continue
            _post_ready_notice(
                vault,
                path,
                target,
                (
                    f"Nabat · {sprint_name} پیشنهاد میان‌اسپرینت · {developer_name}\n"
                    "تأیید اضافه‌بار ثبت شد؛ پیشنهاد آماده تصمیم است. "
                    "تصمیم در پیام خصوصی است، نه در کانال تیم."
                ),
                at=moment,
                env=env,
                warnings=warnings,
            )
        mapping = draft_commands.load_team_mapping(vault)
        dm_text = (
            f"Nabat · {sprint_name} بازبینی موردی\n"
            f"{developer_name} تأیید اضافه‌بار را ثبت کرد؛ پیشنهاد آماده تصمیم است. "
            "هرچه زودتر تصمیم بگیرید تا تسک پیش از پایان اسپرینت در Jira نوشته شود."
        )
        recipients = rbac.admins(dict(env) if env is not None else None)
        sole_admin = len(recipients) == 1
        if recipients:
            transport = mattermost.transport_for(dict(env) if env is not None else None)
            deadline = calendar.deadline_end(context["end_date"], context["timezone"])
            for admin in recipients:
                if admin == developer_name and not sole_admin:
                    notify.skip_notice(
                        vault,
                        sprint=sprint_name,
                        recipient=admin,
                        kind="adhoc_consent",
                        body=dm_text,
                        now=moment,
                        deadline=deadline,
                        sequence=f"ready:{opened[0].get('review_id')}",
                        reason="developer",
                        payload={"action": "adhoc_consent", "developer": developer_name},
                    )
                    continue
                result = notify.deliver_dm(
                    vault,
                    sprint=sprint_name,
                    recipient=admin,
                    kind="adhoc_consent",
                    body=dm_text,
                    now=moment,
                    deadline=deadline,
                    transport=transport,
                    window=calendar.preferred_window(mapping.get(admin)),
                    defer_outside_window=True,
                    sequence=(
                        f"ready:{opened[0].get('review_id')}"
                        if len(opened) == 1
                        else "ready"
                    ),
                    workdays=context["workdays"],
                    holidays=context["holidays"],
                    payload={
                        "action": "adhoc_consent",
                        "developer": developer_name,
                        **(
                            {"review_id": opened[0].get("review_id")}
                            if len(opened) == 1
                            else {}
                        ),
                    },
                )
                if result.get("status") == "failed":
                    warnings.append(
                        f"پیام «آماده تصمیم» برای {admin} فرستاده نشد: "
                        f"{result.get('error')}"
                    )
    diagnostics.log(
        "review.adhoc_ready",
        sprint=sprint_name,
        developer=developer_name,
        batches=len(opened),
    )
    return envelope.ok(
        f"{sprint_name}: {len(opened)} پیشنهاد {developer_name} آماده تصمیم شد",
        data={**data, "status": "opened"},
        warnings=warnings,
    )


def _post_ready_notice(
    vault: Path,
    path: Path,
    batch: Mapping[str, Any],
    text: str,
    *,
    at: datetime,
    env: Mapping[str, str] | None,
    warnings: list[str],
) -> dict[str, Any]:
    review_id = batch.get("review_id")
    report = batch.get("ready_notice") if isinstance(batch.get("ready_notice"), Mapping) else {}
    if report.get("message_id"):
        return dict(report)
    notice = {
        "message_id": None,
        "channel_id": None,
        "permalink": None,
        "posted_at": None,
        "post_error": None,
    }
    try:
        transport = mattermost.transport_for(dict(env) if env is not None else None)
        posted = transport.send_report(
            str(text).rstrip() + f"\n\nref: nabat-proposal-ready/{review_id}"
        )
    except mattermost.MattermostUnavailable as exc:
        warnings.append(
            f"ارسال پیام «آماده تصمیم» به کانال مدیریت ناموفق بود ({exc})؛ "
            "پیام‌های خصوصی ادمین‌ها هنوز تلاش می‌شوند"
        )
        notice["post_error"] = str(exc)
        return notice
    notice.update(
        {
            "message_id": posted.get("id"),
            "channel_id": posted.get("channel_id"),
            "permalink": posted.get("permalink"),
            "posted_at": _iso(at),
        }
    )
    with locking.lock_for(path):
        fresh = load_review(path)
        target = _record_batch(fresh, review_id) if fresh is not None else None
        if target is not None:
            target["ready_notice"] = dict(notice)
            fresh["updated_at"] = model.now_iso()
            save_review(path, fresh)
    return notice


def _open_batch(record: Mapping[str, Any], developer: str) -> tuple[Mapping[str, Any], str | None]:
    found: Mapping[str, Any] | None = None
    for batch in record.get("batches") or []:
        if not isinstance(batch, Mapping) or str(batch.get("developer")) != developer:
            continue
        if batch.get("decision") is None:
            found = batch
    if found is not None:
        return found, None
    for batch in record.get("batches") or []:
        if isinstance(batch, Mapping) and str(batch.get("developer")) == developer:
            return {}, str(batch.get("decision") or "decided")
    return {}, "missing"


def _record_batch(record: Mapping[str, Any], review_id: Any) -> dict[str, Any] | None:
    for item in record.get("batches") or []:
        if isinstance(item, dict) and str(item.get("review_id")) == str(review_id):
            return item
    return None


def _latest_batch(record: Mapping[str, Any], developer: str) -> Mapping[str, Any] | None:
    found: Mapping[str, Any] | None = None
    for item in record.get("batches") or []:
        if isinstance(item, Mapping) and str(item.get("developer")) == developer:
            found = item
    return found


def _find_open_batch_for_task(
    record: Mapping[str, Any], task_id: str
) -> tuple[Mapping[str, Any], str | None]:
    """The open (or escalated) batch that holds one task, or the winner."""
    for batch in record.get("batches") or []:
        if not isinstance(batch, Mapping):
            continue
        ids = {
            str(item.get("id"))
            for item in batch.get("tasks") or []
            if isinstance(item, Mapping)
        }
        if task_id not in ids:
            continue
        if batch.get("decision") is None:
            return batch, None
        return {}, str(batch.get("decision") or "decided")
    return {}, "missing"


def _live_batch_tasks(
    metadata: Mapping[str, Any], batch: Mapping[str, Any]
) -> list[Mapping[str, Any]]:
    return [
        task
        for task in review_engine.batch_tasks_by_id(metadata, batch)
        if task.get("state") != "cancelled"
    ]


_OVERLOAD_REASONS = frozenset(
    {
        plan_engine.GATE_OVERLOAD_UNCONSENTED,
        plan_engine.GATE_CONSENT_STALE,
        plan_engine.GATE_ZERO_CAPACITY,
    }
)


def _overload_reasons(
    metadata: Mapping[str, Any], tasks: Sequence[Mapping[str, Any]] | None = None
) -> list[str]:
    gate = plan_engine.review_gate(metadata, tasks)
    return [reason for reason in gate.reasons if reason in _OVERLOAD_REASONS]


def _rebuild_batch_bundle(
    metadata: dict[str, Any], record: dict[str, Any], batch: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Recompute the plan version, capacity hash, and task hashes in place."""
    target = _record_batch(record, batch.get("review_id"))
    if target is None:
        target = dict(batch)
        record.setdefault("batches", []).append(target)
    live = _live_batch_tasks(metadata, target)
    bundle = plan_engine.consent_bundle(metadata, live)
    target["plan_version"] = bundle["plan_version"]
    target["capacity_snapshot_hash"] = bundle["capacity_hash"]
    hashes = {item["id"]: item["hash"] for item in bundle["tasks"]}
    hours = {
        str(task.get("id")): task.get("hours_needed") for task in metadata.get("tasks") or []
    }
    for item in target.get("tasks") or []:
        if not isinstance(item, dict):
            continue
        identifier = str(item.get("id"))
        if identifier in hashes:
            item["task_hash"] = hashes[identifier]
            item["hours"] = hours.get(identifier)
    review = metadata.get("review") if isinstance(metadata.get("review"), dict) else {}
    review["plan_version"] = (
        plan_engine.review_gate(metadata).plan_version
        if str(target.get("kind")) == "adhoc"
        else bundle["plan_version"]
    )
    metadata["review"] = review
    return target, bundle


def _batch_state(metadata: Mapping[str, Any], batch: Mapping[str, Any]) -> str:
    escalation = batch.get("escalation") if isinstance(batch.get("escalation"), Mapping) else {}
    if escalation.get("reason") == "round_cap":
        return "escalated"
    live = _live_batch_tasks(metadata, batch)
    if not live:
        return "closed"
    if _overload_reasons(
        metadata, None if str(batch.get("kind")) == "adhoc" else live
    ):
        return "overload_consent_required"
    return "open"


def _recompute_capacity(
    vault: Path,
    context: Mapping[str, Any],
    metadata: dict[str, Any],
    *,
    config_path: str | None,
    actor: str,
) -> None:
    """Refresh the capacity snapshot after a task-hours change."""
    sprint = {
        "name": context["name"],
        "number": context.get("number"),
        "start_date": context["start_date"],
        "end_date": context["end_date"],
        "method": context.get("method"),
    }
    config, result = capacity_commands._inputs(
        vault,
        sprint,
        metadata,
        config_path=config_path,
        timezone_name=str(context["timezone_name"]),
        actor=actor,
    )
    counts = result.snapshot["counts"]
    planned = result.snapshot["planned"]
    metadata["capacity_hours"] = counts["capacity_hours"]
    metadata["capacity_status"] = "computed"
    metadata["capacity_basis"] = capacity_commands._basis(result, config)
    metadata["planned_hours"] = planned["hours"]
    metadata["utilization_pct"] = planned["utilization_pct"]


def _parse_content(field: str, value: Any, *, task_id: str) -> Any:
    try:
        return intake.parse_field(field, value)
    except intake.FieldValueError as error:
        raise TaskError(
            intake.failure_message(error, task_id=task_id),
            code=error.code,
            details={
                "task_id": task_id,
                "field": field,
                "accepted": error.accepted,
                "value": error.value,
            },
        ) from error


def _render_value(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return "; ".join(str(item) for item in value) or "—"
    if value is None or value == "":
        return "—"
    return str(value)


def _sprint_start_moment(context: Mapping[str, Any]) -> datetime:
    return datetime.combine(context["start_date"], time(0, 5), tzinfo=context["timezone"])


def _sprint_started_at(context: Mapping[str, Any]) -> str:
    return _iso(_sprint_start_moment(context))


def _decision_notice(
    record: dict[str, Any], *, review_id: Any, at: str, text: str, kind: str = "decision_notice"
) -> None:
    record.setdefault("report_log", []).append(
        review_engine.report_log_entry(
            review_id=str(review_id), at=at, kind=kind, text=text
        )
    )


# ── Decision notices (D7) ───────────────────────────────────────────────────


def _notice_status(raw: Any) -> str:
    """Collapse the ledger outcome to the envelope's three honest states."""
    status = str(raw or "")
    if status in ("sent", "recovered", "already_sent", "in_flight"):
        return "sent"
    if status in ("deferred", "queued"):
        return "deferred"
    return "failed"


def _notice_deadline(moment: datetime, context: Mapping[str, Any]) -> datetime:
    """The end of the next working day: never skip the first eligible window."""
    following = calendar.next_working_date(
        moment.date() + timedelta(days=1),
        workdays=context["workdays"],
        holidays=context["holidays"],
    )
    return calendar.deadline_end(following, context["timezone"])


def _notice_window(vault: Path, developer: str) -> str:
    mapping = draft_commands.load_team_mapping(vault)
    return calendar.preferred_window(mapping.get(developer))


def deliver_decision_notice(
    vault: Path,
    *,
    context: Mapping[str, Any],
    developer: str,
    payload: Mapping[str, Any],
    at: datetime,
    force_defer: bool = False,
    env: Mapping[str, str] | None = None,
    transport: Any = None,
) -> dict[str, Any]:
    """Ledger and send one ``review_decision`` DM; never raises.

    The command builds the text, the ledger keeps only the event and its
    payload. Inside the recipient's window the message goes now — an off-day
    midday message is allowed — otherwise a ``pending`` row is due at the next
    eligible slot and the result says ``deferred``. A send failure is a warning
    for the caller, never a command failure.
    """
    sprint_name = str(context["name"])
    filled = {**dict(payload), "sprint": sprint_name}
    body = review_engine.render_decision_notice(filled)
    key = review_engine.decision_notice_key(
        review_id=filled.get("review_id"),
        action=str(filled.get("action") or ""),
        task_id=filled.get("task_id"),
        at=_iso(at),
        body=body,
    )
    window = _notice_window(vault, developer)
    inline = (not force_defer) and calendar.window_contains(window, at)
    try:
        sender = transport or mattermost.transport_for(
            dict(env) if env is not None else None
        )
        result = notify.deliver_notice(
            vault,
            sprint=sprint_name,
            recipient=developer,
            kind="review_decision",
            text=body,
            now=at,
            deadline=_notice_deadline(at, context),
            transport=sender,
            sequence=key,
            window=window,
            inline=inline,
            event_key=key,
            payload=filled,
            workdays=context["workdays"],
            holidays=context["holidays"],
        )
    except Exception as exc:  # noqa: BLE001 - a notice never fails the decision
        return {
            "status": "failed",
            "key": key,
            "due_at": None,
            "sent_at": None,
            "message_id": None,
            "recipient": developer,
            "error": f"{type(exc).__name__}: {exc}",
        }
    entry = result.get("entry") if isinstance(result.get("entry"), Mapping) else {}
    record = {
        "status": _notice_status(result.get("status")),
        "key": str(result.get("key") or key),
        "due_at": result.get("due_at") or entry.get("due_at"),
        "sent_at": entry.get("sent_at") or result.get("sent_at"),
        "message_id": entry.get("message_id") or result.get("message_id"),
        "recipient": developer,
    }
    if result.get("error"):
        record["error"] = str(result["error"])
    return record


def skip_decision_notice(
    vault: Path,
    *,
    context: Mapping[str, Any],
    developer: str,
    payload: Mapping[str, Any],
    at: datetime,
    reason: str,
) -> dict[str, Any]:
    """Record a deliberate quiet decision (the admin is the subject)."""
    sprint_name = str(context["name"])
    filled = {**dict(payload), "sprint": sprint_name}
    body = review_engine.render_decision_notice(filled)
    key = review_engine.decision_notice_key(
        review_id=filled.get("review_id"),
        action=str(filled.get("action") or ""),
        task_id=filled.get("task_id"),
        at=_iso(at),
        body=body,
    )
    try:
        notify.skip_notice(
            vault,
            sprint=sprint_name,
            recipient=developer,
            kind="review_decision",
            body="",
            now=at,
            deadline=_notice_deadline(at, context),
            sequence=key,
            reason=reason,
            payload=filled,
            event_key=key,
        )
    except notify.NotificationError:
        pass
    return {
        "status": "skipped",
        "key": key,
        "due_at": None,
        "sent_at": None,
        "message_id": None,
        "recipient": developer,
        "reason": reason,
    }


def _notice_clause(notice: Mapping[str, Any], developer: str) -> str:
    """The envelope sentence: told / queued for a real slot / failed and retry."""
    status = notice.get("status")
    if status == "sent":
        return f"؛ به {developer} اطلاع داده شد"
    if status == "deferred":
        slot = str(notice.get("due_at") or "نوبت بعد").replace("T", " ")[:16]
        return f"؛ اطلاع به {developer} برای {slot} در صف است"
    if status == "failed":
        return f"؛ اطلاع به {developer} ناموفق بود و دوباره تلاش می‌شود"
    return ""


def _notice_warnings(notice: Mapping[str, Any], developer: str) -> list[str]:
    if notice.get("status") != "failed":
        return []
    return [
        f"اطلاع تصمیم به {developer} فرستاده نشد: "
        f"{notice.get('error') or 'خطای ناشناخته در ارسال'}؛ این خطا را به مدیر سیستم "
        "بگویید تا ارسال را بررسی کند"
    ]


def _log_notice_text(
    vault: Path, path: Path, *, review_id: Any, at: str, text: str
) -> None:
    """Keep the decision text in the record's report log (never the Draft)."""
    try:
        record = load_review(path)
    except TaskError:
        return
    if record is None:
        return
    _decision_notice(record, review_id=review_id, at=at, text=text)
    record["updated_at"] = model.now_iso()
    with locking.lock_for(path):
        save_review(path, record)


def rebuild_decision_notice(
    vault: Path, *, sprint: str, entry: Mapping[str, Any]
) -> str | None:
    """Recompose a deferred or crash-recovered decision DM (D7).

    The ledger stores no body. The payload frozen at decision time carries the
    outcome; when a fact is missing, this reads it back from the review record
    and the Draft so the notice is rebuilt rather than dropped.
    """
    if str(entry.get("kind") or "") != "review_decision":
        return None
    payload = entry.get("payload")
    if not isinstance(payload, Mapping) or not payload.get("action"):
        return None
    filled = dict(payload)
    filled.setdefault("sprint", sprint)
    action = str(filled.get("action"))
    review_id = str(filled.get("review_id") or "")
    batch: Mapping[str, Any] | None = None
    if action in ("accept", "edit", "send-back", "cancel-task"):
        try:
            record = load_review(review_path(vault, sprint))
        except TaskError:
            record = None
        for item in (record or {}).get("batches") or []:
            if isinstance(item, Mapping) and str(item.get("review_id")) == review_id:
                batch = item
                break
    if batch is not None:
        developer = rbac.normalize(batch.get("developer"))
        filled.setdefault("developer", developer)
        filled.setdefault("admin", batch.get("decided_by"))
        if action == "send-back":
            filled.setdefault("note", batch.get("notes"))
            filled.setdefault("round", batch.get("round"))
            filled.setdefault(
                "escalated",
                (batch.get("escalation") or {}).get("reason") == "round_cap",
            )
            if filled.get("refinement_rounds") is None:
                try:
                    metadata, _body = draft_commands.load_draft(
                        draft_commands.draft_path(vault, sprint, developer)
                    )
                    review_meta = (
                        metadata.get("review")
                        if isinstance(metadata.get("review"), Mapping)
                        else {}
                    )
                    filled["refinement_rounds"] = review_meta.get("refinement_rounds")
                except TaskError:
                    filled["refinement_rounds"] = None
            filled.setdefault("cap", review_engine.MAX_REFINEMENT_ROUNDS)
        elif action == "cancel-task":
            filled.setdefault("reason", batch.get("notes"))
            filled.setdefault("closed", batch.get("decision") == "cancelled")
        elif action == "edit":
            edits = batch.get("edits") or []
            last = edits[-1] if edits and isinstance(edits[-1], Mapping) else {}
            filled.setdefault("task_id", last.get("task_id"))
            filled.setdefault("field", last.get("field"))
            filled.setdefault("old", last.get("from"))
            filled.setdefault("new", last.get("to"))
    if action == "accept" and not filled.get("tasks") and batch is not None:
        hours: dict[str, Any] = {}
        draft_file = draft_commands.draft_path(vault, sprint, str(filled.get("developer")))
        try:
            metadata, _body = draft_commands.load_draft(draft_file)
            hours = {
                str(task.get("id")): task.get("hours")
                for task in metadata.get("tasks") or []
                if isinstance(task, Mapping)
            }
        except TaskError:
            hours = {}
        rows: list[dict[str, Any]] = []
        for task in batch.get("tasks") or []:
            if not isinstance(task, Mapping):
                continue
            task_id = str(task.get("id"))
            rows.append(
                {
                    "id": task_id,
                    "hours": hours.get(task_id, task.get("hours")),
                    "write": {"status": "pending"},
                }
            )
        filled["tasks"] = rows
    return review_engine.render_decision_notice(filled)



def _verify_batch(
    metadata: Mapping[str, Any], batch: Mapping[str, Any], *, path: Path
) -> list[Mapping[str, Any]]:
    tasks = review_engine.batch_tasks_by_id(metadata, batch)
    if not tasks:
        raise TaskError(
            language.failure(
                "دسته هیچ تسکی در پیش‌نویس ندارد و برنامه بعد از گزارش تغییر کرده است",
                "گزارش را با `review open` دوباره باز کنید",
            ),
            code=STALE_PLAN,
            details={"path": str(path), "review_id": batch.get("review_id")},
        )
    try:
        plan_engine.verify_bundle(metadata, review_engine.internal_bundle(batch), tasks)
    except plan_engine.PlanError as exc:
        raise TaskError(
            language.failure(
                "برنامه بعد از گزارش مدیر تغییر کرده و دسته تا بازبینی دوباره قابل تأیید نیست",
                "دسته را دوباره باز کنید و از نو تصمیم بگیرید",
            ),
            code=STALE_PLAN,
            details={
                "path": str(path),
                "review_id": batch.get("review_id"),
                "reason": exc.details.get("reason") if exc.details else None,
            },
        ) from exc
    return tasks


def _require_no_overload_pause(
    metadata: Mapping[str, Any], batch: Mapping[str, Any], *, path: Path
) -> None:
    live = _live_batch_tasks(metadata, batch)
    # An ad-hoc batch freezes only its task; the overload consent is whole-plan.
    reasons = _overload_reasons(
        metadata, None if str(batch.get("kind")) == "adhoc" else live
    )
    if not reasons:
        return
    gate = plan_engine.review_gate(
        metadata, None if str(batch.get("kind")) == "adhoc" else live
    )
    raise TaskError(
        language.failure(
            "دسته تا تأیید اضافه‌بار توسعه‌دهنده یا کاهش ساعت‌ها متوقف است",
            "از توسعه‌دهنده بخواهید با `consent overload` تأیید کند یا ساعت‌ها را کم کنید",
        ),
        code=OVERLOAD_CONSENT_REQUIRED,
        details={"path": str(path), "review_id": batch.get("review_id"), "gate": gate.to_dict()},
    )


def _decision_data(
    developer: str,
    batch: Mapping[str, Any],
    *,
    path: Path,
    revision: int | None,
    late: bool,
    sprint_started_at: str | None = None,
) -> dict[str, Any]:
    return {
        "developer": developer,
        "path": str(path),
        "revision": revision,
        "review_id": batch.get("review_id"),
        "kind": batch.get("kind"),
        "round": batch.get("round"),
        "decision": "accepted",
        "late": late,
        "sprint_started_at": sprint_started_at,
        "task_ids": [item.get("id") for item in batch.get("tasks") or []],
        "consent": review_engine.consent_from_bundle(review_engine.internal_bundle(batch)),
        "self_consented": bool(batch.get("self_consented")),
        "self_consent_roles": list(batch.get("self_consent_roles") or []),
    }


def _write_status(results: Sequence["writer.TaskResult"]) -> str:
    statuses = {result.status for result in results}
    if not statuses:
        return "skipped"
    if len(statuses) == 1:
        return next(iter(statuses))
    return "mixed"


def _writes_on_accept(
    vault: Path,
    context: Mapping[str, Any],
    decided: Mapping[str, Any],
    *,
    late: bool,
) -> bool:
    """The one writer runs for an ad-hoc batch, or a late batch in a live sprint."""
    if str(decided.get("kind")) == "adhoc":
        return True
    if not late:
        return False
    raw = _raw_sprint(vault, str(context["name"]))
    return (
        str(context.get("status") or "").strip().lower() == "active"
        and bool(str(raw.get("jira_sprint_id") or "").strip())
    )


def _write_adhoc_batch(
    vault: Path,
    context: Mapping[str, Any],
    developer: str,
    batch: Mapping[str, Any],
    *,
    config_path: str | None,
    env: Mapping[str, str] | None,
    late: bool,
) -> dict[str, Any]:
    """Write an accepted ad-hoc batch immediately through the one writer.

    It is the same ``writer.write_task`` the scheduler's ``tasks write`` uses,
    called in-process after the consent is stored. When the sprint is not active,
    has no Jira sprint id, or is migrating, the writer's preflight gates the
    task instead of writing it; the consent stands and the scheduler retries.
    """
    guard = feature.guard(vault, str(context["name"]))
    if not guard["new_flow_owns"]:
        return {
            "mode": "immediate",
            "status": "skipped",
            "counts": {
                "written": 0,
                "partial": 0,
                "gated": 0,
                "blocked": 0,
                "failed": 0,
                "cancelled": 0,
                "skipped": 0,
            },
            "results": [],
            "notifications": [],
            "skipped": {
                "reason": "below_cutover"
                if guard.get("mode") == "live"
                else "legacy_sprint_kickoff",
                "owner": guard["owner"],
                "cutover_sprint_number": guard.get("cutover_sprint_number"),
            },
        }
    sprint_ctx = writer.sprint_context(vault, str(context["name"]))
    config = writer.load_config(vault, config_path)
    transport = writer.transport_for(dict(env) if env is not None else None)
    record = load_review(review_path(vault, str(context["name"])))
    draft_file = draft_commands.draft_path(vault, str(context["name"]), developer)
    ids = [
        str(item.get("id"))
        for item in batch.get("tasks") or []
        if isinstance(item, Mapping) and item.get("decision") not in ("cancelled", "expired")
    ]
    results: list[writer.TaskResult] = []
    for task_id in ids:
        with locking.lock_for(draft_file):
            metadata, _body = draft_commands.load_draft(draft_file)
            task = intake.find_task(metadata, task_id)
            if task is None or task.get("state") != "approved":
                continue

            def persist() -> None:
                capture_commands.finish(metadata, actor=writer.ACTOR, material_change=False)
                draft_commands.save_draft(draft_file, metadata)

            try:
                result = writer.write_task(
                    vault=vault,
                    sprint=sprint_ctx,
                    config=config,
                    metadata=metadata,
                    task=task,
                    record=record,
                    transport=transport,
                    dry_run=False,
                    late=late,
                    retries=1,
                    persist=persist,
                )
            except Exception as exc:  # one task must never lose the consent
                result = writer.TaskResult(
                    task_id=task_id,
                    developer=developer,
                    action=None,
                    status="failed",
                    write_status="failed",
                    warnings=[f"unexpected writer failure: {type(exc).__name__}"],
                )
            results.append(result)
    counts = {
        "written": 0,
        "partial": 0,
        "gated": 0,
        "blocked": 0,
        "failed": 0,
        "cancelled": 0,
        "skipped": 0,
    }
    for result in results:
        key = result.status if result.status in counts else "skipped"
        counts[key] += 1
    return {
        "mode": "immediate",
        "status": _write_status(results),
        "counts": counts,
        "results": [result.to_data() for result in results],
        "notifications": [
            notification for result in results for notification in result.notifications
        ],
    }


def _accept_write_state(
    result: Mapping[str, Any] | None, write: Mapping[str, Any] | None
) -> dict[str, Any]:
    """One task's truthful write line, composed after the immediate attempt."""
    if write is None:
        # No immediate write is due: the consent waits for the sprint-start flow.
        return {"status": "scheduled"}
    if "skipped" in write:
        # The new flow does not own this sprint: the sprint-start flow writes it.
        return {"status": "sprint_start"}
    if result is None:
        return {"status": "pending"}
    status = str(result.get("status") or "")
    key = result.get("jira_key")
    if status == "written":
        return {"status": "written", "key": key}
    if status == "partial":
        # The issue exists when the writer returned a key; the rest is retried.
        return {"status": "written", "key": key} if key else {"status": "pending"}
    if status == "failed":
        return {"status": "failed"}
    return {"status": "pending"}


def _accept_notice_tasks(
    decided: Mapping[str, Any], write: Mapping[str, Any] | None
) -> list[dict[str, Any]]:
    results = {
        str(item.get("task_id")): item
        for item in (write or {}).get("results") or []
        if isinstance(item, Mapping)
    }
    rows: list[dict[str, Any]] = []
    for item in decided.get("tasks") or []:
        if not isinstance(item, Mapping):
            continue
        task_id = str(item.get("id"))
        rows.append(
            {
                "id": task_id,
                "hours": item.get("hours"),
                "write": _accept_write_state(results.get(task_id), write),
            }
        )
    return rows


def accept(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    developer: str,
    base_revision: int | None = None,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    admin_name = rbac.require_admin(admin, env)
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    developer_name = rbac.normalize(developer)
    if not developer_name:
        raise UsageError("--developer must not be empty", details={"developer": developer})
    path = review_path(vault, str(context["name"]))
    record = load_review(path)
    if record is None:
        raise TaskError(
            _no_review(str(context["name"])),
            code=REVIEW_NOT_FOUND,
            details={"path": str(path)},
        )
    batch, reason = _open_batch(record, developer_name)
    if reason == "missing":
        raise TaskError(
            language.failure(
                f"`{developer_name}` در بازبینی `{context['name']}` دسته‌ای ندارد",
                "با `review status` دسته‌های باز را ببینید",
            ),
            code=REVIEW_BATCH_NOT_FOUND,
            details={"path": str(path), "developer": developer_name},
        )
    if reason is not None:
        raise TaskError(
            _already_decided(f"دسته `{developer_name}`", reason),
            code="ALREADY_DECIDED",
            details={"path": str(path), "developer": developer_name, "winner": reason},
        )

    draft_file = draft_commands.draft_path(vault, str(context["name"]), developer_name)
    metadata, _body = draft_commands.load_draft(draft_file)
    current = metadata.get("revision")
    if base_revision is not None and base_revision != current:
        raise TaskError(
            _stale_revision(),
            code="STALE_REVISION",
            details={
                "path": str(draft_file),
                "base_revision": base_revision,
                "current_revision": current,
            },
        )
    _verify_batch(metadata, batch, path=draft_file)
    _require_no_overload_pause(metadata, batch, path=draft_file)
    self_consent_roles = _self_consent_roles(
        admin_name,
        developer=developer_name,
        tasks=_batch_task_rows(metadata, batch),
    )
    at = model.now_iso()
    moment = parse_now(now_value, context["timezone"])
    sprint_started_at = _sprint_started_at(context)
    late = moment >= _sprint_start_moment(context)

    if effective_dry_run:
        planned = copy.deepcopy(metadata)
        report = copy.deepcopy(record)
        review_engine.apply_accept(
            planned,
            batch,
            admin=admin_name,
            at=at,
            late=late,
            sprint_started_at=sprint_started_at,
            self_consent_roles=self_consent_roles,
        )
        decided = _decide_record(
            report,
            batch,
            admin=admin_name,
            at=at,
            late=late,
            sprint_started_at=sprint_started_at,
            self_consent_roles=self_consent_roles,
        )
        return envelope.ok(
            f"اجرای آزمایشی: {developer_name} · {context['name']} تأیید می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "accept_batch",
                        "path": str(draft_file),
                        "review_path": str(path),
                        "review_id": batch.get("review_id"),
                        "task_ids": [item.get("id") for item in batch.get("tasks") or []],
                        "consent": decided.get("consent"),
                        "would_write": (
                            {
                                "mode": "immediate",
                                "task_ids": [
                                    item.get("id") for item in batch.get("tasks") or []
                                ],
                            }
                            if batch.get("kind") == "adhoc"
                            else None
                        ),
                    }
                ]
            },
            data=_decision_data(
                developer_name,
                decided,
                path=draft_file,
                revision=planned.get("revision"),
                late=late,
                sprint_started_at=sprint_started_at,
            ),
        )

    with locking.lock_for(path):
        record = load_review(path)
        if record is None:
            raise TaskError(
                _no_review(str(context["name"])),
                code=REVIEW_NOT_FOUND,
                details={"path": str(path)},
            )
        batch, reason = _open_batch(record, developer_name)
        if reason is not None:
            raise TaskError(
                language.failure(
                    f"`{developer_name}` دسته بازی برای تأیید ندارد",
                    "با `review show` وضعیت دسته‌ها را ببینید",
                ),
                code="ALREADY_DECIDED" if reason != "missing" else REVIEW_BATCH_NOT_FOUND,
                details={"path": str(path), "developer": developer_name, "winner": reason},
            )
        metadata, _body = draft_commands.load_draft(draft_file)
        if base_revision is not None and base_revision != metadata.get("revision"):
            raise TaskError(
                _stale_revision(),
                code="STALE_REVISION",
                details={"path": str(draft_file), "base_revision": base_revision},
            )
        _verify_batch(metadata, batch, path=draft_file)
        _require_no_overload_pause(metadata, batch, path=draft_file)
        self_consent_roles = _self_consent_roles(
            admin_name,
            developer=developer_name,
            tasks=_batch_task_rows(metadata, batch),
        )
        at = model.now_iso()
        moment = parse_now(now_value, context["timezone"])
        sprint_started_at = _sprint_started_at(context)
        late = moment >= _sprint_start_moment(context)
        review_engine.apply_accept(
            metadata,
            batch,
            admin=admin_name,
            at=at,
            late=late,
            sprint_started_at=sprint_started_at,
            self_consent_roles=self_consent_roles,
        )
        decided = _decide_record(
            record,
            batch,
            admin=admin_name,
            at=at,
            late=late,
            sprint_started_at=sprint_started_at,
            self_consent_roles=self_consent_roles,
        )
        report = model.validate_draft(metadata)
        if not report.valid:
            raise TaskError(
                _invalid_draft("تأیید"),
                code="DRAFT_INVALID",
                details={"path": str(draft_file), **report.to_data()},
            )
        draft_commands.save_draft(draft_file, metadata)
        record["updated_at"] = model.now_iso()
        save_review(path, record)

    diagnostics.log(
        "review.accepted",
        sprint=str(context["name"]),
        developer=developer_name,
        review_id=batch.get("review_id"),
        late=late,
    )
    data = _decision_data(
        developer_name,
        decided,
        path=draft_file,
        revision=metadata.get("revision"),
        late=late,
        sprint_started_at=sprint_started_at,
    )
    write: dict[str, Any] | None = None
    if _writes_on_accept(vault, context, decided, late=late):
        write = _write_adhoc_batch(
            vault,
            context,
            developer_name,
            decided,
            config_path=config_path,
            env=env,
            late=late,
        )
        data["write"] = write
    notice_payload = {
        "action": "accept",
        "review_id": decided.get("review_id"),
        "admin": admin_name,
        "developer": developer_name,
        "at": _iso(moment),
        "tasks": _accept_notice_tasks(decided, write),
    }
    if _self_consent_roles(
        admin_name,
        developer=developer_name,
        tasks=_batch_task_rows(metadata, decided),
    ):
        notice = skip_decision_notice(
            vault,
            context=context,
            developer=developer_name,
            payload=notice_payload,
            at=moment,
            reason="self_decision",
        )
    else:
        notice = deliver_decision_notice(
            vault,
            context=context,
            developer=developer_name,
            payload=notice_payload,
            at=moment,
            env=env,
        )
    data["notice"] = {
        key: notice.get(key)
        for key in ("status", "key", "due_at", "sent_at", "message_id")
    }
    warning_list = _notice_warnings(notice, developer_name)
    message = (
        f"{developer_name} · {context['name']}: تأیید شد؛ "
        f"{len(decided.get('tasks') or [])} تسک تأیید و رکورد تأیید ثبت شد"
    )
    if write is not None:
        message += f"؛ نوشتن فوری {write['status']}"
    message += _notice_clause(notice, developer_name)
    if notice.get("status") != "skipped":
        _log_notice_text(
            vault,
            path,
            review_id=decided.get("review_id"),
            at=at,
            text=review_engine.render_decision_notice(
                {**notice_payload, "sprint": str(context["name"])}
            ),
        )
    return envelope.ok(message, data=data, warnings=warning_list)


def _decide_record(
    record: dict[str, Any],
    batch: Mapping[str, Any],
    *,
    admin: str,
    at: str,
    late: bool,
    sprint_started_at: str | None = None,
    self_consent_roles: Sequence[str] = (),
) -> dict[str, Any]:
    review_id = str(batch.get("review_id"))
    target: dict[str, Any] | None = None
    for item in record.get("batches") or []:
        if isinstance(item, dict) and str(item.get("review_id")) == review_id:
            target = item
            break
    if target is None:
        target = dict(batch)
        record.setdefault("batches", []).append(target)
    target["decision"] = "accepted"
    target["decided_by"] = admin
    target["decided_at"] = at
    target["late"] = bool(late)
    target["consent_at"] = at
    target["sprint_started_at"] = sprint_started_at
    target["state"] = "closed"
    if self_consent_roles:
        # D2: the record shows the missing second pair of eyes beside the
        # decision; the same mark rides on the accepted tasks in the Draft.
        target["self_consented"] = True
        target["self_consent_roles"] = list(dict.fromkeys(self_consent_roles))
    target["consent"] = review_engine.consent_from_bundle(
        review_engine.internal_bundle(target)
    )
    for item in target.get("tasks") or []:
        if isinstance(item, dict):
            item["decision"] = "accepted"
    report = target.get("report") if isinstance(target.get("report"), dict) else {}
    report.setdefault("sent_at", None)
    target["report"] = report
    return target


def accept_all(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    admin_name = rbac.require_admin(admin, env)
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    sprint_name = str(context["name"])
    moment = parse_now(now_value, context["timezone"])
    path = review_path(vault, sprint_name)
    record = load_review(path)
    if record is None:
        raise TaskError(
            _no_review(sprint_name),
            code=REVIEW_NOT_FOUND,
            details={"path": str(path)},
        )
    open_batches = [
        batch
        for batch in record.get("batches") or []
        if isinstance(batch, Mapping) and batch.get("decision") is None
    ]
    if not open_batches:
        raise TaskError(
            language.failure(
                f"بازبینی `{sprint_name}` دسته بازی برای تأیید ندارد",
                "با `review show` وضعیت دسته‌ها را ببینید",
            ),
            code=REVIEW_BATCH_NOT_FOUND,
            details={"path": str(path)},
        )

    sprint_started_at = _sprint_started_at(context)
    if effective_dry_run:
        results = []
        planned_record = copy.deepcopy(record)
        for batch in open_batches:
            developer_name = rbac.normalize(batch.get("developer"))
            draft_file = draft_commands.draft_path(vault, sprint_name, developer_name)
            metadata, _body = draft_commands.load_draft(draft_file)
            try:
                _verify_batch(metadata, batch, path=draft_file)
                _require_no_overload_pause(metadata, batch, path=draft_file)
            except TaskError as exc:
                results.append(
                    {
                        "developer": developer_name,
                        "review_id": batch.get("review_id"),
                        "ok": False,
                        "code": exc.code,
                    }
                )
                continue
            self_consent_roles = _self_consent_roles(
                admin_name,
                developer=developer_name,
                tasks=_batch_task_rows(metadata, batch),
            )
            decided = _decide_record(
                planned_record,
                batch,
                admin=admin_name,
                at=model.now_iso(),
                late=False,
                sprint_started_at=sprint_started_at,
                self_consent_roles=self_consent_roles,
            )
            results.append(
                {
                    "developer": developer_name,
                    "review_id": batch.get("review_id"),
                    "ok": True,
                    "consent": decided.get("consent"),
                    "self_consented": bool(self_consent_roles),
                }
            )
        return envelope.ok(
            f"اجرای آزمایشی: {len(results)} دسته · {sprint_name} تأیید می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": results},
            data={"results": results, "review_path": str(path)},
        )

    results: list[dict[str, Any]] = []
    first_failure: TaskError | None = None
    accepted_adhoc: list[tuple[str, Mapping[str, Any], bool]] = []
    accepted_decision: list[tuple[str, Mapping[str, Any]]] = []
    with locking.lock_for(path):
        record = load_review(path)
        if record is None:
            raise TaskError(
                _no_review(sprint_name),
                code=REVIEW_NOT_FOUND,
                details={"path": str(path)},
            )
        for batch in [
            item
            for item in record.get("batches") or []
            if isinstance(item, Mapping) and item.get("decision") is None
        ]:
            developer_name = rbac.normalize(batch.get("developer"))
            draft_file = draft_commands.draft_path(vault, sprint_name, developer_name)
            try:
                metadata, _body = draft_commands.load_draft(draft_file)
                _verify_batch(metadata, batch, path=draft_file)
                _require_no_overload_pause(metadata, batch, path=draft_file)
                at = model.now_iso()
                late = moment >= _sprint_start_moment(context)
                self_consent_roles = _self_consent_roles(
                    admin_name,
                    developer=developer_name,
                    tasks=_batch_task_rows(metadata, batch),
                )
                review_engine.apply_accept(
                    metadata,
                    batch,
                    admin=admin_name,
                    at=at,
                    late=late,
                    sprint_started_at=sprint_started_at,
                    self_consent_roles=self_consent_roles,
                )
                review_report = model.validate_draft(metadata)
                if not review_report.valid:
                    raise TaskError(
                        _invalid_draft("تأیید"),
                        code="DRAFT_INVALID",
                        details={"path": str(draft_file), **review_report.to_data()},
                    )
                decided = _decide_record(
                    record,
                    batch,
                    admin=admin_name,
                    at=at,
                    late=late,
                    sprint_started_at=sprint_started_at,
                    self_consent_roles=self_consent_roles,
                )
                draft_commands.save_draft(draft_file, metadata)
                results.append(
                    {
                        "developer": developer_name,
                        "review_id": batch.get("review_id"),
                        "kind": decided.get("kind"),
                        "ok": True,
                        "task_ids": [item.get("id") for item in decided.get("tasks") or []],
                        "consent": decided.get("consent"),
                        "self_consented": bool(self_consent_roles),
                    }
                )
                accepted_decision.append((developer_name, decided))
                if _writes_on_accept(vault, context, decided, late=late):
                    accepted_adhoc.append((developer_name, decided, late))
            except TaskError as exc:
                results.append(
                    {
                        "developer": developer_name,
                        "review_id": batch.get("review_id"),
                        "ok": False,
                        "code": exc.code,
                        "message": exc.message,
                    }
                )
                if first_failure is None:
                    first_failure = exc
        record["updated_at"] = model.now_iso()
        save_review(path, record)

    for developer_name, decided_batch, late in accepted_adhoc:
        write = _write_adhoc_batch(
            vault,
            context,
            developer_name,
            decided_batch,
            config_path=config_path,
            env=env,
            late=late,
        )
        for item in results:
            if item.get("review_id") == decided_batch.get("review_id"):
                item["write"] = write

    notice_warnings: list[str] = []
    notice_by_review = {
        str(item.get("review_id")): item for item in results if item.get("ok")
    }
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for developer_name, decided_batch in accepted_decision:
        grouped.setdefault(developer_name, []).append(decided_batch)
    for developer_name, decided_batches in grouped.items():
        # accept-all is one notice per accepted developer, covering every batch
        # it accepted for them; a self batch is skipped, never the others.
        review_ids = [str(batch.get("review_id")) for batch in decided_batches]
        tasks: list[dict[str, Any]] = []
        for decided_batch in decided_batches:
            review_id = str(decided_batch.get("review_id"))
            result = notice_by_review.get(review_id) or {}
            tasks.extend(_accept_notice_tasks(decided_batch, result.get("write")))
        payload = {
            "action": "accept",
            "review_id": review_ids[0],
            "review_ids": review_ids,
            "admin": admin_name,
            "developer": developer_name,
            "at": _iso(moment),
            "tasks": tasks,
        }
        self_decided = any(
            bool((notice_by_review.get(review_id) or {}).get("self_consented"))
            for review_id in review_ids
        )
        if self_decided:
            # The decider's own batch stays quiet; other developers still hear.
            notice = skip_decision_notice(
                vault,
                context=context,
                developer=developer_name,
                payload=payload,
                at=moment,
                reason="self_decision",
            )
        else:
            notice = deliver_decision_notice(
                vault,
                context=context,
                developer=developer_name,
                payload=payload,
                at=moment,
                env=env,
            )
        for result in notice_by_review.values():
            if result.get("developer") != developer_name:
                continue
            result["notice"] = {
                key: notice.get(key)
                for key in ("status", "key", "due_at", "sent_at", "message_id")
            }
        notice_warnings.extend(_notice_warnings(notice, developer_name))
        _log_notice_text(
            vault,
            path,
            review_id=review_ids[0],
            at=model.now_iso(),
            text=review_engine.render_decision_notice(
                {**payload, "sprint": sprint_name}
            ),
        )

    data = {"review_path": str(path), "results": results}
    if first_failure is not None:
        return envelope.failure(
            first_failure.code,
            language.failure(
                f"{sum(1 for item in results if item['ok'])} از {len(results)} دسته تأیید شد "
                "و بقیه نیاز به بازبینی دارند",
                "دسته‌های ناموفق را برطرف کنید و دوباره `review accept-all` را اجرا کنید",
            ),
            details={**first_failure.details, "results": results},
            data=data,
            warnings=notice_warnings,
        )
    diagnostics.log("review.accepted_all", sprint=sprint_name, batches=len(results))
    return envelope.ok(
        f"همه دسته‌های باز تأیید شد · {sprint_name} ({len(results)} توسعه‌دهنده)",
        data=data,
        warnings=notice_warnings,
    )


# ── edit, send-back, cancel-task, expire ────────────────────────────────────


def _edit_data(
    *,
    draft_file: Path,
    metadata: Mapping[str, Any],
    outcome: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "path": str(draft_file),
        "developer": outcome.get("developer"),
        "task_id": outcome.get("task_id"),
        "field": outcome.get("field"),
        "diff": outcome.get("diff"),
        "amendment": outcome.get("amendment"),
        "developer_message": outcome.get("developer_message"),
        "paused": bool(outcome.get("paused")),
        "batch_state": (outcome.get("target") or {}).get("state"),
        "review_id": (outcome.get("target") or {}).get("review_id"),
        "plan_version": outcome.get("plan_version"),
        "revision": metadata.get("revision"),
    }


def _apply_edit(
    vault: Path,
    context: Mapping[str, Any],
    metadata: dict[str, Any],
    record: dict[str, Any],
    batch: Mapping[str, Any],
    *,
    task_id: str,
    field: str,
    parsed: Any,
    admin: str,
    at: str,
    config_path: str | None,
) -> dict[str, Any]:
    task = intake.find_task(metadata, task_id)
    if task is None:
        raise TaskError(
            language.failure(
                f"تسک `{task_id}` در این پیش‌نویس نیست",
                "شناسه تسک را بررسی کنید و دوباره بفرستید",
            ),
            code="TASK_NOT_FOUND",
            details={"task_id": task_id},
        )
    old = task.get(field)
    plan_version_before = batch.get("plan_version")
    task[field] = parsed  # type: ignore[index]
    task["updated_at"] = at
    task["updated_by"] = admin
    if field == "hours_needed":
        _recompute_capacity(
            vault, context, metadata, config_path=config_path, actor=admin
        )
    metadata["planned_hours"] = capture_commands.planned_hours(metadata)
    metadata["utilization_pct"] = capture_commands.utilization(
        metadata, metadata["planned_hours"]
    )
    capture_commands.audit(
        metadata,
        actor=admin,
        role="manager",
        action="review.edited",
        task_id=task_id,
        detail=f"{field}: {_render_value(old)} -> {_render_value(parsed)}",
    )
    capture_commands.finish(metadata, actor=admin, material_change=False)
    target, bundle = _rebuild_batch_bundle(metadata, record, batch)
    target["state"] = _batch_state(metadata, target)
    plan_version_after = bundle["plan_version"]
    target.setdefault("edits", []).append(
        {
            "at": at,
            "by": admin,
            "task_id": task_id,
            "field": field,
            "from": model.jsonable(old),
            "to": model.jsonable(parsed),
            "plan_version_after": plan_version_after,
        }
    )
    developer = str(target.get("developer") or metadata.get("developer"))
    amendment = (
        f"اصلاحیه — {admin} تسک {task_id} را ویرایش کرد ({field}): "
        f"{_render_value(old)} → {_render_value(parsed)}. "
        f"نسخه برنامه فعلی: {plan_version_after}."
    )
    _decision_notice(
        record,
        review_id=target.get("review_id"),
        at=at,
        text=amendment,
        kind="amendment",
    )
    developer_message = (
        f"{context['name']}: مدیر تسک {task_id} شما را ویرایش کرد ({field}). "
        f"پیش از: {_render_value(old)}. پس از: {_render_value(parsed)}. "
        "برنامه دوباره هش شد؛ نیازی به تأیید دوباره نیست. اگر مخالفید پاسخ دهید."
    )
    return {
        "developer": developer,
        "task_id": task_id,
        "field": field,
        "diff": {
            "task_id": task_id,
            "field": field,
            "from": model.jsonable(old),
            "to": model.jsonable(parsed),
            "plan_version_before": plan_version_before,
            "plan_version_after": plan_version_after,
        },
        "amendment": amendment,
        "developer_message": developer_message,
        "paused": target.get("state") == "overload_consent_required",
        "target": target,
        "plan_version": plan_version_after,
    }


def edit(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    task_id: str,
    field: str,
    value: str,
    base_revision: int | None = None,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    admin_name = rbac.require_admin(admin, env)
    _state, effective_dry_run = feature.gate(vault, dry_run)
    field = str(field or "").strip()
    if field not in review_engine.EDITABLE_CONTENT_FIELDS:
        raise TaskError(
            language.failure(
                f"فیلد `{field}` قابل ویرایش توسط مدیر نیست",
                "برای جابه‌جایی مسئولیت، تسک را لغو و تسک مدیرمحور تازه‌ای بسازید",
            ),
            code=FIELD_NOT_EDITABLE,
            details={
                "field": field,
                "editable": list(review_engine.EDITABLE_CONTENT_FIELDS),
            },
        )
    context = sprint_context(vault, sprint, config_path=config_path)
    sprint_name = str(context["name"])
    moment = parse_now(now_value, context["timezone"])
    path = review_path(vault, sprint_name)
    record = load_review(path)
    if record is None:
        raise TaskError(
            _no_review(sprint_name),
            code=REVIEW_NOT_FOUND,
            details={"path": str(path)},
        )
    batch, reason = _find_open_batch_for_task(record, task_id)
    if reason == "missing":
        raise TaskError(
            language.failure(
                f"تسک `{task_id}` در بازبینی `{sprint_name}` نیست",
                "شناسه تسک را بررسی کنید یا با `review show` دسته‌ها را ببینید",
            ),
            code=REVIEW_BATCH_NOT_FOUND,
            details={"path": str(path), "task_id": task_id},
        )
    if reason is not None:
        raise TaskError(
            _already_decided(f"دسته حاوی `{task_id}`", reason),
            code="ALREADY_DECIDED",
            details={"path": str(path), "task_id": task_id, "winner": reason},
        )
    developer = rbac.normalize(batch.get("developer"))
    draft_file = draft_commands.draft_path(vault, sprint_name, developer)
    metadata, _body = draft_commands.load_draft(draft_file)
    capture_commands.check_base_revision(metadata, draft_file, base_revision)
    _verify_batch(metadata, batch, path=draft_file)
    parsed = _parse_content(field, value, task_id=task_id)
    at = model.now_iso()

    if effective_dry_run:
        planned_metadata = copy.deepcopy(metadata)
        planned_record = copy.deepcopy(record)
        planned_batch = (
            _record_batch(planned_record, batch.get("review_id")) or planned_record["batches"][0]
        )
        outcome = _apply_edit(
            vault,
            context,
            planned_metadata,
            planned_record,
            planned_batch,
            task_id=task_id,
            field=field,
            parsed=parsed,
            admin=admin_name,
            at=at,
            config_path=config_path,
        )
        return envelope.ok(
            f"اجرای آزمایشی: {task_id} {field} ویرایش می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "edit_task",
                        "path": str(draft_file),
                        "review_path": str(path),
                        "review_id": batch.get("review_id"),
                        "task_id": task_id,
                        "field": field,
                        "plan_version_after": outcome["plan_version"],
                        "paused": outcome["paused"],
                    }
                ]
            },
            data=_edit_data(
                draft_file=draft_file, metadata=planned_metadata, outcome=outcome
            ),
        )

    with locking.lock_for(draft_file):
        record = load_review(path)
        if record is None:
            raise TaskError(
                _no_review(sprint_name),
                code=REVIEW_NOT_FOUND,
                details={"path": str(path)},
            )
        batch, reason = _find_open_batch_for_task(record, task_id)
        if reason is not None:
            raise TaskError(
                _already_decided(f"دسته حاوی `{task_id}`", reason),
                code="ALREADY_DECIDED" if reason != "missing" else REVIEW_BATCH_NOT_FOUND,
                details={"path": str(path), "task_id": task_id, "winner": reason},
            )
        metadata, _body = draft_commands.load_draft(draft_file)
        capture_commands.check_base_revision(metadata, draft_file, base_revision)
        _verify_batch(metadata, batch, path=draft_file)
        outcome = _apply_edit(
            vault,
            context,
            metadata,
            record,
            batch,
            task_id=task_id,
            field=field,
            parsed=parsed,
            admin=admin_name,
            at=at,
            config_path=config_path,
        )
        report = model.validate_draft(metadata)
        if not report.valid:
            raise TaskError(
                _invalid_draft("ویرایش"),
                code="DRAFT_INVALID",
                details={"path": str(draft_file), **report.to_data()},
            )
        draft_commands.save_draft(draft_file, metadata)
        record["updated_at"] = model.now_iso()
        save_review(path, record)

    notice_payload = {
        "action": "edit",
        "review_id": (outcome.get("target") or {}).get("review_id"),
        "admin": admin_name,
        "developer": developer,
        "at": _iso(moment),
        "task_id": task_id,
        "field": field,
        "old": model.jsonable(outcome["diff"]["from"]),
        "new": model.jsonable(outcome["diff"]["to"]),
        "paused": bool(outcome["paused"]),
    }
    if _self_consent_roles(
        admin_name,
        developer=developer,
        tasks=_batch_task_rows(metadata, batch),
    ):
        notice = skip_decision_notice(
            vault,
            context=context,
            developer=developer,
            payload=notice_payload,
            at=moment,
            reason="self_decision",
        )
    else:
        notice = deliver_decision_notice(
            vault,
            context=context,
            developer=developer,
            payload=notice_payload,
            at=moment,
            env=env,
        )
    data = _edit_data(draft_file=draft_file, metadata=metadata, outcome=outcome)
    data["notice"] = {
        key: notice.get(key)
        for key in ("status", "key", "due_at", "sent_at", "message_id")
    }
    if notice.get("status") != "skipped":
        _log_notice_text(
            vault,
            path,
            review_id=(outcome.get("target") or {}).get("review_id"),
            at=at,
            text=review_engine.render_decision_notice(
                {**notice_payload, "sprint": sprint_name}
            ),
        )
    diagnostics.log(
        "review.edited",
        sprint=sprint_name,
        developer=developer,
        task_id=task_id,
        field=field,
        paused=outcome["paused"],
    )
    return envelope.ok(
        f"{task_id} {field} برای {developer} ویرایش شد · {sprint_name}"
        + ("؛ دسته برای تأیید تازه اضافه‌بار متوقف شد" if outcome["paused"] else "")
        + _notice_clause(notice, developer),
        data=data,
        warnings=_notice_warnings(notice, developer),
    )


def _apply_send_back(
    record: dict[str, Any],
    metadata: dict[str, Any],
    batch: Mapping[str, Any],
    *,
    admin: str,
    at: str,
    note: str,
    escalate: bool,
    refinement_rounds: int,
    sprint: str,
) -> dict[str, Any]:
    review_engine.apply_send_back(
        metadata,
        batch,
        admin=admin,
        at=at,
        note=note,
        escalate=escalate,
        refinement_rounds=refinement_rounds,
    )
    target = _record_batch(record, batch.get("review_id"))
    if target is None:
        target = dict(batch)
        record.setdefault("batches", []).append(target)
    round_number = int(batch.get("round") or 1)
    ids = [str(item.get("id")) for item in target.get("tasks") or []]
    target["round"] = round_number
    target["notes"] = note
    for item in target.get("tasks") or []:
        if isinstance(item, dict):
            item["decision"] = "sent_back"
    target["consent"] = None
    if escalate:
        target["state"] = "escalated"
        target["escalation"] = {
            "at": at,
            "reason": "round_cap",
            "code": "REFINEMENT_CAP_REACHED",
            "refinement_rounds": refinement_rounds,
        }
        target["decision"] = None
        review_engine.record_exception(
            record,
            developer=str(target.get("developer")),
            kind="round_cap",
            detail=(
                f"{target.get('developer')} به سقف "
                f"{review_engine.MAX_REFINEMENT_ROUNDS} دور اصلاح رسید؛ مدیر باید "
                "تأیید، ویرایش یا لغو کند"
            ),
            at=at,
        )
    else:
        target["state"] = "closed"
        target["decision"] = "sent_back"
        target["decided_by"] = admin
        target["decided_at"] = at
    developer = str(target.get("developer"))
    if escalate:
        developer_message = (
            f"{sprint}: دور اصلاح {refinement_rounds} آخرین دور است. برنامه شما "
            "در حال اصلاح می‌ماند و مدیر تصمیم نهایی تأیید/ویرایش/لغو را می‌گیرد. "
            f"یادداشت مدیر: {note}"
        )
    else:
        developer_message = (
            f"{sprint}: برنامه شما برای اصلاح بازگردانده شد (دور {round_number}، "
            f"اصلاح {refinement_rounds} از "
            f"{review_engine.MAX_REFINEMENT_ROUNDS}). یادداشت مدیر: {note}. تسک‌ها را "
            "به‌روز کنید و دوباره بفرستید."
        )
    notice = (
        f"{admin} بازگرداند {developer} · دور {round_number} · "
        f"اصلاح {refinement_rounds}"
        + (" · سقف اصلاح ارجاع شد" if escalate else "")
        + f": {note}"
    )
    _decision_notice(record, review_id=target.get("review_id"), at=at, text=notice)
    notification = {
        "audience": "developer",
        "channel": "dm",
        "recipient": developer,
        "kind": "review_sent_back",
        "round": round_number,
        "refinement_rounds": refinement_rounds,
        "note": note,
        "escalated": bool(escalate),
        "task_ids": ids,
        "text": developer_message,
    }
    return {
        "developer": developer,
        "review_id": target.get("review_id"),
        "round": round_number,
        "refinement_rounds": refinement_rounds,
        "note": note,
        "escalated": bool(escalate),
        "task_ids": ids,
        "developer_message": developer_message,
        "notification": notification,
        "batch_state": target.get("state"),
    }


def send_back(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    developer: str,
    note: str,
    base_revision: int | None = None,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    admin_name = rbac.require_admin(admin, env)
    _state, effective_dry_run = feature.gate(vault, dry_run)
    text = str(note or "").strip()
    if not text:
        raise UsageError("--note is required to send a batch back", details={"note": note})
    context = sprint_context(vault, sprint, config_path=config_path)
    sprint_name = str(context["name"])
    moment = parse_now(now_value, context["timezone"])
    developer_name = rbac.normalize(developer)
    if not developer_name:
        raise UsageError("--developer must not be empty", details={"developer": developer})
    path = review_path(vault, sprint_name)
    record = load_review(path)
    if record is None:
        raise TaskError(
            _no_review(sprint_name),
            code=REVIEW_NOT_FOUND,
            details={"path": str(path)},
        )
    batch, reason = _open_batch(record, developer_name)
    if reason == "missing":
        raise TaskError(
            language.failure(
                f"`{developer_name}` در بازبینی `{sprint_name}` دسته‌ای ندارد",
                "با `review status` دسته‌های باز را ببینید",
            ),
            code=REVIEW_BATCH_NOT_FOUND,
            details={"path": str(path), "developer": developer_name},
        )
    if reason is not None:
        raise TaskError(
            _already_decided(f"دسته `{developer_name}`", reason),
            code="ALREADY_DECIDED",
            details={"path": str(path), "developer": developer_name, "winner": reason},
        )
    if (batch.get("escalation") or {}).get("reason") == "round_cap":
        raise TaskError(
            _already_decided(f"دسته `{developer_name}`", "escalated"),
            code="ALREADY_DECIDED",
            details={"path": str(path), "developer": developer_name, "winner": "escalated"},
        )
    draft_file = draft_commands.draft_path(vault, sprint_name, developer_name)
    metadata, _body = draft_commands.load_draft(draft_file)
    capture_commands.check_base_revision(metadata, draft_file, base_revision)
    _verify_batch(metadata, batch, path=draft_file)
    round_number = int(batch.get("round") or 1)
    refinement_rounds = _next_refinement(metadata)
    escalate = _escalates(batch, refinement_rounds)
    at = model.now_iso()

    if effective_dry_run:
        planned_metadata = copy.deepcopy(metadata)
        planned_record = copy.deepcopy(record)
        planned_batch = (
            _record_batch(planned_record, batch.get("review_id")) or planned_record["batches"][0]
        )
        outcome = _apply_send_back(
            planned_record,
            planned_metadata,
            planned_batch,
            admin=admin_name,
            at=at,
            note=text,
            escalate=escalate,
            refinement_rounds=refinement_rounds,
            sprint=sprint_name,
        )
        return envelope.ok(
            f"اجرای آزمایشی: {developer_name} · {sprint_name} بازگردانده می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "send_back_batch",
                        "path": str(draft_file),
                        "review_path": str(path),
                        "review_id": batch.get("review_id"),
                        "round": round_number,
                        "refinement_rounds": refinement_rounds,
                        "escalated": escalate,
                        "task_ids": outcome["task_ids"],
                    }
                ]
            },
            data={**outcome, "path": str(draft_file), "revision": planned_metadata.get("revision")},
        )

    with locking.lock_for(draft_file):
        record = load_review(path)
        if record is None:
            raise TaskError(
                _no_review(sprint_name),
                code=REVIEW_NOT_FOUND,
                details={"path": str(path)},
            )
        batch, reason = _open_batch(record, developer_name)
        if reason is not None:
            raise TaskError(
                _already_decided(f"دسته `{developer_name}`", reason),
                code="ALREADY_DECIDED" if reason != "missing" else REVIEW_BATCH_NOT_FOUND,
                details={"path": str(path), "developer": developer_name, "winner": reason},
            )
        if (batch.get("escalation") or {}).get("reason") == "round_cap":
            raise TaskError(
                _already_decided(f"دسته `{developer_name}`", "escalated"),
                code="ALREADY_DECIDED",
                details={"path": str(path), "developer": developer_name, "winner": "escalated"},
            )
        metadata, _body = draft_commands.load_draft(draft_file)
        capture_commands.check_base_revision(metadata, draft_file, base_revision)
        _verify_batch(metadata, batch, path=draft_file)
        round_number = int(batch.get("round") or 1)
        refinement_rounds = _next_refinement(metadata)
        escalate = _escalates(batch, refinement_rounds)
        outcome = _apply_send_back(
            record,
            metadata,
            batch,
            admin=admin_name,
            at=at,
            note=text,
            escalate=escalate,
            refinement_rounds=refinement_rounds,
            sprint=sprint_name,
        )
        report = model.validate_draft(metadata)
        if not report.valid:
            raise TaskError(
                _invalid_draft("بازگرداندن"),
                code="DRAFT_INVALID",
                details={"path": str(draft_file), **report.to_data()},
            )
        draft_commands.save_draft(draft_file, metadata)
        record["updated_at"] = model.now_iso()
        save_review(path, record)

    diagnostics.log(
        "review.sent_back",
        sprint=sprint_name,
        developer=developer_name,
        round=round_number,
        refinement_rounds=refinement_rounds,
        escalated=escalate,
    )
    data = {
        **outcome,
        "path": str(draft_file),
        "revision": metadata.get("revision"),
        "review_path": str(path),
    }
    notice_payload = {
        "action": "send-back",
        "review_id": outcome.get("review_id"),
        "admin": admin_name,
        "developer": developer_name,
        "at": _iso(moment),
        "note": text,
        "round": round_number,
        "refinement_rounds": refinement_rounds,
        "cap": review_engine.MAX_REFINEMENT_ROUNDS,
        "escalated": bool(escalate),
        "task_ids": outcome.get("task_ids") or [],
    }
    if _self_consent_roles(
        admin_name,
        developer=developer_name,
        tasks=_batch_task_rows(metadata, batch),
    ):
        notice = skip_decision_notice(
            vault,
            context=context,
            developer=developer_name,
            payload=notice_payload,
            at=moment,
            reason="self_decision",
        )
    else:
        notice = deliver_decision_notice(
            vault,
            context=context,
            developer=developer_name,
            payload=notice_payload,
            at=moment,
            env=env,
        )
    data["notice"] = {
        key: notice.get(key)
        for key in ("status", "key", "due_at", "sent_at", "message_id")
    }
    notice_warnings = _notice_warnings(notice, developer_name)
    if notice.get("status") != "skipped":
        _log_notice_text(
            vault,
            path,
            review_id=outcome.get("review_id"),
            at=at,
            text=review_engine.render_decision_notice(
                {**notice_payload, "sprint": sprint_name}
            ),
        )
    if escalate:
        return envelope.failure(
            "REFINEMENT_CAP_REACHED",
            f"{developer_name} · {sprint_name}: بازگردانده شد و دور اصلاح "
            f"{refinement_rounds} به سقف رسید؛ دسته برای تصمیم نهایی مدیر ارجاع شد"
            + _notice_clause(notice, developer_name),
            details={
                "developer": developer_name,
                "review_id": batch.get("review_id"),
                "round": round_number,
                "refinement_rounds": refinement_rounds,
                "cap": review_engine.MAX_REFINEMENT_ROUNDS,
                "escalated": True,
            },
            data=data,
            warnings=notice_warnings,
        )
    return envelope.ok(
        f"{developer_name} · {sprint_name} بازگردانده شد · دور {round_number} "
        f"(اصلاح {refinement_rounds} از {review_engine.MAX_REFINEMENT_ROUNDS})"
        + _notice_clause(notice, developer_name),
        data=data,
        warnings=notice_warnings,
    )


def _apply_cancel_task(
    vault: Path,
    context: Mapping[str, Any],
    metadata: dict[str, Any],
    record: dict[str, Any],
    batch: Mapping[str, Any],
    *,
    task_id: str,
    reason: str,
    admin: str,
    at: str,
    config_path: str | None,
) -> dict[str, Any]:
    task = intake.find_task(metadata, task_id)
    if task is None:
        raise TaskError(
            language.failure(
                f"تسک `{task_id}` در این پیش‌نویس نیست",
                "شناسه تسک را بررسی کنید و دوباره بفرستید",
            ),
            code="TASK_NOT_FOUND",
            details={"task_id": task_id},
        )
    task["state"] = "cancelled"
    task["updated_at"] = at
    task["updated_by"] = admin
    capture_commands.audit(
        metadata,
        actor=admin,
        role="manager",
        action="task.cancelled",
        task_id=task_id,
        detail=reason,
    )
    review = metadata.get("review") if isinstance(metadata.get("review"), dict) else {}
    review["open_batch"] = [
        str(item) for item in review.get("open_batch") or [] if str(item) != task_id
    ]
    metadata["review"] = review
    _recompute_capacity(vault, context, metadata, config_path=config_path, actor=admin)
    capture_commands.finish(metadata, actor=admin, material_change=False)
    target = _record_batch(record, batch.get("review_id"))
    if target is None:
        target = dict(batch)
        record.setdefault("batches", []).append(target)
    for item in target.get("tasks") or []:
        if isinstance(item, dict) and str(item.get("id")) == task_id:
            item["decision"] = "cancelled"
    remaining = [
        str(item.get("id"))
        for item in target.get("tasks") or []
        if isinstance(item, Mapping)
        and item.get("decision") not in ("cancelled", "expired")
    ]
    target, bundle = _rebuild_batch_bundle(metadata, record, target)
    review = metadata.get("review") if isinstance(metadata.get("review"), dict) else {}
    if not remaining:
        target["decision"] = "cancelled"
        target["decided_by"] = admin
        target["decided_at"] = at
        target["notes"] = reason
        target["state"] = "closed"
        review.update(
            {
                "open_batch": [],
                "last_decision": "cancelled",
                "last_reviewed_by": admin,
                "last_reviewed_at": at,
            }
        )
        metadata["review"] = review
    else:
        target["state"] = _batch_state(metadata, target)
    notice = (
        f"{admin} لغو کرد {task_id}: {reason}"
        + ("؛ دسته بسته شد" if not remaining else "")
    )
    _decision_notice(record, review_id=target.get("review_id"), at=at, text=notice)
    return {
        "task_id": task_id,
        "reason": reason,
        "remaining": remaining,
        "review_id": target.get("review_id"),
        "plan_version": bundle["plan_version"],
        "batch_state": target.get("state"),
        "closed": not remaining,
        "target": target,
    }


def cancel_task(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    task_id: str,
    reason: str,
    base_revision: int | None = None,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    admin_name = rbac.require_admin(admin, env)
    _state, effective_dry_run = feature.gate(vault, dry_run)
    text = str(reason or "").strip()
    if not text:
        raise UsageError("--reason is required to cancel a task", details={"reason": reason})
    context = sprint_context(vault, sprint, config_path=config_path)
    sprint_name = str(context["name"])
    moment = parse_now(now_value, context["timezone"])
    path = review_path(vault, sprint_name)
    record = load_review(path)
    if record is None:
        raise TaskError(
            _no_review(sprint_name),
            code=REVIEW_NOT_FOUND,
            details={"path": str(path)},
        )
    batch, reason_code = _find_open_batch_for_task(record, task_id)
    if reason_code == "missing":
        raise TaskError(
            language.failure(
                f"تسک `{task_id}` در بازبینی `{sprint_name}` نیست",
                "شناسه تسک را بررسی کنید یا با `review show` دسته‌ها را ببینید",
            ),
            code=REVIEW_BATCH_NOT_FOUND,
            details={"path": str(path), "task_id": task_id},
        )
    if reason_code is not None:
        raise TaskError(
            _already_decided(f"دسته حاوی `{task_id}`", reason_code),
            code="ALREADY_DECIDED",
            details={"path": str(path), "task_id": task_id, "winner": reason_code},
        )
    developer = rbac.normalize(batch.get("developer"))
    draft_file = draft_commands.draft_path(vault, sprint_name, developer)
    metadata, _body = draft_commands.load_draft(draft_file)
    capture_commands.check_base_revision(metadata, draft_file, base_revision)
    _verify_batch(metadata, batch, path=draft_file)
    at = model.now_iso()

    if effective_dry_run:
        planned_metadata = copy.deepcopy(metadata)
        planned_record = copy.deepcopy(record)
        planned_batch = (
            _record_batch(planned_record, batch.get("review_id")) or planned_record["batches"][0]
        )
        outcome = _apply_cancel_task(
            vault,
            context,
            planned_metadata,
            planned_record,
            planned_batch,
            task_id=task_id,
            reason=text,
            admin=admin_name,
            at=at,
            config_path=config_path,
        )
        return envelope.ok(
            f"اجرای آزمایشی: {task_id} لغو می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "cancel_task",
                        "path": str(draft_file),
                        "review_path": str(path),
                        "review_id": batch.get("review_id"),
                        "task_id": task_id,
                        "remaining": outcome["remaining"],
                    }
                ]
            },
            data={
                key: outcome[key]
                for key in ("task_id", "reason", "remaining", "review_id", "plan_version", "batch_state", "closed")
            }
            | {"path": str(draft_file), "revision": planned_metadata.get("revision")},
        )

    with locking.lock_for(draft_file):
        record = load_review(path)
        if record is None:
            raise TaskError(
                _no_review(sprint_name),
                code=REVIEW_NOT_FOUND,
                details={"path": str(path)},
            )
        batch, reason_code = _find_open_batch_for_task(record, task_id)
        if reason_code is not None:
            raise TaskError(
                _already_decided(f"دسته حاوی `{task_id}`", reason_code),
                code="ALREADY_DECIDED" if reason_code != "missing" else REVIEW_BATCH_NOT_FOUND,
                details={"path": str(path), "task_id": task_id, "winner": reason_code},
            )
        metadata, _body = draft_commands.load_draft(draft_file)
        capture_commands.check_base_revision(metadata, draft_file, base_revision)
        _verify_batch(metadata, batch, path=draft_file)
        outcome = _apply_cancel_task(
            vault,
            context,
            metadata,
            record,
            batch,
            task_id=task_id,
            reason=text,
            admin=admin_name,
            at=at,
            config_path=config_path,
        )
        report = model.validate_draft(metadata)
        if not report.valid:
            raise TaskError(
                _invalid_draft("لغو"),
                code="DRAFT_INVALID",
                details={"path": str(draft_file), **report.to_data()},
            )
        draft_commands.save_draft(draft_file, metadata)
        record["updated_at"] = model.now_iso()
        save_review(path, record)

    diagnostics.log(
        "task.cancelled",
        sprint=sprint_name,
        task_id=task_id,
        admin=admin_name,
        empty=not outcome["remaining"],
    )
    notice_payload = {
        "action": "cancel-task",
        "review_id": outcome.get("review_id"),
        "admin": admin_name,
        "developer": developer,
        "at": _iso(moment),
        "task_id": task_id,
        "reason": text,
        "remaining": outcome.get("remaining") or [],
        "closed": bool(outcome.get("closed")),
    }
    if _self_consent_roles(
        admin_name,
        developer=developer,
        tasks=_batch_task_rows(metadata, batch),
    ):
        notice = skip_decision_notice(
            vault,
            context=context,
            developer=developer,
            payload=notice_payload,
            at=moment,
            reason="self_decision",
        )
    else:
        notice = deliver_decision_notice(
            vault,
            context=context,
            developer=developer,
            payload=notice_payload,
            at=moment,
            env=env,
        )
    if notice.get("status") != "skipped":
        _log_notice_text(
            vault,
            path,
            review_id=outcome.get("review_id"),
            at=at,
            text=review_engine.render_decision_notice(
                {**notice_payload, "sprint": sprint_name}
            ),
        )
    data = {
        key: outcome[key]
        for key in ("task_id", "reason", "remaining", "review_id", "plan_version", "batch_state", "closed")
    } | {
        "path": str(draft_file),
        "revision": metadata.get("revision"),
        "review_path": str(path),
        "notice": {
            key: notice.get(key)
            for key in ("status", "key", "due_at", "sent_at", "message_id")
        },
    }
    return envelope.ok(
        f"{task_id} لغو شد · {sprint_name}"
        + ("؛ دسته بسته شد" if not outcome["remaining"] else "")
        + _notice_clause(notice, developer),
        data=data,
        warnings=_notice_warnings(notice, developer),
    )


def _pending_assignments(
    vault: Path, sprint_name: str
) -> list[dict[str, Any]]:
    """Manager-assigned tasks still waiting for assignee confirmation."""
    pending: list[dict[str, Any]] = []
    for draft_file in draft_paths(vault, sprint_name):
        metadata, _body = draft_commands.load_draft(draft_file)
        ids = []
        for task in metadata.get("tasks") or []:
            if not isinstance(task, Mapping):
                continue
            if task.get("origin") != "manager-assigned":
                continue
            if task.get("state") != "drafting":
                continue
            confirmation = task.get("assignee_confirmation")
            state = (
                confirmation.get("state")
                if isinstance(confirmation, Mapping)
                else None
            )
            if state == "pending":
                ids.append(str(task.get("id")))
        if ids:
            pending.append(
                {
                    "developer": rbac.normalize(
                        metadata.get("developer") or draft_file.stem
                    ),
                    "path": draft_file,
                    "task_ids": ids,
                }
            )
    return pending


def expire(
    vault: Path,
    *,
    sprint: str,
    now_value: str | None = None,
    dry_run: bool = False,
    config_path: str | None = None,
) -> envelope.Envelope:
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    sprint_name = str(context["name"])
    path = review_path(vault, sprint_name)
    record = load_review(path)
    pending = _pending_assignments(vault, sprint_name)
    moment = parse_now(now_value, context["timezone"])
    at = _iso(moment)
    open_batches = [
        batch
        for batch in (record or {}).get("batches") or []
        if isinstance(batch, Mapping) and batch.get("decision") is None
    ]
    data = {
        "sprint": sprint_name,
        "review_path": str(path) if record is not None else None,
        "expired": [],
        "tasks": [],
        "now": at,
        "end_date": context["end_date"].isoformat(),
    }
    if not open_batches and not pending:
        return envelope.ok(
            f"{sprint_name} تأیید تصمیم‌نشده‌ای برای انقضا ندارد", data=data
        )
    if moment.date() <= context["end_date"]:
        data["skipped"] = "before_close"
        return envelope.ok(
            f"{sprint_name} هنوز به پایان نرسیده؛ هیچ تأییدی منقضی نشد", data=data
        )

    planned = [
        {
            "action": "expire_batch",
            "review_id": batch.get("review_id"),
            "developer": batch.get("developer"),
            "task_ids": [
                item.get("id")
                for item in batch.get("tasks") or []
                if isinstance(item, Mapping) and item.get("decision") not in ("cancelled", "expired")
            ],
            "path": str(
                draft_commands.draft_path(
                    vault, sprint_name, rbac.normalize(batch.get("developer"))
                )
            ),
        }
        for batch in open_batches
    ]
    planned.extend(
        {
            "action": "expire_manager_assigned",
            "developer": item["developer"],
            "task_ids": item["task_ids"],
            "path": str(item["path"]),
        }
        for item in pending
    )
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: {len(planned)} مورد تأیید منقضی می‌شد · {sprint_name}",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": planned},
            data={**data, "planned": planned},
        )

    expired_ids: list[str] = []
    expired_tasks: list[str] = []
    expired_by_developer: dict[str, dict[str, Any]] = {}
    for batch in open_batches:
        developer = rbac.normalize(batch.get("developer"))
        draft_file = draft_commands.draft_path(vault, sprint_name, developer)
        target = _record_batch(record, batch.get("review_id"))
        if target is None:
            continue
        with locking.lock_for(draft_file):
            if draft_file.is_file():
                metadata, _body = draft_commands.load_draft(draft_file)
                ids = review_engine.apply_expire(metadata, target, at=at, reason="consent_expired")
                report = model.validate_draft(metadata)
                if not report.valid:
                    raise TaskError(
                        _invalid_draft("انقضا"),
                        code="DRAFT_INVALID",
                        details={"path": str(draft_file), **report.to_data()},
                    )
                draft_commands.save_draft(draft_file, metadata)
            else:
                ids = [str(item.get("id")) for item in target.get("tasks") or []]
        target["decision"] = "expired"
        target["decided_by"] = "scheduler"
        target["decided_at"] = at
        target["notes"] = "consent expired at sprint close"
        target["state"] = "closed"
        for item in target.get("tasks") or []:
            if isinstance(item, dict):
                item["decision"] = "expired"
        expired_ids.append(str(target.get("review_id")))
        expired_tasks.extend(ids)
        group = expired_by_developer.setdefault(
            developer,
            {
                "task_ids": [],
                "hours": 0.0,
                "overload": False,
                "review_ids": [],
                "assignee_task_ids": [],
            },
        )
        group["review_ids"].append(str(target.get("review_id")))
        group["task_ids"].extend(str(item) for item in ids)
        for task in target.get("tasks") or []:
            if not isinstance(task, Mapping):
                continue
            hours = task.get("hours")
            if isinstance(hours, (int, float)) and not isinstance(hours, bool):
                group["hours"] += float(hours)
        if _paused_batch(batch):
            group["overload"] = True

    assignments_expired = 0
    for item in pending:
        draft_file = item["path"]
        with locking.lock_for(draft_file):
            metadata, _body = draft_commands.load_draft(draft_file)
            expired = review_engine.apply_assignment_expire(
                metadata, item["task_ids"], at=at, reason="consent_expired"
            )
            if not expired:
                continue
            report = model.validate_draft(metadata)
            if not report.valid:
                raise TaskError(
                    _invalid_draft("انقضا"),
                    code="DRAFT_INVALID",
                    details={"path": str(draft_file), **report.to_data()},
                )
            draft_commands.save_draft(draft_file, metadata)
            expired_tasks.extend(expired)
            assignments_expired += len(expired)
            pending_group = expired_by_developer.setdefault(
                item["developer"],
                {
                    "task_ids": [],
                    "hours": 0.0,
                    "overload": False,
                    "review_ids": [],
                    "assignee_task_ids": [],
                },
            )
            pending_group["assignee_task_ids"].extend(str(task) for task in expired)

    if record is not None:
        record["updated_at"] = model.now_iso()
        with locking.lock_for(path):
            save_review(path, record)
    warnings: list[str] = []
    notified: dict[str, str] = {}
    notices: list[dict[str, Any]] = []
    if expired_by_developer and not effective_dry_run:
        notices, notice_warnings = _notify_expiry(
            vault,
            sprint_name=sprint_name,
            context=context,
            expired=expired_by_developer,
            path=path,
            at=moment,
        )
        notified = {str(item["developer"]): str(item["status"]) for item in notices}
        warnings.extend(notice_warnings)
    diagnostics.log(
        "review.expired",
        sprint=sprint_name,
        batches=len(expired_ids),
        assignments=assignments_expired,
    )
    return envelope.ok(
        f"{len(expired_ids)} دسته بی‌تصمیم و "
        f"{len(expired_tasks)} تسک منقضی شد · {sprint_name}",
        data={
            **data,
            "expired": expired_ids,
            "tasks": expired_tasks,
            "notified": notified,
            "notices": notices,
        },
        warnings=warnings,
    )


def _notify_expiry(
    vault: Path,
    *,
    sprint_name: str,
    context: Mapping[str, Any],
    expired: Mapping[str, Mapping[str, Any]],
    path: Path,
    at: datetime,
) -> tuple[list[dict[str, Any]], list[str]]:
    """One grouped DM per developer; a failed notice is a warning, not a rollback.

    The post-expiry notice is always deferred to the next eligible window: in
    particular the 00:05 close tick never messages anyone at midnight. The row
    is keyed ``<review_id>:expired`` so the sweep delivers it exactly once.
    """
    notices: list[dict[str, Any]] = []
    warnings: list[str] = []
    for developer in sorted(expired):
        group = expired[developer]
        review_ids = [str(item) for item in group.get("review_ids") or []]
        review_id = review_ids[0] if review_ids else f"{sprint_name}:{developer}:assigned"
        payload = {
            "action": "expired",
            "review_id": review_id,
            "developer": developer,
            "at": _iso(at),
            "task_ids": [str(item) for item in group.get("task_ids") or []],
            "assignee_task_ids": [
                str(item) for item in group.get("assignee_task_ids") or []
            ],
            "hours": group.get("hours"),
            "overload": bool(group.get("overload")),
            "close_date": context["end_date"].isoformat(),
        }
        notice = deliver_decision_notice(
            vault,
            context=context,
            developer=developer,
            payload=payload,
            at=at,
            force_defer=True,
        )
        notice["developer"] = developer
        notices.append(notice)
        warnings.extend(_notice_warnings(notice, developer))
        _log_notice_text(
            vault,
            path,
            review_id=review_id,
            at=_iso(at),
            text=review_engine.render_decision_notice(
                {**payload, "sprint": sprint_name}
            ),
        )
    return notices, warnings


# ── read-only and exemption ─────────────────────────────────────────────────


def show(
    vault: Path,
    *,
    sprint: str,
    developer: str | None = None,
    actor: str | None = None,
    now_value: str | None = None,
) -> envelope.Envelope:
    context = sprint_context(vault, sprint)
    path = review_path(vault, str(context["name"]))
    record = load_review(path)
    if record is None:
        raise TaskError(
            _no_review(str(context["name"])),
            code=REVIEW_NOT_FOUND,
            details={"path": str(path)},
        )
    now = parse_now(now_value, context["timezone"])
    data = _record_data(path, record)
    data["record"] = record
    data["notified"] = _notified_section(vault, str(context["name"]), record)
    data["proposals"] = _proposal_rows(context, record, now=now)
    data["developers"] = [
        item.to_data()
        for item in _evaluate(
            load_drafts(vault, str(context["name"])),
            _candidate_developers(
                vault, str(context["name"]), load_drafts(vault, str(context["name"]))
            ),
            exempt=_exempt_developers(load_exemptions(vault, str(context["name"]))),
        )
    ]
    if developer:
        target = rbac.normalize(developer)
        data["developers"] = [
            item for item in data["developers"] if item.get("developer") == target
        ]
    return envelope.ok(
        f"بازبینی مدیر برای {context['name']}: {data['open_batches']} دسته باز",
        data=data,
    )


def status(
    vault: Path,
    *,
    sprint: str,
    actor: str | None = None,
    now_value: str | None = None,
) -> envelope.Envelope:
    context = sprint_context(vault, sprint)
    path = review_path(vault, str(context["name"]))
    record = load_review(path)
    if record is None:
        raise TaskError(
            _no_review(str(context["name"])),
            code=REVIEW_NOT_FOUND,
            details={"path": str(path)},
        )
    now = parse_now(now_value, context["timezone"])
    data = _record_data(path, record)
    primary = data.get("primary_report") or {}
    data["status"] = "awaiting_decision" if data["open_batches"] else "decided"
    data["sent"] = bool(primary.get("message_id"))
    data["message_id"] = primary.get("message_id")
    data["permalink"] = primary.get("permalink")
    data["proposals"] = _proposal_rows(context, record, now=now)
    data["unsent_notices"] = _unsent_notices(vault, str(context["name"]), now=now)
    return envelope.ok(
        f"{context['name']}: {data['open_batches']} باز، "
        f"{data['accepted_batches']} تأییدشده، {len(data['exceptions'])} استثنا",
        data=data,
    )


def exempt(
    vault: Path,
    *,
    sprint: str,
    admin: str,
    developer: str,
    reason: str,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    admin_name = rbac.require_admin(admin, env)
    _state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint)
    sprint_name = str(context["name"])
    target = rbac.normalize(developer)
    if not target:
        raise UsageError("--developer must not be empty", details={"developer": developer})
    text = str(reason or "").strip()
    if not text:
        raise UsageError("--reason must not be empty", details={"reason": reason})
    path = exemptions_path(vault, sprint_name)
    entry = {
        "developer": target,
        "reason": text,
        "exempted_by": admin_name,
        "exempted_at": model.now_iso(),
        "active": True,
    }
    document = load_exemptions(vault, sprint_name)
    entries = [
        item
        for item in document.get("exemptions") or []
        if isinstance(item, Mapping) and rbac.normalize(item.get("developer")) != target
    ]
    entries.append(entry)
    document = {"schema_version": 1, "sprint": sprint_name, "exemptions": entries}

    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: {target} از بازبینی معاف می‌شد · {sprint_name}",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": [{"action": "exempt", "path": str(path), "entry": entry}]},
            data={"path": str(path), "exemption": entry},
        )

    with locking.lock_for(path):
        _save_exemptions(vault, sprint_name, document)
    diagnostics.log("review.exempted", sprint=sprint_name, developer=target, admin=admin_name)
    return envelope.ok(
        f"{target} از بازبینی مدیر معاف شد · {sprint_name}",
        data={"path": str(path), "exemption": entry},
    )
