"""``request create``, ``accept``, ``counter``, ``accept-counter``, ``decline``,
``withdraw``, and ``status`` for peer requests.

A peer request is a proposal in the creator's Draft, never a Task. This command
layer owns identity, the sprint context, the records and their locks, the dedup
search and log append, the target DM, audit entries, revisions, and the two-Draft
acceptance write. The shapes and rules live in :mod:`tasklib.peer`.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from .. import (
    capacity as capacity_engine,
    checkpoint,
    configfile,
    dedup,
    envelope,
    feature,
    intake,
    language,
    locking,
    model,
    notify,
    peer,
    plan as plan_engine,
    rbac,
    refusals,
)
from ..errors import TaskError, Unauthorized, UsageError
from ..transports import mattermost
from . import capture
from . import capacity as capacity_commands
from . import draft as draft_commands
from . import review as review_commands

SKILL = "task-intake"
DEDUP_CHOICES = ("new", "cancel")
FORMULA = (
    "hours_per_day * (workdays - ceremony_days) "
    "- declared_off_hours - holiday_hours"
)


# ── Sprint context ──────────────────────────────────────────────────────────


def _raw_sprint(vault: Path, name: str) -> Mapping[str, Any]:
    for sprint in draft_commands._registry_sprints(vault) or []:
        if str(sprint.get("name") or "") == name:
            return sprint
    return {}


def _date(value: Any, field: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise TaskError(
            language.failure(
                f"تاریخ `{field}` این اسپرینت معتبر نیست (`{value}`)",
                "از مدیر بخواهید رجیستری اسپرینت را اصلاح کند",
            ),
            code="SPRINT_NOT_REGISTERED",
            details={"field": field, "value": value},
        ) from exc


def sprint_context(vault: Path, sprint: str, *, config_path: str | None = None) -> dict[str, Any]:
    """The sprint window, calendar, timezone, method, and status.

    Unlike the review flow this does not refuse a Kanban sprint: the peer flow
    needs to cancel open requests when a sprint switches method.
    """
    name = draft_commands._safe_sprint_name(sprint)
    raw = _raw_sprint(vault, name)
    if not raw:
        candidates = [
            str(item.get("name"))
            for item in draft_commands._registry_sprints(vault) or []
            if item.get("name")
        ]
        raise TaskError(
            language.failure(
                f"اسپرینت `{name}` در رجیستری نیست",
                "نام اسپرینت را بررسی کنید یا از مدیر بخواهید آن را ثبت کند",
            ),
            code="SPRINT_NOT_REGISTERED",
            details={"sprint": name, "candidates": candidates},
        )
    config_file = capacity_engine.resolve_config_path(vault, config_path)
    config = capacity_engine.load_config(config_file)
    calendar = capacity_engine.load_calendar(vault, name)
    timezone_name = configfile.sprint_timezone_name(
        vault, str(raw.get("timezone") or "").strip() or None, config_file
    )
    holidays: list[date] = []
    for entry in calendar.team_holidays or []:
        if not isinstance(entry, Mapping):
            continue
        try:
            holidays.append(date.fromisoformat(str(entry.get("date"))))
        except (TypeError, ValueError):
            continue
    number = raw.get("number")
    return {
        "name": name,
        "number": number if isinstance(number, int) and not isinstance(number, bool) else None,
        "start_date": _date(raw.get("start_date"), "start_date"),
        "end_date": _date(raw.get("end_date"), "end_date"),
        "method": str(raw.get("method") or "scrum").strip().lower(),
        "status": str(raw.get("status") or "").strip().lower(),
        "timezone_name": timezone_name,
        "timezone": ZoneInfo(timezone_name),
        "config": config,
        "calendar": calendar,
        "workdays": tuple(calendar.workdays or config.workdays),
        "holidays": holidays,
    }


def _require_scrum(context: Mapping[str, Any]) -> None:
    if context["method"] != "scrum":
        raise TaskError(
            language.failure(
                f"اسپرینت `{context['name']}` به روش `{context['method']}` است",
                "جریان درخواست همتا فقط برای اسپرینت‌های Scrum کار می‌کند",
            ),
            code="SPRINT_NOT_SCRUM",
            details={"sprint": context["name"], "method": context["method"]},
        )


def _require_sprint_open(context: Mapping[str, Any], *, action: str) -> None:
    """D9: a completed sprint accepts no request transition and creates no task."""
    status = str(context.get("status") or "").strip().lower()
    if status == "completed":
        raise TaskError(
            language.failure(
                f"اسپرینت `{context['name']}` بسته شده است",
                f"`request {action}` در اسپرینت بسته ممکن نیست؛ برای اسپرینت بعد درخواست تازه‌ای بسازید",
            ),
            code="SPRINT_CLOSED",
            details={
                "sprint": context["name"],
                "status": status,
                "action": action,
                "next": "درخواست بسته می‌ماند؛ برای اسپرینت بعد درخواست تازه‌ای بسازید",
            },
        )


def _now(context: Mapping[str, Any], value: str | None) -> datetime:
    return review_commands.parse_now(value, context["timezone"])


def _grace_timezone(vault: Path, context: Mapping[str, Any] | None, config_path: str | None) -> Any:
    if context is not None:
        return context["timezone"]
    config_file = capacity_engine.resolve_config_path(vault, config_path)
    name = configfile.sprint_timezone_name(vault, None, config_file)
    return ZoneInfo(name)


# ── Identity, mapping, and targets ──────────────────────────────────────────


def _mapping(vault: Path) -> dict[str, dict[str, Any]]:
    return draft_commands.load_team_mapping(vault)


def _resolve_target(mapping: Mapping[str, Mapping[str, Any]], raw: str | None) -> str:
    value = rbac.normalize(raw)
    if not value:
        raise UsageError("--target is required", details={"accepted": "a mapped username"})
    if value in mapping:
        return value
    lowered = str(raw or "").strip().lower()
    for username, entry in mapping.items():
        if str(entry.get("display_name") or "").strip().lower() == lowered:
            return username
    candidates = draft_commands._candidate_names(mapping, str(raw))
    problem = f"‹{raw}› در نگاشت تیم پیدا نشد"
    if candidates:
        problem += f" (نزدیک‌ترین‌ها: {', '.join(candidates)})"
    raise TaskError(
        language.failure(
            problem,
            "نام کاربری Mattermost خود را بررسی کنید یا به ادمین بگویید",
        ),
        code="UNKNOWN_ASSIGNEE",
        details={
            "assignee": str(raw),
            "candidates": candidates,
            "authority": "team-mapping.yaml",
        },
    )


def _exempt_developers(vault: Path, sprint: str) -> set[str]:
    document = review_commands.load_exemptions(vault, sprint)
    names: set[str] = set()
    for entry in document.get("exemptions") or []:
        if not isinstance(entry, Mapping) or entry.get("active", True) is False:
            continue
        name = rbac.normalize(entry.get("developer"))
        if name:
            names.add(name)
    return names


def _load_request(
    vault: Path, sprint: str, request_id: str
) -> tuple[str, Path, dict[str, Any], Mapping[str, Any]]:
    creator = peer.creator_of(request_id)
    if not creator or not str(request_id).rsplit("-R", 1)[-1].isdigit():
        raise TaskError(
            language.failure(
                f"`{request_id}` شناسه درخواست همتا نیست",
                "شناسه به شکل `<creator>-R<n>` است، برای نمونه `jane.doe-R1`؛ شناسه درست را وارد کنید",
            ),
            code="REQUEST_NOT_FOUND",
            details={"request_id": request_id},
        )
    path = draft_commands.draft_path(vault, sprint, creator)
    if not path.is_file():
        raise TaskError(
            language.failure(
                f"درخواست همتا `{request_id}` در این اسپرینت نیست",
                "نام اسپرینت و شناسه درخواست را بررسی کنید",
            ),
            code="REQUEST_NOT_FOUND",
            details={"request_id": request_id, "path": str(path)},
        )
    metadata, _body = draft_commands.load_draft(path)
    request = peer.find_request(metadata, request_id)
    if request is None:
        raise TaskError(
            language.failure(
                f"درخواست همتا `{request_id}` در پیش‌نویس سازنده نیست",
                "شناسه را با `request status` بررسی کنید",
            ),
            code="REQUEST_NOT_FOUND",
            details={"request_id": request_id, "path": str(path)},
        )
    return creator, path, metadata, request


def _actor_is(name: str, expected: str, code: str, message: str, *, reason: str) -> None:
    if name != expected:
        raise Unauthorized(
            message,
            code=code,
            details={"reason": reason, "actor": name, "expected": expected},
        )


def _reason_codes() -> str:
    return "، ".join(f"`{code}`" for code in peer.DECLINE_REASONS)


def _reason_required() -> TaskError:
    return TaskError(
        language.failure(
            "برای رد یک درخواست همتا باید کد دلیل بفرستید",
            f"یکی از کدهای {_reason_codes()} را با `--reason-code` بفرستید",
        ),
        code="REQUEST_DECLINE_REASON_REQUIRED",
        details={"accepted": list(peer.DECLINE_REASONS), "field": "reason_code"},
    )


def _reason_unknown(code: str) -> TaskError:
    return TaskError(
        language.failure(
            "کد دلیلی که فرستادید در فهرست نیست",
            f"یکی از کدهای {_reason_codes()} را با `--reason-code` بفرستید",
        ),
        code="REQUEST_DECLINE_REASON_UNKNOWN",
        details={"accepted": list(peer.DECLINE_REASONS), "value": code},
    )


def _not_open(request_id: object, state: object, action: str) -> TaskError:
    """One request state refusal: the state, then the one thing to do next."""
    return TaskError(
        language.failure(
            f"درخواست همتا `{request_id}` در وضعیت `{state}` است",
            f"{action} در این وضعیت ممکن نیست؛ وضعیت را با `request status` ببینید",
        ),
        code="REQUEST_NOT_OPEN",
        details={"request_id": request_id, "state": state},
    )


# ── Content parsing ─────────────────────────────────────────────────────────


def _parse_supplied(
    values: Mapping[str, Any],
    *,
    hours_per_day: float | None = None,
) -> tuple[dict[str, Any], dict[str, intake.FieldValueError]]:
    parsed: dict[str, Any] = {}
    invalid: dict[str, intake.FieldValueError] = {}
    for field, raw in values.items():
        if raw is None:
            continue
        if field == "acceptance_criteria" and isinstance(raw, (list, tuple)) and not raw:
            continue
        if field != "acceptance_criteria" and isinstance(raw, str) and not raw.strip():
            continue
        try:
            parsed[field] = intake.parse_field(field, raw, hours_per_day=hours_per_day)
        except intake.FieldValueError as exc:
            invalid[field] = exc
    return parsed, invalid


def _raise_invalid(invalid: Mapping[str, intake.FieldValueError]) -> None:
    first = next(
        (field for field in peer.CONTENT_FIELDS if field in invalid), next(iter(invalid))
    )
    error = invalid[first]
    raise TaskError(
        intake.failure_message(error, task_id=None),
        code=error.code,
        details={
            "field": first,
            "accepted": error.accepted,
            "value": error.value,
            "invalid_fields": [
                {
                    "field": field,
                    "code": invalid[field].code,
                    "message": invalid[field].what_failed,
                    "accepted": invalid[field].accepted,
                    "value": invalid[field].value,
                }
                for field in peer.CONTENT_FIELDS
                if field in invalid
            ],
        },
    )


# ── Dedup ───────────────────────────────────────────────────────────────────


def _dedup_corpus(
    vault: Path,
    *,
    sprint: str,
    sprint_number: int | None,
    creator: str,
    request_id: str,
    content: Mapping[str, Any],
    target: str,
    config_path: str | None,
    env: dict[str, str] | None,
) -> dedup.CorpusResult:
    task = {
        "id": request_id,
        "title": content.get("title"),
        "cause": content.get("cause"),
        "assignee": target,
    }
    return dedup.search_corpus(
        vault,
        sprint=sprint,
        sprint_number=sprint_number,
        developer=creator,
        task=task,
        config=dedup.load_config(vault, config_path),
        env=env,
        config_path=config_path,
    )


def _dedup_decision(
    corpus: dedup.CorpusResult, choice: str | None
) -> tuple[str | None, bool]:
    """Return ``(resolution, cancelled)`` or raise when the request stays unresolved."""
    if choice is not None and choice not in DEDUP_CHOICES:
        raise UsageError(
            f"--dedup must be one of {', '.join(DEDUP_CHOICES)}",
            details={"accepted": list(DEDUP_CHOICES), "dedup": choice},
        )
    if corpus.status == "escalated":
        raise TaskError(
language.failure(
                "این درخواست همتا با کار موجود تداخل سخت دارد",
                "تا تصمیم مدیر درباره تداخل، ارسال ممکن نیست",
            ),
            code="DEDUP_REQUIRED",
            details={"reason": "hard_collision", "dedup": corpus.to_data()},
        )
    if corpus.status != "clear":
        if corpus.jira_error is not None:
            raise TaskError(
                language.failure(
                "Jira در دسترس نیست و تکراری‌زدایی این درخواست انجام نشد",
                "کمی بعد دوباره تلاش کنید یا با مدیر سیستم هماهنگ کنید",
            ),
                code="DEDUP_REQUIRED",
                details={"reason": "jira_unavailable", "dedup": corpus.to_data()},
            )
        if choice == "new":
            return "new", False
        if choice == "cancel":
            return "cancel", True
        raise TaskError(
            language.failure(
                "این درخواست همتا شبیه کار موجود است",
                "`--dedup new` یا `--dedup cancel` را بفرستید و بعد ارسال کنید",
            ),
            code="DEDUP_REQUIRED",
            details={"reason": "candidates", "dedup": corpus.to_data()},
        )
    return None, False


def _log_dedup(
    vault: Path,
    *,
    sprint: str,
    sprint_number: int | None,
    developer: str,
    request_id: str,
    content: Mapping[str, Any],
    corpus: dedup.CorpusResult,
    resolution: str | None,
    actor: str,
) -> str | None:
    task = {"id": request_id, "title": content.get("title")}
    entry, _metadata = dedup.append_entry(
        vault,
        sprint=sprint,
        sprint_number=sprint_number,
        developer=developer,
        task=task,
        action="search",
        status=corpus.status,
        decision=None,
        actor=actor,
        query=corpus.query,
        corpus=corpus.counts,
        candidates=corpus.candidates,
    )
    ref = str(entry.get("log_id"))
    if resolution is not None:
        entry, _metadata = dedup.append_entry(
            vault,
            sprint=sprint,
            sprint_number=sprint_number,
            developer=developer,
            task=task,
            action="decision",
            status="clear",
            decision=resolution,
            actor=actor,
            query=corpus.query,
            corpus=corpus.counts,
            candidates=corpus.candidates,
            rationale="peer request stayed new after an explicit decision",
        )
        ref = str(entry.get("log_id"))
    return ref


# ── Delivery ────────────────────────────────────────────────────────────────


def _creator_display(mapping: Mapping[str, Mapping[str, Any]], creator: str) -> str:
    entry = mapping.get(creator) or {}
    return str(entry.get("display_name") or creator)


def _deliver(
    vault: Path,
    sprint: str,
    *,
    text: str,
    recipient: str,
    sequence: str,
) -> dict[str, Any]:
    """One ledgered peer notice; a failure still raises for the caller's path."""
    now = datetime.fromisoformat(model.now_iso())
    result = notify.deliver_dm(
        vault,
        sprint=sprint,
        recipient=recipient,
        kind="peer_notice",
        body=text,
        now=now,
        deadline=now + timedelta(days=1),
        transport=mattermost.transport_for(),
        sequence=sequence,
        payload={"action": "peer_notice", "sprint": sprint},
    )
    if str(result.get("status")) in ("failed", "ledger_error"):
        raise mattermost.MattermostUnavailable(str(result.get("error")))
    return result


def _deliver_or_warn(
    vault: Path,
    *,
    sprint: str,
    request_id: str,
    actor: str,
    recipient: str,
    text: str,
    warnings: list[str],
) -> bool:
    try:
        _deliver(
            vault,
            sprint,
            text=text,
            recipient=recipient,
            sequence=f"request:{request_id}",
        )
        return True
    except mattermost.MattermostUnavailable as exc:
        warnings.append(
            language.failure(
                f"the peer request was saved but the DM to {recipient} failed ({exc})",
                "پنجره پیام خصوصی و اتصال Mattermost را بررسی کنید؛ پویش بعدی دوباره تلاش می‌کند",
                reader="operator",
            )
        )
        path = draft_commands.draft_path(vault, sprint, peer.creator_of(request_id))
        try:
            with locking.lock_for(path):
                metadata, _body = draft_commands.load_draft(path)
                request = peer.find_request(metadata, request_id)
                if request is None:
                    return False
                request["note"] = "delivery_failed"
                request["updated_at"] = model.now_iso()
                capture.audit(
                    metadata,
                    actor=actor,
                    role="developer",
                    action="request.send_failed",
                    task_id=request_id,
                    detail="the target DM could not be delivered",
                )
                capture.finish(metadata, actor=actor, material_change=False)
                capture.validate_and_save(path, metadata)
        except TaskError:
            pass
        return False


# ── Create ──────────────────────────────────────────────────────────────────


def create(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    target: str,
    actor: str | None = None,
    title: str | None = None,
    cause: str | None = None,
    proposed_solution: str | None = None,
    criteria: list[str] | None = None,
    hours: str | None = None,
    dedup_choice: str | None = None,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    developer_name = rbac.normalize(developer)
    actor_name = rbac.normalize(actor) or developer_name
    identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
    _actor_is(
        actor_name,
        developer_name,
        "UNAUTHORIZED",
        language.failure(
            "فقط سازنده می‌تواند درخواست همتا در پیش‌نویس خودش بسازد",
            "با حساب خودتان درخواست بسازید یا با مدیر هماهنگ کنید",
        ),
        reason="not_your_draft",
    )
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    _require_scrum(context)
    now = _now(context, now_value)
    mapping = _mapping(vault)
    target_name = _resolve_target(mapping, target)
    if target_name == developer_name:
        raise TaskError(
            language.failure(
                "درخواست همتا را نمی‌توانید برای خودتان بسازید",
                "برای کار خودتان با `task add` تسک بسازید",
            ),
            code="REQUEST_SELF_TARGET",
            details={"target": target_name},
        )
    if target_name in _exempt_developers(vault, context["name"]):
        raise TaskError(
            language.failure(
                f"`{target_name}` در این اسپرینت از جریان تسک معاف است",
                "همکار دیگری را انتخاب کنید یا با مدیر هماهنگ کنید",
            ),
            code="REQUEST_TARGET_EXEMPT",
            details={"target": target_name, "sprint": context["name"]},
        )
    if context["status"] == "completed" or now.date() >= context["end_date"]:
        raise TaskError(
            language.failure(
                f"اسپرینت `{context['name']}` بسته شده است",
                "پس از پایان اسپرینت درخواست همتا باز نمی‌شود؛ برای اسپرینت بعد درخواست تازه بسازید",
            ),
            code="REQUEST_AFTER_SPRINT_END",
            details={
                "sprint": context["name"],
                "end_date": context["end_date"].isoformat(),
                "today": now.date().isoformat(),
            },
        )

    values, invalid = _parse_supplied(
        {
            "title": title,
            "cause": cause,
            "proposed_solution": proposed_solution,
            "acceptance_criteria": criteria,
            "hours_needed": hours,
        },
        hours_per_day=(
            capacity_engine.estimate_hours_per_day(vault, config_path)
            if intake.is_day_estimate(hours)
            else None
        ),
    )
    if invalid:
        _raise_invalid(invalid)
    missing = peer.missing_content(values)
    if missing:
        raise TaskError(
            language.failure(
                "درخواست همتا باید همان محتوای یک تسک را داشته باشد",
                "این فیلدها را کامل کنید: "
                + "، ".join(f"`{field}`" for field in missing),
            ),
            code="TASK_INCOMPLETE",
            details={"missing_fields": missing, "accepted": list(peer.CONTENT_FIELDS)},
        )

    target_metadata: dict[str, Any] | None = None
    target_path = draft_commands.draft_path(vault, context["name"], target_name)
    if target_path.is_file():
        target_metadata, _body = draft_commands.load_draft(target_path)
    full_offs = peer.declarations_off(target_metadata)
    window = peer.preferred_window(mapping.get(target_name))
    delivery = peer.delivery_moment(
        now,
        window=window,
        workdays=context["workdays"],
        holidays=context["holidays"],
        full_offs=full_offs,
    )
    deadline = peer.deadline_after(
        delivery,
        window=window,
        workdays=context["workdays"],
        holidays=context["holidays"],
        full_offs=full_offs,
    )
    preview = peer.projected_capacity(target_metadata, values.get("hours_needed"))

    path = draft_commands.draft_path(vault, context["name"], developer_name)
    warnings = list(state.warnings)
    at = model.now_iso()
    sprint_ref = draft_commands.SprintRef(
        name=context["name"], number=context["number"], registered=True
    )

    def apply(metadata: dict[str, Any], *, write_log: bool) -> dict[str, Any]:
        if metadata.get("sprint") not in (None, context["name"]):
            raise TaskError(
                language.failure(
                    "این پیش‌نویس به اسپرینت دیگری تعلق دارد",
                    "اسپرینت درست را بفرستید؛ درخواست همتا بین اسپرینت‌ها جابه‌جا نمی‌شود",
                ),
                code="REQUEST_SPRINT_MISMATCH",
                details={"draft_sprint": metadata.get("sprint"), "sprint": context["name"]},
            )
        requests = metadata.get("requests")
        if not isinstance(requests, list):
            requests = []
            metadata["requests"] = requests
        request_id = model.next_request_id(developer_name, requests)
        key = refusals.content_key(values)
        for existing in requests:
            if not isinstance(existing, Mapping):
                continue
            if existing.get("state") != "target_declined":
                continue
            if rbac.normalize(existing.get("target")) != target_name:
                continue
            if refusals.content_key(existing) == key:
                raise TaskError(
                    language.failure(
                        f"`{target_name}` همین محتوا را در این اسپرینت یک بار رد کرده است",
                        "محتوای کار را واقعاً تغییر دهید یا همکار دیگری را انتخاب کنید",
                    ),
                    code="REQUEST_DECLINED_BEFORE",
                    details={"target": target_name, "previous": existing.get("id")},
                )
        refused = refusals.find(
            vault,
            sprint=context["name"],
            developer=target_name,
            key=key,
        )
        if refused is not None:
            raise TaskError(
                language.failure(
                    "همین محتوا را این همکار در این اسپرینت یک بار رد کرده است",
                    "محتوای کار را واقعاً تغییر دهید یا همکار دیگری را انتخاب کنید",
                ),
                code="REQUEST_DECLINED_BEFORE",
                details={
                    "target": target_name,
                    "previous": refused.get("ref"),
                    "refused_source": refused.get("source"),
                    "sprint": context["name"],
                },
            )
        corpus = _dedup_corpus(
            vault,
            sprint=context["name"],
            sprint_number=context["number"],
            creator=developer_name,
            request_id=request_id,
            content=values,
            target=target_name,
            config_path=config_path,
            env=env,
        )
        warnings.extend(corpus.warnings)
        resolution, cancelled = _dedup_decision(corpus, dedup_choice)
        if cancelled:
            return {
                "request_id": request_id,
                "cancelled": True,
                "corpus": corpus,
                "preview": preview,
                "delivery": delivery,
                "deadline": deadline,
            }
        request = peer.new_request(
            request_id=request_id,
            target=target_name,
            sprint=context["name"],
            sprint_number=context["number"],
            at=at,
            title=values.get("title"),
            hours_needed=values.get("hours_needed"),
            cause=values.get("cause"),
            proposed_solution=values.get("proposed_solution"),
            acceptance_criteria=values.get("acceptance_criteria"),
        )
        request["dedup_status"] = "clear"
        request["dedup_reason"] = corpus.reason
        request["dedup_candidates"] = list(corpus.candidates)
        request["dedup_resolution"] = resolution
        request["sent_at"] = peer._iso(delivery)
        request["deadline_at"] = peer._iso(deadline)
        if write_log:
            request["dedup_log_ref"] = _log_dedup(
                vault,
                sprint=context["name"],
                sprint_number=context["number"],
                developer=developer_name,
                request_id=request_id,
                content=values,
                corpus=corpus,
                resolution=resolution,
                actor=developer_name,
            )
        requests.append(request)
        capture.audit(
            metadata,
            actor=actor_name,
            role=identity.actor_role,
            action="request.created",
            task_id=request_id,
            detail=f"peer request to {target_name}; deadline {peer._iso(deadline)}",
        )
        capture.finish(metadata, actor=actor_name, material_change=False)
        return {
            "request_id": request_id,
            "cancelled": False,
            "corpus": corpus,
            "preview": preview,
            "delivery": delivery,
            "deadline": deadline,
        }

    if effective_dry_run:
        metadata, _created, build_warnings = capture.load_or_build(
            vault, identity, sprint_ref, at=at
        )
        warnings.extend(build_warnings)
        outcome = apply(metadata, write_log=False)
        summary = (
            None
            if outcome["cancelled"]
            else peer.request_summary(peer.find_request(metadata, outcome["request_id"]))
        )
        return envelope.ok(
            f"اجرای آزمایشی: درخواست همتا {outcome['request_id']} برای {target_name} ساخته می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "cancel_dedup"
                        if outcome["cancelled"]
                        else "create_request",
                        "path": str(path),
                        "request_id": outcome["request_id"],
                        "target": target_name,
                        "sent_at": peer._iso(outcome["delivery"]),
                        "deadline_at": peer._iso(outcome["deadline"]),
                        "dedup_status": outcome["corpus"].status,
                        "dm_recipient": target_name,
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data={"request": summary, "delivery": {"send": True}},
            warnings=warnings,
        )

    with locking.lock_for(path):
        identity = draft_commands.resolve_identity(vault, actor_name, developer_name, env=env)
        metadata, _created, build_warnings = capture.load_or_build(
            vault, identity, sprint_ref, at=at
        )
        warnings.extend(build_warnings)
        capture.check_base_revision(metadata, path, base_revision)
        outcome = apply(metadata, write_log=True)
        if outcome["cancelled"]:
            return envelope.ok(
                f"درخواست همتا با انتخاب تکراری‌زدایی لغو شد؛ چیزی برای {target_name} ساخته نشد",
                data={
                    "request": None,
                    "dedup": outcome["corpus"].to_data(),
                },
                warnings=warnings,
            )
        capture.validate_and_save(path, metadata)

    request = peer.find_request(metadata, outcome["request_id"]) or {}
    if peer._iso(outcome["delivery"]) == peer._iso(now) or outcome["delivery"] <= now:
        text = peer.render_dm(
            request,
            creator_display=_creator_display(mapping, developer_name),
            capacity_preview=preview,
        )
        _deliver_or_warn(
            vault,
            sprint=context["name"],
            request_id=str(outcome["request_id"]),
            actor=actor_name,
            recipient=target_name,
            text=text,
            warnings=warnings,
        )
        delivered = True
    else:
        delivered = False
        warnings.append(
            language.failure(
                f"`{target_name}` بیرون از پنجره پیام خصوصی است",
                f"درخواست برای {peer._iso(outcome['delivery'])} زمان‌بندی شد",
            )
        )
    echo = intake.estimate_confirmation(hours, values.get("hours_needed"))
    message = (
        f"درخواست همتا {outcome['request_id']} برای {target_name} ذخیره شد؛ "
        + ("پیام مستقیم فرستاده شد" if delivered else f"ارسال در {peer._iso(outcome['delivery'])} سررسید است")
    )
    if echo:
        message = f"{echo}؛ {message}"
    return envelope.ok(
        message,
        data={
            "path": str(path),
            "sprint": context["name"],
            "developer": developer_name,
            "revision": metadata.get("revision"),
            "planned_hours": metadata.get("planned_hours"),
            "request": peer.request_summary(request),
            "delivery": {
                "sent": delivered,
                "sent_at": request.get("sent_at"),
                "deadline_at": request.get("deadline_at"),
                "recipient": target_name,
            },
            "dedup": outcome["corpus"].to_data(),
        },
        warnings=warnings,
    )


# ── Capacity and the target task ────────────────────────────────────────────


def _basis(result: capacity_engine.CapacityResult, config: capacity_engine.CapacityConfig) -> dict[str, Any]:
    snapshot = result.snapshot
    counts = snapshot["counts"]
    calendar = snapshot["calendar"]
    personal = snapshot["personal_days_off"]
    holiday = calendar["team_holidays"]
    declared_off = sum(min(float(config.hours_per_day), float(item["hours"])) for item in personal)
    holiday_off = sum(min(float(config.hours_per_day), float(item["hours"])) for item in holiday)
    return {
        "workdays": counts["workdays"],
        "ceremony_days": counts["ceremony_days_used"],
        "hours_per_day": config.hours_per_day,
        "estimate_hours_per_day": config.estimate_hours_per_day,
        "declared_off_hours": capacity_engine._num(declared_off),
        "holiday_hours": capacity_engine._num(holiday_off),
        "formula": FORMULA,
        "snapshot": snapshot,
    }


def _recompute_capacity(
    vault: Path,
    context: Mapping[str, Any],
    metadata: dict[str, Any],
    *,
    actor: str,
) -> None:
    config = context["config"]
    calendar = context["calendar"]
    result = capacity_engine.compute_capacity(
        sprint=capacity_engine.SprintWindow(
            name=context["name"],
            number=context["number"],
            start_date=context["start_date"],
            end_date=context["end_date"],
            timezone=context["timezone_name"],
            method=context["method"],
        ),
        config=config,
        calendar=calendar,
        declarations=metadata.get("declared_days_off") or [],
        tasks=metadata.get("tasks") or [],
        consent=metadata.get("overload_consent")
        if isinstance(metadata.get("overload_consent"), Mapping)
        else None,
        computed_at=model.now_iso(),
        computed_by=actor,
    )
    counts = result.snapshot["counts"]
    planned = result.snapshot["planned"]
    metadata["capacity_hours"] = counts["capacity_hours"]
    metadata["capacity_status"] = "computed"
    metadata["capacity_basis"] = _basis(result, config)
    metadata["planned_hours"] = planned["hours"]
    metadata["utilization_pct"] = planned["utilization_pct"]


def _task_for_request(metadata: Mapping[str, Any], request_id: str) -> Mapping[str, Any] | None:
    for task in metadata.get("tasks") or []:
        if isinstance(task, Mapping) and str(task.get("peer_request_id")) == str(request_id):
            return task
    return None


def _build_target_task(
    metadata: dict[str, Any],
    *,
    request: Mapping[str, Any],
    target: str,
    creator: str,
    at: str,
    now: datetime,
    context: Mapping[str, Any],
    counter_accepted: bool,
) -> dict[str, Any]:
    if counter_accepted and isinstance(request.get("counter"), Mapping):
        counter = dict(request["counter"])
        counter["accepted_at"] = counter.get("accepted_at") or at
        request_view = dict(request)
        request_view["counter"] = counter
    else:
        request_view = dict(request)
    fields = peer.accepted_task_fields(
        request_view,
        target=target,
        at=at,
        phase=peer.phase_for(now, start_date=context["start_date"]),
    )
    tasks = metadata.get("tasks")
    if not isinstance(tasks, list):
        tasks = []
        metadata["tasks"] = tasks
    task_id = model.next_task_id(target, tasks)
    task = capture.new_task(
        task_id=task_id,
        creator=creator,
        assignee=target,
        developer=target,
        at=at,
        title=fields["title"],
        cause=fields["cause"],
        proposed_solution=fields["proposed_solution"],
        acceptance_criteria=fields["acceptance_criteria"],
        hours_needed=fields["hours_needed"],
    )
    task.update(
        {
            "origin": "peer-assigned",
            "phase": fields["phase"],
            "state": "ready",
            "peer_request_id": fields["peer_request_id"],
            "peer_accepted_by": target,
            "peer_accepted_at": at,
            "assignee_confirmation": {"state": "not_required", "at": None, "note": None},
            "manager_consent": "not_requested",
            "consent_source": "review",
            "self_consented": False,
        }
    )
    task.update(peer.dedup_fields(request))
    task["updated_by"] = target
    tasks.append(task)
    return task


def _write_target_task(
    vault: Path,
    *,
    context: Mapping[str, Any],
    target_identity: draft_commands.Identity,
    target: str,
    request: Mapping[str, Any],
    creator: str,
    now: datetime,
    counter_accepted: bool,
    base_revision: int | None,
    env: dict[str, str] | None,
) -> tuple[dict[str, Any], dict[str, Any], bool, bool, list[str]]:
    """Create or adopt the task in the target's Draft. Returns (task, draft, idempotent, batch_open, warnings)."""
    target_path = draft_commands.draft_path(vault, context["name"], target)
    sprint_ref = draft_commands.SprintRef(
        name=context["name"], number=context["number"], registered=True
    )
    at = model.now_iso()
    warnings: list[str] = []
    with locking.lock_for(target_path):
        target_identity = draft_commands.resolve_identity(
            vault, target_identity.actor.username, target, env=env
        )
        metadata, _created, build_warnings = capture.load_or_build(
            vault, target_identity, sprint_ref, at=at
        )
        warnings.extend(build_warnings)
        capture.check_base_revision(metadata, target_path, base_revision)
        existing = _task_for_request(metadata, str(request.get("id")))
        idempotent = existing is not None
        if existing is None:
            task = _build_target_task(
                metadata,
                request=request,
                target=target,
                creator=creator,
                at=at,
                now=now,
                context=context,
                counter_accepted=counter_accepted,
            )
            capture.audit(
                metadata,
                actor=target,
                role="developer",
                action="peer.accepted",
                task_id=str(task.get("id")),
                detail=f"accepted peer request {request.get('id')} from {creator}",
            )
            capture.finish(metadata, actor=target, material_change=False)
            _recompute_capacity(vault, context, metadata, actor=target)
            capture.validate_and_save(target_path, metadata)
        else:
            task = dict(existing)
        review = metadata.get("review") if isinstance(metadata.get("review"), Mapping) else {}
        batch_open = bool(review.get("open_batch"))
    return task, metadata, idempotent, batch_open, warnings


def _accept_outcome(
    vault: Path,
    *,
    context: Mapping[str, Any],
    creator: str,
    creator_path: Path,
    request: Mapping[str, Any],
    target: str,
    actor_name: str,
    now: datetime,
    counter_accepted: bool,
    base_revision: int | None,
    env: dict[str, str] | None,
    warnings: list[str],
) -> dict[str, Any]:
    target_identity = draft_commands.resolve_identity(vault, target, target, env=env)
    task, target_metadata, idempotent, batch_open, build_warnings = _write_target_task(
        vault,
        context=context,
        target_identity=target_identity,
        target=target,
        request=request,
        creator=creator,
        now=now,
        counter_accepted=counter_accepted,
        base_revision=base_revision,
        env=env,
    )
    warnings.extend(build_warnings)
    at = model.now_iso()
    with locking.lock_for(creator_path):
        creator_metadata, _body = draft_commands.load_draft(creator_path)
        stored = peer.find_request(creator_metadata, str(request.get("id")))
        if stored is None:
            raise TaskError(
                language.failure(
                    f"درخواست همتا `{request.get('id')}` هنگام پذیرش ناپدید شد",
                    "وضعیت را با `request status` ببینید و در صورت نیاز دوباره تلاش کنید",
                ),
                code="REQUEST_NOT_FOUND",
                details={"request_id": request.get("id")},
            )
        if stored.get("state") not in peer.ACCEPTED_STATES:
            expected = "target_countered" if counter_accepted else "pending_target"
            if stored.get("state") != expected:
                raise _not_open(stored.get("id"), stored.get("state"), "پذیرش")
            stored["state"] = "target_accepted"
            stored["task_id"] = task.get("id")
            stored["phase_at_acceptance"] = task.get("phase")
            stored["target_responded_at"] = stored.get("target_responded_at") or at
            stored["updated_at"] = at
            if counter_accepted and isinstance(stored.get("counter"), Mapping):
                counter = dict(stored["counter"])
                counter["accepted_at"] = at
                stored["counter"] = counter
            capture.audit(
                creator_metadata,
                actor=actor_name,
                role="developer",
                action="request.counter_accepted" if counter_accepted else "request.accepted",
                task_id=str(stored.get("id")),
                detail=f"task {task.get('id')} in {target}'s Draft",
            )
            capture.finish(creator_metadata, actor=actor_name, material_change=False)
            capture.validate_and_save(creator_path, creator_metadata)
    in_batch = str(task.get("id")) in {
        str(item) for item in (target_metadata.get("review") or {}).get("open_batch") or []
    }
    return {
        "path": str(draft_commands.draft_path(vault, context["name"], target)),
        "creator_path": str(creator_path),
        "sprint": context["name"],
        "revision": target_metadata.get("revision"),
        "request": peer.request_summary(
            stored,
            capacity_preview=peer.projected_capacity(target_metadata, 0),
        ),
        "task": intake.task_summary(task, developer=target),
        "in_open_batch": in_batch,
        "batch_open": batch_open,
        "idempotent": idempotent,
        "capacity": capacity_engine.draft_view(target_metadata),
        "capacity_status": target_metadata.get("capacity_status"),
    }


def _accept_dry_run(
    vault: Path,
    *,
    context: Mapping[str, Any],
    request: Mapping[str, Any],
    target: str,
    counter_accepted: bool,
    env: dict[str, str] | None,
) -> envelope.Envelope:
    target_identity = draft_commands.resolve_identity(vault, target, target, env=env)
    target_path = draft_commands.draft_path(vault, context["name"], target)
    sprint_ref = draft_commands.SprintRef(
        name=context["name"], number=context["number"], registered=True
    )
    if target_path.is_file():
        metadata, _body = draft_commands.load_draft(target_path)
    else:
        metadata, _created, _warnings = capture.load_or_build(
            vault, target_identity, sprint_ref, at=model.now_iso()
        )
    existing = _task_for_request(metadata, str(request.get("id")))
    task_id = (
        str(existing.get("id"))
        if existing is not None
        else model.next_task_id(target, metadata.get("tasks") or [])
    )
    return envelope.ok(
        f"اجرای آزمایشی: {task_id} در پیش‌نویس {target} از {request.get('id')} ساخته می‌شد",
        code="DRY_RUN",
        dry_run=True,
        details={
            "planned": [
                {
                    "action": "adopt_existing_task" if existing is not None else "create_task",
                    "path": str(target_path),
                    "request_id": request.get("id"),
                    "task_id": task_id,
                    "counter_accepted": counter_accepted,
                    "next_revision": metadata.get("revision"),
                }
            ]
        },
        data={"task": {"id": task_id, "state": "ready"}, "request_id": request.get("id")},
    )


# ── Accept ──────────────────────────────────────────────────────────────────


def accept(
    vault: Path,
    *,
    sprint: str,
    request_id: str,
    actor: str | None = None,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    actor_name = rbac.normalize(actor)
    identity = draft_commands.resolve_identity(vault, actor_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    _require_scrum(context)
    _require_sprint_open(context, action="accept")
    now = _now(context, now_value)
    creator, creator_path, _metadata, request = _load_request(vault, context["name"], request_id)
    target = rbac.normalize(request.get("target"))
    _actor_is(
        identity.actor.username,
        target,
        "REQUEST_NOT_TARGET",
        language.failure(
            "فقط مسئول درخواست همتا می‌تواند آن را بپذیرد، پیشنهاد متقابل بدهد یا رد کند",
            "این کار را به مسئول بسپارید یا با مدیر هماهنگ کنید",
        ),
        reason="not_the_target",
    )
    if request.get("state") in peer.ACCEPTED_STATES:
        target_path = draft_commands.draft_path(vault, context["name"], target)
        existing: Mapping[str, Any] | None = None
        if target_path.is_file():
            target_metadata, _body = draft_commands.load_draft(target_path)
            existing = _task_for_request(target_metadata, request_id)
        if existing is not None or request.get("task_id"):
            return envelope.ok(
                f"درخواست همتا {request_id} از قبل پذیرفته شده است",
                data={
                    "request": peer.request_summary(request),
                    "task": intake.task_summary(existing, developer=target)
                    if existing is not None
                    else {"id": request.get("task_id"), "state": "ready"},
                    "idempotent": True,
                },
            )
    if request.get("state") != "pending_target":
        raise _not_open(request_id, request.get("state"), "پذیرش")
    if effective_dry_run:
        return _accept_dry_run(
            vault,
            context=context,
            request=request,
            target=target,
            counter_accepted=False,
            env=env,
        )
    warnings = list(state.warnings)
    data = _accept_outcome(
        vault,
        context=context,
        creator=creator,
        creator_path=creator_path,
        request=request,
        target=target,
        actor_name=identity.actor.username,
        now=now,
        counter_accepted=False,
        base_revision=base_revision,
        env=env,
        warnings=warnings,
    )
    warnings.extend(
        checkpoint.checkpoint(
            vault, developer=target, sprint=context["name"], event="task ready"
        )
    )
    return envelope.ok(
        f"{target} {request_id} را پذیرفت؛ {data['task']['id']} در پیش‌نویس او آماده است",
        data=data,
        warnings=warnings,
    )


# ── Counter ─────────────────────────────────────────────────────────────────


def counter(
    vault: Path,
    *,
    sprint: str,
    request_id: str,
    actor: str | None = None,
    hours: str | None = None,
    scope_note: str | None = None,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    actor_name = rbac.normalize(actor)
    identity = draft_commands.resolve_identity(vault, actor_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    _require_scrum(context)
    _require_sprint_open(context, action="counter")
    now = _now(context, now_value)
    creator, creator_path, _metadata, request = _load_request(vault, context["name"], request_id)
    target = rbac.normalize(request.get("target"))
    _actor_is(
        identity.actor.username,
        target,
        "REQUEST_NOT_TARGET",
        language.failure(
            "فقط مسئول درخواست همتا می‌تواند پیشنهاد متقابل بدهد",
            "این کار را به مسئول بسپارید یا با مدیر هماهنگ کنید",
        ),
        reason="not_the_target",
    )
    if request.get("counter") is not None:
        raise TaskError(
            language.failure(
                f"درخواست همتا `{request_id}` پیش‌تر پیشنهاد متقابل داشته است",
                "برای هر درخواست فقط یک پیشنهاد متقابل مجاز است؛ وضعیت را با `request status` ببینید",
            ),
            code="REQUEST_ALREADY_COUNTERED",
            details={"request_id": request_id, "counter": request.get("counter")},
        )
    if request.get("state") != "pending_target":
        raise _not_open(request_id, request.get("state"), "پیشنهاد متقابل")
    parsed_hours = None
    if hours is not None and str(hours).strip():
        try:
            parsed_hours = intake.parse_field(
                "hours_needed",
                hours,
                hours_per_day=(
                    capacity_engine.estimate_hours_per_day(vault, config_path)
                    if intake.is_day_estimate(hours)
                    else None
                ),
            )
        except intake.FieldValueError as error:
            raise TaskError(
                intake.failure_message(error, task_id=request_id),
                code=error.code,
                details={"field": "hours_needed", "accepted": error.accepted, "value": hours},
            ) from error
    fields = peer.counter_fields(request, hours=parsed_hours, scope_note=scope_note)
    mapping = _mapping(vault)
    creator_metadata = _metadata
    creator_window = peer.preferred_window(mapping.get(creator))
    deadline = peer.response_deadline(
        now,
        window=creator_window,
        workdays=context["workdays"],
        holidays=context["holidays"],
        full_offs=peer.declarations_off(creator_metadata),
    )
    at = model.now_iso()
    warnings = list(state.warnings)

    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: پیشنهاد متقابل {peer._hours(fields['hours_needed'])} روی {request_id} ثبت می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "counter_request",
                        "path": str(creator_path),
                        "request_id": request_id,
                        "hours_needed": fields["hours_needed"],
                        "deadline_at": peer._iso(deadline),
                        "next_revision": _metadata.get("revision"),
                    }
                ]
            },
            data={"request_id": request_id, "hours_needed": fields["hours_needed"]},
        )

    with locking.lock_for(creator_path):
        metadata, _body = draft_commands.load_draft(creator_path)
        capture.check_base_revision(metadata, creator_path, base_revision)
        stored = peer.find_request(metadata, request_id)
        if stored is None:
            raise TaskError(
                language.failure(
                f"درخواست همتا `{request_id}` در پیش‌نویس سازنده نیست",
                "شناسه را با `request status` بررسی کنید",
            ),
                code="REQUEST_NOT_FOUND",
                details={"request_id": request_id},
            )
        if stored.get("counter") is not None:
            raise TaskError(
                language.failure(
                f"درخواست همتا `{request_id}` پیش‌تر پیشنهاد متقابل داشته است",
                "برای هر درخواست فقط یک پیشنهاد متقابل مجاز است؛ وضعیت را با `request status` ببینید",
            ),
                code="REQUEST_ALREADY_COUNTERED",
                details={"request_id": request_id, "counter": stored.get("counter")},
            )
        if stored.get("state") != "pending_target":
            raise _not_open(request_id, stored.get("state"), "پیشنهاد متقابل")
        stored["counter"] = {
            "at": at,
            "hours_needed": fields["hours_needed"],
            "scope_note": fields["scope_note"],
            "accepted_at": None,
            "deadline_at": peer._iso(deadline),
        }
        stored["state"] = "target_countered"
        stored["target_responded_at"] = at
        stored["updated_at"] = at
        capture.audit(
            metadata,
            actor=identity.actor.username,
            role="developer",
            action="request.countered",
            task_id=request_id,
            detail=f"counter {peer._hours(fields['hours_needed'])}; reply by {peer._iso(deadline)}",
        )
        capture.finish(metadata, actor=identity.actor.username, material_change=False)
        capture.validate_and_save(creator_path, metadata)

    text = peer.render_counter_dm(stored, creator_display=_creator_display(mapping, creator), target=target)
    delivery = peer.delivery_moment(
        now,
        window=creator_window,
        workdays=context["workdays"],
        holidays=context["holidays"],
        full_offs=peer.declarations_off(_metadata),
    )
    sent = False
    if delivery <= now:
        try:
            _deliver(
                vault,
                str(context["name"]),
                text=text,
                recipient=creator,
                sequence=f"counter:{request_id}",
            )
            sent = True
        except mattermost.MattermostUnavailable as exc:
            warnings.append(
                language.failure(
                    f"the counter was saved but the DM to {creator} failed ({exc})",
                    "پویش بعدی دوباره تلاش می‌کند؛ این خطا را به مدیر سیستم بگویید",
                    reader="operator",
                )
            )
    else:
        warnings.append(
            language.failure(
                "پیشنهاد متقابل ثبت شد و هنوز ارسال نشده است",
                f"پیام خصوصی برای {peer._iso(delivery)} زمان‌بندی شد",
            )
        )
    message = (
        f"{target} روی {request_id} پیشنهاد متقابل {peer._hours(fields['hours_needed'])} داد؛ "
        f"{creator} باید تا {peer._iso(deadline)} بپذیرد یا انصراف دهد"
    )
    echo = intake.estimate_confirmation(hours, parsed_hours)
    if echo:
        message = f"{echo}؛ {message}"
    return envelope.ok(
        message,
        data={
            "path": str(creator_path),
            "revision": metadata.get("revision"),
            "request": peer.request_summary(stored, reveal_decline=False),
            "delivery": {"sent": sent, "sent_at": peer._iso(delivery)},
        },
        warnings=warnings,
    )


# ── Accept-counter ──────────────────────────────────────────────────────────


def accept_counter(
    vault: Path,
    *,
    sprint: str,
    request_id: str,
    actor: str | None = None,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    actor_name = rbac.normalize(actor)
    identity = draft_commands.resolve_identity(vault, actor_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    _require_scrum(context)
    _require_sprint_open(context, action="accept-counter")
    now = _now(context, now_value)
    creator, creator_path, _metadata, request = _load_request(vault, context["name"], request_id)
    _actor_is(
        identity.actor.username,
        creator,
        "REQUEST_NOT_CREATOR",
        language.failure(
            "فقط سازنده درخواست همتا می‌تواند پیشنهاد متقابل را بپذیرد",
            "با سازنده هماهنگ کنید",
        ),
        reason="not_the_creator",
    )
    target = rbac.normalize(request.get("target"))
    if request.get("counter") is None:
        raise TaskError(
            language.failure(
                f"درخواست همتا `{request_id}` پیشنهاد متقابلی ندارد",
                "پیشنهادهای متقابل را با `request status` ببینید",
            ),
            code="REQUEST_NOT_OPEN",
            details={"request_id": request_id, "state": request.get("state")},
        )
    if request.get("state") in peer.ACCEPTED_STATES:
        return envelope.ok(
            f"درخواست همتا {request_id} از قبل پذیرفته شده است",
            data={"request": peer.request_summary(request), "idempotent": True},
        )
    if request.get("state") != "target_countered":
        raise TaskError(
            language.failure(
                f"درخواست همتا `{request_id}` در وضعیت `{request.get('state')}` است و پیشنهاد متقابلی برای پذیرش ندارد",
                "وضعیت را با `request status` ببینید",
            ),
            code="REQUEST_NOT_OPEN",
            details={"request_id": request_id, "state": request.get("state")},
        )
    if peer.is_counter_overdue(request, now):
        at = model.now_iso()
        with locking.lock_for(creator_path):
            metadata, _body = draft_commands.load_draft(creator_path)
            stored = peer.find_request(metadata, request_id)
            if stored is not None and peer.is_counter_overdue(stored, now):
                peer.cancel(stored, reason="creator_no_response", at=at)
                capture.audit(
                    metadata,
                    actor=actor_name,
                    role="developer",
                    action="request.cancelled",
                    task_id=request_id,
                    detail="counter deadline passed without a creator decision",
                )
                capture.finish(metadata, actor=actor_name, material_change=False)
                capture.validate_and_save(creator_path, metadata)
        raise TaskError(
            language.failure(
                f"مهلت پاسخ به پیشنهاد متقابل گذشته و درخواست همتا `{request_id}` لغو شد",
                "برای ادامه کار درخواست تازه‌ای بسازید",
            ),
            code="REQUEST_EXPIRED",
            details={"request_id": request_id, "cancellation_reason": "creator_no_response"},
        )
    if effective_dry_run:
        return _accept_dry_run(
            vault,
            context=context,
            request=request,
            target=target,
            counter_accepted=True,
            env=env,
        )
    warnings = list(state.warnings)
    data = _accept_outcome(
        vault,
        context=context,
        creator=creator,
        creator_path=creator_path,
        request=request,
        target=target,
        actor_name=identity.actor.username,
        now=now,
        counter_accepted=True,
        base_revision=base_revision,
        env=env,
        warnings=warnings,
    )
    warnings.extend(
        checkpoint.checkpoint(
            vault, developer=target, sprint=context["name"], event="task ready"
        )
    )
    return envelope.ok(
        f"{creator} پیشنهاد متقابل {target} را روی {request_id} پذیرفت؛ "
        f"{data['task']['id']} در پیش‌نویس {target} آماده است",
        data=data,
        warnings=warnings,
    )


# ── Decline ─────────────────────────────────────────────────────────────────


def decline(
    vault: Path,
    *,
    sprint: str,
    request_id: str,
    actor: str | None = None,
    reason_code: str | None = None,
    note: str | None = None,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    actor_name = rbac.normalize(actor)
    identity = draft_commands.resolve_identity(vault, actor_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    _require_scrum(context)
    _require_sprint_open(context, action="decline")
    now = _now(context, now_value)
    creator, creator_path, _metadata, request = _load_request(
        vault, context["name"], request_id
    )
    target = rbac.normalize(request.get("target"))
    _actor_is(
        identity.actor.username,
        target,
        "REQUEST_NOT_TARGET",
        language.failure(
            "فقط مسئول درخواست همتا می‌تواند آن را رد کند",
            "این کار را به مسئول بسپارید یا با مدیر هماهنگ کنید",
        ),
        reason="not_the_target",
    )
    if request.get("state") == "target_declined":
        decline = request.get("decline")
        final = (
            not isinstance(decline, Mapping)
            or decline.get("appealable") is not True
            or isinstance(request.get("contest"), Mapping)
        )
        if final:
            raise TaskError(
                language.failure(
                    f"درخواست همتا `{request_id}` پیش‌تر نهایی رد شده است",
                    "اگر محتوای کار واقعاً تغییر کرده، درخواست تازه‌ای بسازید",
                ),
                code="ALREADY_DECIDED",
                details={
                    "request_id": request_id,
                    "state": "target_declined",
                    "winner": "target_declined",
                },
            )
        return envelope.ok(
            f"درخواست همتا {request_id} از قبل رد شده است؛ چیزی تغییر نکرد",
            data={"request": peer.request_summary(request, reveal_decline=True)},
        )
    if request.get("state") != "pending_target":
        raise _not_open(request_id, request.get("state"), "رد")
    code = str(reason_code or "").strip().lower()
    if not code:
        raise _reason_required()
    band = peer.decline_band(code)
    if band is None:
        raise _reason_unknown(code)
    note_text = str(note or "").strip() or None
    mapping = _mapping(vault)
    deadline = peer.contest_deadline(
        now,
        window=peer.preferred_window(mapping.get(creator)),
        workdays=context["workdays"],
        holidays=context["holidays"],
        sprint_end=context["end_date"],
    )
    at = model.now_iso()
    warnings = list(state.warnings)
    sprint_ref = draft_commands.SprintRef(
        name=context["name"], number=context["number"], registered=True
    )
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: {request_id} رد می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "decline_request",
                        "path": str(creator_path),
                        "request_id": request_id,
                        "target_path": str(
                            draft_commands.draft_path(vault, context["name"], target)
                        ),
                        "reason_band": band,
                        "contest_deadline": peer._iso(deadline),
                        "next_revision": _metadata.get("revision"),
                    }
                ]
            },
            data={"request_id": request_id, "reason_band": band},
        )

    # The exact code and note go to the target's own Draft first, so a crash
    # between the two writes can only leave a private record behind, never a
    # creator-visible one.
    target_path = draft_commands.draft_path(vault, context["name"], target)
    with locking.lock_for(target_path):
        target_identity = draft_commands.resolve_identity(vault, target, target, env=env)
        target_metadata, _created, build_warnings = capture.load_or_build(
            vault, target_identity, sprint_ref, at=at
        )
        warnings.extend(build_warnings)
        entries = target_metadata.get("peer_declines")
        if not isinstance(entries, list):
            entries = []
            target_metadata["peer_declines"] = entries
        record = peer.peer_decline_entry(
            request_id=request_id,
            sprint=context["name"],
            creator=creator,
            title=request.get("title"),
            at=at,
            reason_code=code,
            note=note_text,
        )
        entries[:] = [
            entry
            for entry in entries
            if not (
                isinstance(entry, Mapping)
                and str(entry.get("request_id")) == str(request_id)
            )
        ]
        entries.append(record)
        capture.audit(
            target_metadata,
            actor=identity.actor.username,
            role="developer",
            action="request.declined_private",
            task_id=request_id,
            detail=f"reason {code} kept in the target's own Draft; band {band}",
        )
        capture.finish(target_metadata, actor=identity.actor.username, material_change=False)
        capture.validate_and_save(target_path, target_metadata)

    with locking.lock_for(creator_path):
        metadata, _body = draft_commands.load_draft(creator_path)
        capture.check_base_revision(metadata, creator_path, base_revision)
        stored = peer.find_request(metadata, request_id)
        if stored is None:
            raise TaskError(
                language.failure(
                f"درخواست همتا `{request_id}` در پیش‌نویس سازنده نیست",
                "شناسه را با `request status` بررسی کنید",
            ),
                code="REQUEST_NOT_FOUND",
                details={"request_id": request_id},
            )
        if stored.get("state") != "pending_target":
            raise _not_open(request_id, stored.get("state"), "رد")
        stored["decline"] = peer.decline_fields(
            at=at,
            reason_band=band,
            contest_deadline=peer._iso(deadline),
            appealable=True,
        )
        stored["state"] = "target_declined"
        stored["target_responded_at"] = at
        stored["updated_at"] = at
        capture.audit(
            metadata,
            actor=identity.actor.username,
            role="developer",
            action="request.declined",
            task_id=request_id,
            detail=f"terminal decline; band {band}; contest deadline {peer._iso(deadline)}",
        )
        capture.finish(metadata, actor=identity.actor.username, material_change=False)
        capture.validate_and_save(creator_path, metadata)

    try:
        refusals.record(
            vault,
            sprint=context["name"],
            developer=target,
            source="peer_request",
            ref=request_id,
            content=stored,
            at=at,
        )
    except TaskError as exc:
        warnings.append(
            language.failure(
                f"the refusal ledger was not written after the decline ({exc.message})",
                "این خطا را به مدیر سیستم بگویید تا دفتر امتناع را بررسی کند",
                reader="operator",
            )
        )

    notice = peer.render_decline_notice(
        stored,
        creator_display=_creator_display(mapping, creator),
        target=target,
        contest_deadline_at=peer._iso(deadline),
    )
    delivered = True
    try:
        _deliver(
            vault,
            str(context["name"]),
            text=notice,
            recipient=creator,
            sequence=f"decline:{request_id}",
        )
    except mattermost.MattermostUnavailable as exc:
        delivered = False
        warnings.append(
            language.failure(
                f"the decline was saved but the DM to {creator} failed ({exc})",
                "درخواست ردشده می‌ماند و سازنده می‌تواند آن را با `request status` ببیند",
                reader="operator",
            )
        )
    return envelope.ok(
        f"{target} {request_id} را رد کرد؛ باند دلیل {band} و مهلت اعتراض "
        f"{peer._iso(deadline)} ثبت شد",
        data={
            "path": str(creator_path),
            "target_path": str(target_path),
            "revision": metadata.get("revision"),
            "request": peer.request_summary(stored, reveal_decline=True),
            "reason_band": band,
            "contest_deadline": peer._iso(deadline),
            "delivery": {"sent": delivered, "recipient": creator},
        },
        warnings=warnings,
    )


# ── Contest and uphold ──────────────────────────────────────────────────────


def _require_declined_escalation(
    request: Mapping[str, Any], *, action: str
) -> None:
    state = str(request.get("state") or "")
    if state in peer.ACCEPTED_STATES or state in ("cancelled", "overridden"):
        raise TaskError(
            language.failure(
                f"درخواست همتا `{request.get('id')}` در وضعیت `{state}` است",
                f"`request {action}` در این وضعیت ممکن نیست؛ وضعیت را با `request status` ببینید",
            ),
            code="ALREADY_DECIDED",
            details={"request_id": request.get("id"), "state": state, "winner": state},
        )
    if state != "escalated" or request.get("escalation_source") != "declined":
        raise TaskError(
            language.failure(
                f"درخواست همتا `{request.get('id')}` در وضعیت `{state}` است",
                f"`request {action}` به اعتراض به یک رد نیاز دارد؛ وضعیت را با `request status` ببینید",
            ),
            code="REQUEST_NOT_ESCALATED",
            details={"request_id": request.get("id"), "state": state},
        )


def contest(
    vault: Path,
    *,
    sprint: str,
    request_id: str,
    actor: str | None = None,
    reason: str | None = None,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """The creator, or any admin, contests a decline inside its one-day window."""
    text = str(reason or "").strip()
    if not text:
        raise UsageError("--reason is required to contest a decline")
    actor_name = rbac.normalize(actor)
    identity = draft_commands.resolve_identity(vault, actor_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    _require_scrum(context)
    _require_sprint_open(context, action="contest")
    now = _now(context, now_value)
    creator, creator_path, metadata, request = _load_request(
        vault, context["name"], request_id
    )
    target = rbac.normalize(request.get("target"))
    contestant = identity.actor.username
    if contestant == target or not (
        contestant == creator or rbac.is_admin(contestant, env)
    ):
        raise Unauthorized(
            language.failure(
            "فقط سازنده یا مدیر می‌تواند به این رد اعتراض کند",
            "اگر مسئول هستید، با سازنده یا مدیر هماهنگ کنید",
        ),
            details={
                "reason": "not_a_participant",
                "actor": contestant or None,
                "creator": creator,
            },
        )
    _require_contestable(request, now=now, request_id=request_id)
    at = model.now_iso()
    warnings = list(state.warnings)
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: رد {request_id} بازپس‌گیری می‌شد و به تصمیم مدیر می‌رفت",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "contest_decline",
                        "path": str(creator_path),
                        "request_id": request_id,
                        "by": contestant,
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data={"request_id": request_id},
        )
    with locking.lock_for(creator_path):
        stored_metadata, _body = draft_commands.load_draft(creator_path)
        capture.check_base_revision(stored_metadata, creator_path, base_revision)
        stored = peer.find_request(stored_metadata, request_id)
        if stored is None:
            raise TaskError(
                language.failure(
                f"درخواست همتا `{request_id}` در پیش‌نویس سازنده نیست",
                "شناسه را با `request status` بررسی کنید",
            ),
                code="REQUEST_NOT_FOUND",
                details={"request_id": request_id},
            )
        _require_contestable(stored, now=now, request_id=request_id)
        peer.mark_contest(stored, by=contestant, reason=text, at=at)
        capture.audit(
            stored_metadata,
            actor=contestant,
            role=identity.actor_role,
            action="request.contested",
            task_id=request_id,
            detail=f"contest by {contestant}: {text}",
        )
        capture.finish(stored_metadata, actor=contestant, material_change=False)
        capture.validate_and_save(creator_path, stored_metadata)
    admins = rbac.admins(env)
    return envelope.ok(
        f"اعتراض روی {request_id} ثبت شد؛ پرونده برای تصمیم مدیر باز شد",
        data={
            "path": str(creator_path),
            "revision": stored_metadata.get("revision"),
            "request": peer.request_summary(stored, reveal_decline=True),
            "delivery": {
                "admins": admins,
                "channel": "peer_escalation",
                "note": "پویش بعدی پرونده را در پیام خصوصی برای هر ادمین می‌فرستد",
            },
        },
        warnings=warnings,
    )


def _require_contestable(
    request: Mapping[str, Any], *, now: datetime, request_id: str
) -> None:
    decline = request.get("decline")
    contest = request.get("contest")
    if not isinstance(decline, Mapping) or decline.get("appealable") is not True:
        raise TaskError(
            language.failure(
                "این درخواست دیگر قابل اعتراض نیست",
                "وضعیت آن را با `request status` ببینید و اگر کار تغییر کرده درخواست تازه‌ای بسازید",
            ),
            code="REQUEST_NOT_CONTESTABLE",
            details={"request_id": request_id, "state": request.get("state")},
        )
    if isinstance(contest, Mapping) and contest.get("outcome") not in (None, "pending"):
        raise TaskError(
            language.failure(
                "این رد یک بار به تصمیم مدیر رفته و تصمیمش گرفته شده است",
                "با `request status` نتیجه را ببینید",
            ),
            code="REQUEST_NOT_CONTESTABLE",
            details={
                "request_id": request_id,
                "contest_outcome": contest.get("outcome"),
            },
        )
    if request.get("state") != "target_declined":
        raise TaskError(
            language.failure(
                "این درخواست در وضعیتی نیست که اعتراض بپذیرد",
                "با `request status` وضعیت را ببینید",
            ),
            code="REQUEST_NOT_CONTESTABLE",
            details={"request_id": request_id, "state": request.get("state")},
        )
    deadline = peer.contest_deadline_moment(request, now)
    if deadline is None or now > deadline:
        raise TaskError(
            language.failure(
                "مهلت یک‌روزه اعتراض به این رد گذشته است",
                "رد نهایی است؛ فقط اگر کار را واقعاً تغییر داده‌اید درخواست تازه‌ای بسازید",
            ),
            code="REQUEST_CONTEST_WINDOW_CLOSED",
            details={
                "request_id": request_id,
                "contest_deadline": (
                    decline.get("contest_deadline") if isinstance(decline, Mapping) else None
                ),
            },
        )


def uphold(
    vault: Path,
    *,
    sprint: str,
    admin: str | None = None,
    request_id: str,
    reason: str | None = None,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """A manager agrees with the decline: it becomes final and the creator knows."""
    text = str(reason or "").strip()
    if not text:
        raise UsageError("--reason is required to uphold a decline")
    admin_name = rbac.require_admin(admin, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    _require_scrum(context)
    now = _now(context, now_value)
    creator, creator_path, metadata, request = _load_request(
        vault, context["name"], request_id
    )
    admin_name, conflict_roles = _decision_admin(request, admin=admin_name, env=env)
    _require_declined_escalation(request, action="uphold")
    at = model.now_iso()
    warnings = list(state.warnings)
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: رد {request_id} نهایی می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "uphold_decline",
                        "path": str(creator_path),
                        "request_id": request_id,
                        "by": admin_name,
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data={"request_id": request_id},
        )
    with locking.lock_for(creator_path):
        stored_metadata, _body = draft_commands.load_draft(creator_path)
        capture.check_base_revision(stored_metadata, creator_path, base_revision)
        stored = peer.find_request(stored_metadata, request_id)
        if stored is None:
            raise TaskError(
                language.failure(
                f"درخواست همتا `{request_id}` در پیش‌نویس سازنده نیست",
                "شناسه را با `request status` بررسی کنید",
            ),
                code="REQUEST_NOT_FOUND",
                details={"request_id": request_id},
            )
        _require_declined_escalation(stored, action="uphold")
        peer.mark_contest_decided(
            stored, outcome="upheld", by=admin_name, at=at, note=text
        )
        peer.close_decline_window(stored, at=at)
        stored["state"] = "target_declined"
        stored["updated_at"] = at
        capture.audit(
            stored_metadata,
            actor=admin_name,
            role="manager",
            action="request.uphold",
            task_id=request_id,
            detail=f"uphold {request_id}: the decline stands: {text}",
        )
        if conflict_roles:
            peer.mark_self_decided(stored, roles=conflict_roles, at=at)
            capture.audit(
                stored_metadata,
                actor=admin_name,
                role="manager",
                action="request.self_decided",
                task_id=request_id,
                detail=f"uphold {request_id} role={','.join(conflict_roles)}",
            )
        capture.finish(stored_metadata, actor=admin_name, material_change=False)
        capture.validate_and_save(creator_path, stored_metadata)
    delivered = True
    if conflict_roles and admin_name == creator:
        delivered = False
    else:
        try:
            _deliver(
                vault,
                str(context["name"]),
                text=peer.render_uphold_notice(
                    stored,
                    admin=admin_name,
                    creator_display=_creator_display(_mapping(vault), creator),
                ),
                recipient=creator,
                sequence=f"uphold:{request_id}",
            )
        except mattermost.MattermostUnavailable as exc:
            delivered = False
            warnings.append(
                language.failure(
                    f"the uphold was saved but the DM to {creator} failed ({exc})",
                    "پویش بعدی دوباره تلاش می‌کند؛ این خطا را به مدیر سیستم بگویید",
                    reader="operator",
                )
            )
    return envelope.ok(
        f"{admin_name} رد {request_id} را تأیید کرد؛ درخواست نهایی شد",
        data={
            "path": str(creator_path),
            "revision": stored_metadata.get("revision"),
            "request": peer.request_summary(stored, reveal_decline=True),
            "delivery": {"sent": delivered, "recipient": creator},
            "self_decided": bool(conflict_roles),
            "conflict_roles": list(conflict_roles),
        },
        warnings=warnings,
    )


# ── Withdraw ────────────────────────────────────────────────────────────────


def withdraw(
    vault: Path,
    *,
    sprint: str,
    request_id: str,
    actor: str | None = None,
    reason: str | None = None,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    actor_name = rbac.normalize(actor)
    identity = draft_commands.resolve_identity(vault, actor_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    _require_scrum(context)
    now = _now(context, now_value)
    creator, creator_path, _metadata, request = _load_request(vault, context["name"], request_id)
    _actor_is(
        identity.actor.username,
        creator,
        "REQUEST_NOT_CREATOR",
        language.failure(
            "فقط سازنده درخواست همتا می‌تواند آن را پس بگیرد",
            "با سازنده هماهنگ کنید",
        ),
        reason="not_the_creator",
    )
    if request.get("state") == "cancelled":
        return envelope.ok(
            f"درخواست همتا {request_id} از قبل لغو شده است؛ چیزی تغییر نکرد",
            data={"request": peer.request_summary(request)},
        )
    if request.get("state") in peer.ACCEPTED_STATES or request.get("task_id"):
        raise TaskError(
            language.failure(
                f"درخواست همتا `{request_id}` پیش‌تر پذیرفته شده است",
                "پذیرش را نمی‌توان پس گرفت؛ با مسئول یا مدیر هماهنگ کنید",
            ),
            code="REQUEST_ALREADY_ACCEPTED",
            details={"request_id": request_id, "task_id": request.get("task_id")},
        )
    if request.get("state") not in peer.OPEN_STATES:
        raise _not_open(request_id, request.get("state"), "پس‌گرفتن")
    contest_mode = (
        request.get("state") == "escalated"
        and request.get("escalation_source") == "declined"
    )
    at = model.now_iso()
    warnings = list(state.warnings)
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: {request_id} پس گرفته می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": (
                            "withdraw_contest" if contest_mode else "withdraw_request"
                        ),
                        "path": str(creator_path),
                        "request_id": request_id,
                        "cancellation_reason": (
                            None if contest_mode else "creator_withdrew"
                        ),
                        "next_revision": _metadata.get("revision"),
                    }
                ]
            },
            data={"request_id": request_id, "contest": contest_mode},
        )
    with locking.lock_for(creator_path):
        metadata, _body = draft_commands.load_draft(creator_path)
        capture.check_base_revision(metadata, creator_path, base_revision)
        stored = peer.find_request(metadata, request_id)
        if stored is None:
            raise TaskError(
                language.failure(
                f"درخواست همتا `{request_id}` در پیش‌نویس سازنده نیست",
                "شناسه را با `request status` بررسی کنید",
            ),
                code="REQUEST_NOT_FOUND",
                details={"request_id": request_id},
            )
        if stored.get("state") in peer.ACCEPTED_STATES or stored.get("task_id"):
            raise TaskError(
                language.failure(
                f"درخواست همتا `{request_id}` پیش‌تر پذیرفته شده است",
                "پذیرش را نمی‌توان پس گرفت؛ با مسئول یا مدیر هماهنگ کنید",
            ),
                code="REQUEST_ALREADY_ACCEPTED",
                details={"request_id": request_id, "task_id": stored.get("task_id")},
            )
        if stored.get("state") not in peer.OPEN_STATES:
            raise _not_open(request_id, stored.get("state"), "پس‌گرفتن")
        if contest_mode:
            peer.mark_contest_decided(
                stored,
                outcome="withdrawn",
                by=identity.actor.username,
                at=at,
                note=str(reason or "").strip() or None,
            )
            peer.close_decline_window(stored, at=at)
            stored["state"] = "target_declined"
            stored["updated_at"] = at
            capture.audit(
                metadata,
                actor=identity.actor.username,
                role="developer",
                action="request.contest_withdrawn",
                task_id=request_id,
                detail="the creator dropped the contest; the decline stands",
            )
        else:
            peer.cancel(stored, reason="creator_withdrew", at=at)
            if str(reason or "").strip():
                stored["note"] = str(reason).strip()
            capture.audit(
                metadata,
                actor=identity.actor.username,
                role="developer",
                action="request.withdrawn",
                task_id=request_id,
                detail="creator withdrew the request",
            )
        capture.finish(metadata, actor=identity.actor.username, material_change=False)
        capture.validate_and_save(creator_path, metadata)
    return envelope.ok(
        (
            f"اعتراض روی {request_id} پس گرفته شد؛ رد مسئول به قوت خود می‌ماند"
            if contest_mode
            else f"درخواست همتا {request_id} پس گرفته شد؛ دیگر منتظر {request.get('target')} نیست"
        ),
        data={
            "path": str(creator_path),
            "revision": metadata.get("revision"),
            "request": peer.request_summary(stored, reveal_decline=True),
            "contest": contest_mode,
        },
        warnings=warnings,
    )


# ── Status (with lazy reconciliation) ───────────────────────────────────────


def _reconcile_reason(
    request: Mapping[str, Any],
    *,
    vault: Path,
    context: Mapping[str, Any] | None,
    method: str,
    status: str,
    end_date: date | None,
    mapping: Mapping[str, Mapping[str, Any]],
    exemptions: set[str],
    now: datetime,
) -> str | None:
    target = rbac.normalize(request.get("target"))
    return peer.cancellation_reason(
        request,
        now=now,
        method=method,
        status=status,
        end_date=end_date,
        target_exempt=target in exemptions,
        target_mapped=target in mapping,
    )


def _contest_expiry(
    request: Mapping[str, Any],
    *,
    now: datetime,
    status: str,
    end_date: date | None,
) -> bool:
    """An open contest at sprint close expires; it never outlives its sprint."""
    contest = request.get("contest")
    if not isinstance(contest, Mapping) or contest.get("outcome") != "pending":
        return False
    if status == "completed":
        return True
    return end_date is not None and now.date() >= end_date


def _decline_window_closed(request: Mapping[str, Any], now: datetime) -> bool:
    """The one-day window passed with no contest: final and unappealable."""
    if request.get("state") != "target_declined":
        return False
    decline = request.get("decline")
    if not isinstance(decline, Mapping) or decline.get("appealable") is not True:
        return False
    if isinstance(request.get("contest"), Mapping):
        return False
    deadline = peer.contest_deadline_moment(request, now)
    return deadline is not None and now > deadline


def status(
    vault: Path,
    *,
    sprint: str,
    request_id: str,
    actor: str | None = None,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    actor_name = rbac.normalize(actor)
    identity = draft_commands.resolve_identity(vault, actor_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context_name = draft_commands._safe_sprint_name(sprint)
    creator, creator_path, _metadata, request = _load_request(vault, context_name, request_id)
    target = rbac.normalize(request.get("target"))
    admin = rbac.is_admin(identity.actor.username, env)
    if identity.actor.username not in (creator, target) and not admin:
        raise Unauthorized(
            language.failure(
            "فقط سازنده، مسئول یا مدیر می‌تواند این درخواست همتا را ببیند",
            "با سازنده یا مدیر هماهنگ کنید",
        ),
            details={"reason": "not_a_participant", "actor": identity.actor.username},
        )
    try:
        context: dict[str, Any] | None = sprint_context(
            vault, context_name, config_path=config_path
        )
    except TaskError:
        context = None
    now = _now(context, now_value) if context is not None else review_commands.parse_now(
        now_value, _grace_timezone(vault, None, config_path)
    )
    mapping = _mapping(vault)
    exemptions = _exempt_developers(vault, context_name)
    method = context["method"] if context is not None else str(
        _raw_sprint(vault, context_name).get("method") or "scrum"
    ).strip().lower()
    raw_status = (
        context["status"]
        if context is not None
        else str(_raw_sprint(vault, context_name).get("status") or "").strip().lower()
    )
    end_date = context["end_date"] if context is not None else None
    reason = _reconcile_reason(
        request,
        vault=vault,
        context=context,
        method=method,
        status=raw_status,
        end_date=end_date,
        mapping=mapping,
        exemptions=exemptions,
        now=now,
    )
    warnings = list(state.warnings)
    revision = _metadata.get("revision")
    viewer_is_target = identity.actor.username == target
    preview = (
        peer.projected_capacity(
            draft_commands.load_draft(
                draft_commands.draft_path(vault, context_name, target)
            )[0]
            if draft_commands.draft_path(vault, context_name, target).is_file()
            else None,
            request.get("hours_needed"),
        )
        if viewer_is_target
        else None
    )
    if reason is not None:
        at = model.now_iso()
        if effective_dry_run:
            return envelope.ok(
                f"اجرای آزمایشی: {request_id} لغو می‌شد ({reason})",
                code="DRY_RUN",
                dry_run=True,
                details={
                    "planned": [
                        {
                            "action": "cancel_request",
                            "path": str(creator_path),
                            "request_id": request_id,
                            "cancellation_reason": reason,
                            "next_revision": _metadata.get("revision"),
                        }
                    ]
                },
                data={"request": peer.request_summary(request)},
            )
        with locking.lock_for(creator_path):
            metadata, _body = draft_commands.load_draft(creator_path)
            capture.check_base_revision(metadata, creator_path, base_revision)
            stored = peer.find_request(metadata, request_id)
            if stored is None:
                raise TaskError(
                    language.failure(
                f"درخواست همتا `{request_id}` در پیش‌نویس سازنده نیست",
                "شناسه را با `request status` بررسی کنید",
            ),
                    code="REQUEST_NOT_FOUND",
                    details={"request_id": request_id},
                )
            current_reason = _reconcile_reason(
                stored,
                vault=vault,
                context=context,
                method=method,
                status=raw_status,
                end_date=end_date,
                mapping=mapping,
                exemptions=exemptions,
                now=now,
            )
            if current_reason is not None:
                peer.cancel(stored, reason=current_reason, at=at)
                capture.audit(
                    metadata,
                    actor=identity.actor.username,
                    role=identity.actor_role,
                    action="request.cancelled",
                    task_id=request_id,
                    detail=f"cancelled: {current_reason}",
                )
                capture.finish(metadata, actor=identity.actor.username, material_change=False)
                capture.validate_and_save(creator_path, metadata)
                reason = current_reason
                revision = metadata.get("revision")
            request = stored
    expired = _contest_expiry(
        request, now=now, status=raw_status, end_date=end_date
    )
    closed = _decline_window_closed(request, now)
    if expired or closed:
        if effective_dry_run:
            return envelope.ok(
                (
                    f"اجرای آزمایشی: اعتراض {request_id} با بسته شدن اسپرینت منقضی می‌شد"
                    if expired
                    else f"اجرای آزمایشی: مهلت اعتراض {request_id} بسته می‌شد"
                ),
                code="DRY_RUN",
                dry_run=True,
                details={
                    "planned": [
                        {
                            "action": "expire_contest" if expired else "close_decline_window",
                            "path": str(creator_path),
                            "request_id": request_id,
                            "next_revision": _metadata.get("revision"),
                        }
                    ]
                },
                data={"request": peer.request_summary(request, reveal_decline=True)},
            )
        at = model.now_iso()
        with locking.lock_for(creator_path):
            metadata, _body = draft_commands.load_draft(creator_path)
            capture.check_base_revision(metadata, creator_path, base_revision)
            stored = peer.find_request(metadata, request_id)
            if stored is None:
                raise TaskError(
                    language.failure(
                f"درخواست همتا `{request_id}` در پیش‌نویس سازنده نیست",
                "شناسه را با `request status` بررسی کنید",
            ),
                    code="REQUEST_NOT_FOUND",
                    details={"request_id": request_id},
                )
            if _contest_expiry(stored, now=now, status=raw_status, end_date=end_date):
                peer.mark_contest_decided(
                    stored,
                    outcome="expired",
                    by="scheduler",
                    at=at,
                    note="the sprint closed with the contest open",
                )
                peer.close_decline_window(stored, at=at)
                stored["state"] = "target_declined"
                stored["updated_at"] = at
                capture.audit(
                    metadata,
                    actor="scheduler",
                    role="scheduler",
                    action="request.contest_expired",
                    task_id=request_id,
                    detail="the contest was open at sprint close",
                )
                capture.finish(metadata, actor="scheduler", material_change=False)
                capture.validate_and_save(creator_path, metadata)
                expired = True
            elif _decline_window_closed(stored, now):
                peer.close_decline_window(stored, at=at)
                capture.finish(metadata, actor=identity.actor.username, material_change=False)
                capture.validate_and_save(creator_path, metadata)
                closed = True
            request = stored
            revision = metadata.get("revision")
    summary = peer.request_summary(
        request,
        capacity_preview=preview,
        reveal_decline=True,
    )
    if viewer_is_target:
        # The target is never told they were contested; the band is their own.
        summary["contest"] = None
    if reason is not None:
        message = f"درخواست همتا {request_id} لغو شده است ({reason})"
    else:
        message = f"درخواست همتا {request_id} در وضعیت {request.get('state')} است"
        if request.get("deadline_at") and peer.is_open(request):
            message += f"؛ مهلت {request.get('deadline_at')}"
    return envelope.ok(
        message,
        data={
            "path": str(creator_path),
            "sprint": context_name,
            "revision": revision,
            "request": summary,
            "reconciled": reason,
            "contest_expired": bool(expired),
        },
        warnings=warnings,
    )


def expire_contests(
    vault: Path,
    *,
    sprint: str,
    now_value: str | None = None,
    dry_run: bool = False,
    notify: bool = True,
    config_path: str | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """At sprint close an open contest expires; the decline keeps its band.

    Called by the close tick for a completed sprint. It is idempotent: an
    outcome that is no longer ``pending`` is left alone, and the decline's
    reason band and code are never rewritten — expiry does not invent a reason.
    """
    context = sprint_context(vault, sprint, config_path=config_path)
    now = _now(context, now_value)
    status = str(context.get("status") or "")
    end_date = context["end_date"]
    drafts = review_commands.load_drafts(vault, str(context["name"]))
    expired: list[dict[str, Any]] = []
    warnings: list[str] = []
    for creator in sorted(drafts):
        path = draft_commands.draft_path(vault, str(context["name"]), creator)
        for request in peer.ordered_requests(drafts[creator]):
            if not _contest_expiry(
                request, now=now, status=status, end_date=end_date
            ):
                continue
            entry: dict[str, Any] = {
                "request_id": request.get("id"),
                "creator": creator,
                "target": request.get("target"),
            }
            if dry_run:
                expired.append(entry)
                continue
            at = model.now_iso()
            with locking.lock_for(path):
                metadata, _body = draft_commands.load_draft(path)
                stored = peer.find_request(metadata, str(request.get("id")))
                if stored is None or not _contest_expiry(
                    stored, now=now, status=status, end_date=end_date
                ):
                    continue
                peer.mark_contest_decided(
                    stored,
                    outcome="expired",
                    by="scheduler",
                    at=at,
                    note="the sprint closed with the contest open",
                )
                peer.close_decline_window(stored, at=at)
                stored["state"] = "target_declined"
                stored["updated_at"] = at
                capture.audit(
                    metadata,
                    actor="scheduler",
                    role="scheduler",
                    action="request.contest_expired",
                    task_id=str(stored.get("id")),
                    detail="the contest was open at sprint close",
                )
                capture.finish(metadata, actor="scheduler", material_change=False)
                capture.validate_and_save(path, metadata)
            entry["at"] = at
            expired.append(entry)
            if notify:
                try:
                    _deliver(
                        vault,
                        str(context["name"]),
                        text=peer.render_contest_expired_notice(
                            stored, sprint=str(context["name"])
                        ),
                        recipient=creator,
                        sequence=f"contest-expired:{entry['request_id']}",
                    )
                except mattermost.MattermostUnavailable as exc:
                    warnings.append(
                        language.failure(
                            f"contest {entry['request_id']} expired but the DM to "
                            f"{creator} failed ({exc})",
                            "اعتراض منقضی شد و رد به قوت خود می‌ماند؛ این خطا را به مدیر سیستم بگویید",
                            reader="operator",
                        )
                    )
    return {
        "sprint": str(context["name"]),
        "status": "dry_run" if dry_run else "expired",
        "expired": expired,
        "warnings": warnings,
    }


# ── Manager decisions on an escalated request ────────────────────────────────
_OVERLOAD_GATE_REASONS = frozenset(
    {
        plan_engine.GATE_OVERLOAD_UNCONSENTED,
        plan_engine.GATE_CONSENT_STALE,
        plan_engine.GATE_ZERO_CAPACITY,
    }
)


def _decision_admin(
    request: Mapping[str, Any], *, admin: str | None, env: dict[str, str] | None
) -> tuple[str, list[str]]:
    """Enforce MM_ADMIN_USERS and return the admin's conflict roles (D3).

    An admin is never pointed at a second admin, sole or not (ADR 0005). Being
    the creator or the target is a mark on the decision, not a refusal: the
    roles ride into ``request.self_decided`` and the audit entry.
    """
    admin_name = rbac.require_admin(admin, env)
    creator = peer.creator_of(str(request.get("id") or ""))
    target = rbac.normalize(request.get("target"))
    roles = [
        role
        for role, party in (("creator", creator), ("target", target))
        if admin_name == party
    ]
    return admin_name, roles


def _require_escalated(request: Mapping[str, Any], *, action: str) -> None:
    state = str(request.get("state") or "")
    if state == "target_declined":
        raise TaskError(
            language.failure(
                f"درخواست همتا `{request.get('id')}` رد شده است",
                "اعتراض فقط تا مهلت یک‌روزه ممکن است؛ پس از آن مدیر رد را تأیید یا "
                "کار را به‌صورت تسک واگذارشده می‌سازد",
            ),
            code="ALREADY_DECIDED",
            details={"request_id": request.get("id"), "state": state, "winner": state},
        )
    if state in peer.ACCEPTED_STATES or state == "cancelled":
        raise TaskError(
            language.failure(
                f"درخواست همتا `{request.get('id')}` در وضعیت `{state}` است",
                f"`request {action}` در این وضعیت ممکن نیست؛ وضعیت را با `request status` ببینید",
            ),
            code="ALREADY_DECIDED",
            details={"request_id": request.get("id"), "state": state, "winner": state},
        )
    if state != "escalated":
        raise TaskError(
            language.failure(
                f"درخواست همتا `{request.get('id')}` در وضعیت `{state}` است",
                f"`request {action}` به درخواست ارجاع‌شده نیاز دارد؛ وضعیت را با `request status` ببینید",
            ),
            code="REQUEST_NOT_ESCALATED",
            details={"request_id": request.get("id"), "state": state},
        )


def _overload_gate(metadata: Mapping[str, Any]) -> str | None:
    if metadata.get("capacity_status") != "computed":
        return None
    gate = plan_engine.review_gate(metadata)
    if any(reason in _OVERLOAD_GATE_REASONS for reason in gate.reasons):
        return "overload_consent_required"
    return None


def _build_override_task(
    metadata: dict[str, Any],
    *,
    request: Mapping[str, Any],
    creator: str,
    target: str,
    admin: str,
    reason: str,
    at: str,
    now: datetime,
    context: Mapping[str, Any],
    conflict_roles: Sequence[str] = (),
    after_decline: bool = False,
) -> dict[str, Any]:
    fields = peer.override_task_fields(
        request,
        target=target,
        creator=creator,
        at=at,
        phase=peer.phase_for(now, start_date=context["start_date"]),
        admin=admin,
        reason=reason,
        after_decline=after_decline,
    )
    tasks = metadata.get("tasks")
    if not isinstance(tasks, list):
        tasks = []
        metadata["tasks"] = tasks
    task_id = model.next_task_id(target, tasks)
    task = capture.new_task(
        task_id=task_id,
        creator=creator,
        assignee=target,
        developer=target,
        at=at,
        title=fields["title"],
        cause=fields["cause"],
        proposed_solution=fields["proposed_solution"],
        acceptance_criteria=fields["acceptance_criteria"],
        hours_needed=fields["hours_needed"],
    )
    task.update(
        {
            "origin": fields["origin"],
            "phase": fields["phase"],
            "state": fields["state"],
            "peer_request_id": fields["peer_request_id"],
            "peer_accepted_by": None,
            "peer_accepted_at": None,
            "peer_override": True,
            "override_by": admin,
            "override_at": at,
            "override_reason": reason,
            "override_after_decline": bool(after_decline),
            "manager_consent": fields["manager_consent"],
            "manager_consent_by": admin,
            "manager_consent_at": at,
            "consent_source": fields["consent_source"],
            "self_consented": False,
            "assignee_confirmation": {"state": "not_required", "at": None, "note": None},
        }
    )
    task.update(peer.dedup_fields(request))
    if conflict_roles:
        # D3: the task created by a self-decided override keeps its
        # consent_source (peer_override) and carries the conflict alongside it.
        task["self_decided"] = True
        task["conflict_roles"] = list(dict.fromkeys(conflict_roles))
    task["consent_hash"] = plan_engine.task_hash(task)
    task["updated_by"] = admin
    tasks.append(task)
    return task


def _load_target_metadata(
    vault: Path, context: Mapping[str, Any], target: str
) -> dict[str, Any] | None:
    path = draft_commands.draft_path(vault, str(context["name"]), target)
    if not path.is_file():
        return None
    metadata, _body = draft_commands.load_draft(path)
    return metadata


def override(
    vault: Path,
    *,
    sprint: str,
    admin: str | None = None,
    request_id: str,
    reason: str | None = None,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """A manager creates the task after a missed deadline, without acceptance."""
    text = str(reason or "").strip()
    if not text:
        raise UsageError("--reason is required to override a peer request")
    admin_name = rbac.require_admin(admin, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    _require_scrum(context)
    now = _now(context, now_value)
    creator, creator_path, _metadata, request = _load_request(
        vault, context["name"], request_id
    )
    admin_name, conflict_roles = _decision_admin(request, admin=admin_name, env=env)
    _require_escalated(request, action="override")
    after_decline = (
        request.get("escalation_source") == "declined"
        and str(request.get("state")) == "escalated"
    )
    if after_decline and peer.reason_band_of(request) == "wrong_ask":
        raise TaskError(
            language.failure(
                "رد مسئول در باند `wrong_ask` است و جایگزینی روی آن مجاز نیست",
                "رد را با `request uphold` نهایی کنید یا کار را برای سازنده روشن کنید",
            ),
            code="REQUEST_OVERRIDE_NOT_ALLOWED_FOR_REASON",
            details={
                "request_id": request_id,
                "reason_band": peer.reason_band_of(request),
            },
        )
    target = rbac.normalize(request.get("target"))
    target_path = draft_commands.draft_path(vault, context["name"], target)
    warnings = list(state.warnings)
    at = model.now_iso()
    sprint_ref = draft_commands.SprintRef(
        name=context["name"], number=context["number"], registered=True
    )

    target_metadata = _load_target_metadata(vault, context, target)
    existing = (
        _task_for_request(target_metadata, request_id)
        if isinstance(target_metadata, Mapping)
        else None
    )
    task_id = (
        str(existing.get("id"))
        if existing is not None
        else model.next_task_id(
            target, (target_metadata or {}).get("tasks") or []
        )
    )

    if effective_dry_run:
        hours = float(request.get("hours_needed") or 0)
        capacity = peer.capacity_snapshot(target_metadata)
        planned = float(capacity.get("planned_hours") or 0) + hours
        capacity_hours = capacity.get("capacity_hours")
        would_gate = bool(capacity_hours is not None and planned > float(capacity_hours))
        return envelope.ok(
            f"اجرای آزمایشی: {request_id} جایگزین می‌شد و {task_id} برای {target} ساخته می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "create_override_task",
                        "path": str(target_path),
                        "request_id": request_id,
                        "task_id": task_id,
                        "state": "approved",
                        "manager_consent": "approved",
                        "consent_source": "peer_override",
                        "peer_override": True,
                        "override_by": admin_name,
                        "override_reason": text,
                        "gate_reason": "overload_consent_required" if would_gate else None,
                        "dm_recipient": target,
                        "next_revision": (target_metadata or {}).get("revision"),
                    }
                ]
            },
            data={"request_id": request_id, "task": {"id": task_id}},
            warnings=warnings,
        )

    gate_reason: str | None = None
    idempotent = False
    with locking.lock_for(target_path):
        target_identity = draft_commands.resolve_identity(vault, target, target, env=env)
        metadata, _created, build_warnings = capture.load_or_build(
            vault, target_identity, sprint_ref, at=at
        )
        warnings.extend(build_warnings)
        capture.check_base_revision(metadata, target_path, base_revision)
        found = _task_for_request(metadata, request_id)
        if found is not None:
            task = dict(found)
            idempotent = True
            gate_reason = (
                str((task.get("jira") or {}).get("gate_reason") or "") or None
            )
        else:
            task = _build_override_task(
                metadata,
                request=request,
                creator=creator,
                target=target,
                admin=admin_name,
                reason=text,
                at=at,
                now=now,
                context=context,
                conflict_roles=conflict_roles,
                after_decline=after_decline,
            )
            capture.audit(
                metadata,
                actor=admin_name,
                role="manager",
                action="peer.overridden",
                task_id=str(task.get("id")),
                detail=f"override on {request_id}: {text}",
            )
            capture.finish(metadata, actor=admin_name, material_change=False)
            _recompute_capacity(vault, context, metadata, actor=admin_name)
            gate_reason = _overload_gate(metadata)
            if gate_reason:
                jira = task.get("jira")
                if isinstance(jira, dict):
                    jira["write_status"] = "gated"
                    jira["gate_reason"] = gate_reason
                capture.audit(
                    metadata,
                    actor=admin_name,
                    role="manager",
                    action="task.gated",
                    task_id=str(task.get("id")),
                    detail="overload consent is still required for an override",
                )
            capture.validate_and_save(target_path, metadata)
        target_metadata = metadata

    with locking.lock_for(creator_path):
        creator_metadata, _body = draft_commands.load_draft(creator_path)
        stored = peer.find_request(creator_metadata, request_id)
        if stored is None:
            raise TaskError(
                language.failure(
                    f"درخواست همتا `{request_id}` هنگام جایگزینی ناپدید شد",
                    "وضعیت را با `request status` ببینید و در صورت نیاز دوباره تلاش کنید",
                ),
                code="REQUEST_NOT_FOUND",
                details={"request_id": request_id},
            )
        if stored.get("state") != "overridden":
            _require_escalated(stored, action="override")
            peer.mark_overridden(
                stored,
                task_id=str(task.get("id")),
                admin=admin_name,
                reason=text,
                at=at,
            )
            capture.audit(
                creator_metadata,
                actor=admin_name,
                role="manager",
                action="request.overridden",
                task_id=request_id,
                detail=f"task {task.get('id')} in {target}'s Draft: {text}",
            )
            if after_decline:
                capture.audit(
                    creator_metadata,
                    actor=admin_name,
                    role="manager",
                    action="request.override_after_decline",
                    task_id=request_id,
                    detail=f"band {peer.reason_band_of(stored)}; task {task.get('id')}",
                )
            if conflict_roles:
                peer.mark_self_decided(stored, roles=conflict_roles, at=at)
                capture.audit(
                    creator_metadata,
                    actor=admin_name,
                    role="manager",
                    action="request.self_decided",
                    task_id=request_id,
                    detail=f"override {request_id} role={','.join(conflict_roles)}",
                )
            capture.finish(creator_metadata, actor=admin_name, material_change=False)
            capture.validate_and_save(creator_path, creator_metadata)

    capacity = peer.capacity_snapshot(target_metadata)
    creator_display = _creator_display(_mapping(vault), creator)
    dm = peer.render_override_dm(
        stored,
        admin=admin_name,
        creator_display=creator_display,
        capacity=capacity,
        reason=text,
        gate_reason=gate_reason,
        self_decided=bool(conflict_roles),
    )
    delivered = True
    delivery_skipped = None
    if conflict_roles and admin_name == target:
        # D3: no notice to the decider; the digest line is the record.
        delivered = False
        delivery_skipped = "self_decided"
    else:
        try:
            _deliver(
                vault,
                str(context["name"]),
                text=dm,
                recipient=target,
                sequence=f"override:{request_id}",
            )
        except mattermost.MattermostUnavailable as exc:
            delivered = False
            warnings.append(
                language.failure(
                    f"the override was saved but the DM to {target} failed ({exc})",
                    "تسک تأییدشده می‌ماند و پویش بعدی دوباره تلاش می‌کند",
                    reader="operator",
                )
            )
    warnings.extend(
        checkpoint.checkpoint(
            vault, developer=target, sprint=context["name"], event="task ready"
        )
    )
    creator_notice = {"sent": False, "recipient": creator, "skipped": None}
    if after_decline:
        if admin_name == creator:
            creator_notice["skipped"] = "self_decided"
        else:
            try:
                _deliver(
                    vault,
                    str(context["name"]),
                    text=peer.render_after_decline_override_notice(
                        stored, admin=admin_name, task_id=str(task.get("id"))
                    ),
                    recipient=creator,
                    sequence=f"after-decline:{request_id}",
                )
                creator_notice["sent"] = True
            except mattermost.MattermostUnavailable as exc:
                warnings.append(
                    language.failure(
                        f"the override was saved but the DM to {creator} failed ({exc})",
                        "پویش بعدی دوباره تلاش می‌کند؛ این خطا را به مدیر سیستم بگویید",
                        reader="operator",
                    )
                )
    return envelope.ok(
        f"{admin_name} {request_id} را جایگزین کرد؛ {task.get('id')} در "
        f"پیش‌نویس {target} تأیید شد" + (" و هنوز تأیید اضافه‌بار می‌خواهد" if gate_reason else ""),
        data={
            "path": str(target_path),
            "creator_path": str(creator_path),
            "sprint": context["name"],
            "revision": target_metadata.get("revision"),
            "idempotent": idempotent,
            "request": peer.request_summary(stored, reveal_decline=True),
            "task": intake.task_summary(task, developer=target),
            "capacity": capacity,
            "gate": {"reason": gate_reason} if gate_reason else None,
            "after_decline": after_decline,
            "self_decided": bool(conflict_roles),
            "conflict_roles": list(conflict_roles),
            "delivery": {
                "sent": delivered,
                "recipient": target,
                "skipped": delivery_skipped,
            },
            "creator_delivery": creator_notice,
        },
        warnings=warnings,
    )


def extend(
    vault: Path,
    *,
    sprint: str,
    admin: str | None = None,
    request_id: str,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """Move an escalated deadline one working day, once."""
    admin_name = rbac.require_admin(admin, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    _require_scrum(context)
    now = _now(context, now_value)
    creator, creator_path, metadata, request = _load_request(
        vault, context["name"], request_id
    )
    admin_name, conflict_roles = _decision_admin(request, admin=admin_name, env=env)
    request_state = str(request.get("state") or "")
    if request_state == "target_declined" or (
        request_state == "escalated" and request.get("escalation_source") == "declined"
    ):
        raise TaskError(
            language.failure(
                "درخواستی که رد شده تمدید نمی‌شود",
                "اگر کار را واقعاً تغییر داده‌اید درخواست تازه‌ای بسازید",
            ),
            code="REQUEST_NOT_EXTENDABLE_AFTER_DECLINE",
            details={"request_id": request_id, "state": request_state},
        )
    if (
        request_state in peer.ACCEPTED_STATES
        or request_state == "cancelled"
    ):
        _require_escalated(request, action="extend")
    if request.get("extended") is True:
        raise TaskError(
            language.failure(
                f"مهلت درخواست همتا `{request_id}` یک بار تمدید شده است",
                "برای تمدید دوباره با مدیر هماهنگ کنید",
            ),
            code="REQUEST_ALREADY_EXTENDED",
            details={"request_id": request_id, "state": request.get("state")},
        )
    _require_escalated(request, action="extend")
    target = rbac.normalize(request.get("target"))
    target_metadata = _load_target_metadata(vault, context, target)
    deadline = peer.extend_deadline(
        request,
        now,
        workdays=context["workdays"],
        holidays=context["holidays"],
        full_offs=peer.declarations_off(target_metadata),
    )
    at = model.now_iso()
    warnings = list(state.warnings)
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: مهلت {request_id} تا {peer._iso(deadline)} تمدید می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "extend_request",
                        "path": str(creator_path),
                        "request_id": request_id,
                        "deadline_at": peer._iso(deadline),
                        "reminder_due_at": peer._iso(
                            deadline.replace(hour=9, minute=0, second=0, microsecond=0)
                        ),
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data={"request_id": request_id, "deadline_at": peer._iso(deadline)},
            warnings=warnings,
        )
    with locking.lock_for(creator_path):
        metadata, _body = draft_commands.load_draft(creator_path)
        capture.check_base_revision(metadata, creator_path, base_revision)
        stored = peer.find_request(metadata, request_id)
        if stored is None:
            raise TaskError(
                language.failure(
                f"درخواست همتا `{request_id}` در پیش‌نویس سازنده نیست",
                "شناسه را با `request status` بررسی کنید",
            ),
                code="REQUEST_NOT_FOUND",
                details={"request_id": request_id},
            )
        current = str(stored.get("state") or "")
        if current == "target_declined" or (
            current == "escalated" and stored.get("escalation_source") == "declined"
        ):
            raise TaskError(
                language.failure(
                    "درخواستی که رد شده تمدید نمی‌شود",
                    "اگر کار را واقعاً تغییر داده‌اید درخواست تازه‌ای بسازید",
                ),
                code="REQUEST_NOT_EXTENDABLE_AFTER_DECLINE",
                details={"request_id": request_id, "state": current},
            )
        if current in peer.ACCEPTED_STATES or current == "cancelled":
            _require_escalated(stored, action="extend")
        if stored.get("extended") is True:
            raise TaskError(
                language.failure(
                f"مهلت درخواست همتا `{request_id}` یک بار تمدید شده است",
                "برای تمدید دوباره با مدیر هماهنگ کنید",
            ),
                code="REQUEST_ALREADY_EXTENDED",
                details={"request_id": request_id, "state": stored.get("state")},
            )
        _require_escalated(stored, action="extend")
        peer.mark_extended(stored, deadline=deadline, at=at)
        capture.audit(
            metadata,
            actor=admin_name,
            role="manager",
            action="request.extended",
            task_id=request_id,
            detail=f"deadline moved to {peer._iso(deadline)}",
        )
        if conflict_roles:
            peer.mark_self_decided(stored, roles=conflict_roles, at=at)
            capture.audit(
                metadata,
                actor=admin_name,
                role="manager",
                action="request.self_decided",
                task_id=request_id,
                detail=f"extend {request_id} role={','.join(conflict_roles)}",
            )
        capture.finish(metadata, actor=admin_name, material_change=False)
        capture.validate_and_save(creator_path, metadata)
    reminder_due = deadline.replace(hour=9, minute=0, second=0, microsecond=0)
    return envelope.ok(
        f"{admin_name} مهلت {request_id} را تا {peer._iso(deadline)} تمدید کرد؛ "
        f"در {peer._iso(reminder_due)} به هدف یادآوری می‌شود",
        data={
            "path": str(creator_path),
            "sprint": context["name"],
            "revision": metadata.get("revision"),
            "request": peer.request_summary(stored),
            "deadline_at": peer._iso(deadline),
            "reminder_due_at": peer._iso(reminder_due),
            "self_decided": bool(conflict_roles),
            "conflict_roles": list(conflict_roles),
        },
        warnings=warnings,
    )


def cancel(
    vault: Path,
    *,
    sprint: str,
    admin: str | None = None,
    request_id: str,
    reason: str | None = None,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """A manager closes an escalated request with a reason."""
    text = str(reason or "").strip()
    if not text:
        raise UsageError("--reason is required to cancel a peer request")
    admin_name = rbac.require_admin(admin, env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    _require_scrum(context)
    now = _now(context, now_value)
    creator, creator_path, metadata, request = _load_request(
        vault, context["name"], request_id
    )
    admin_name, conflict_roles = _decision_admin(request, admin=admin_name, env=env)
    _require_escalated(request, action="cancel")
    if request.get("escalation_source") == "declined":
        raise TaskError(
            language.failure(
                "این درخواست به‌خاطر رد مسئول باز شده و لغو نمی‌شود",
                "با `request uphold` رد را نهایی کنید یا با `request override` کار را واگذار کنید",
            ),
            code="ALREADY_DECIDED",
            details={
                "request_id": request_id,
                "state": request.get("state"),
                "winner": "target_declined",
            },
        )
    at = model.now_iso()
    warnings = list(state.warnings)
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: {request_id} لغو می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "cancel_request",
                        "path": str(creator_path),
                        "request_id": request_id,
                        "cancellation_reason": "manager_cancelled",
                        "reason": text,
                        "next_revision": metadata.get("revision"),
                    }
                ]
            },
            data={"request_id": request_id},
            warnings=warnings,
        )
    with locking.lock_for(creator_path):
        metadata, _body = draft_commands.load_draft(creator_path)
        capture.check_base_revision(metadata, creator_path, base_revision)
        stored = peer.find_request(metadata, request_id)
        if stored is None:
            raise TaskError(
                language.failure(
                f"درخواست همتا `{request_id}` در پیش‌نویس سازنده نیست",
                "شناسه را با `request status` بررسی کنید",
            ),
                code="REQUEST_NOT_FOUND",
                details={"request_id": request_id},
            )
        _require_escalated(stored, action="cancel")
        peer.mark_manager_cancelled(stored, reason=text, at=at)
        capture.audit(
            metadata,
            actor=admin_name,
            role="manager",
            action="request.cancelled",
            task_id=request_id,
            detail=f"manager cancelled: {text}",
        )
        if conflict_roles:
            peer.mark_self_decided(stored, roles=conflict_roles, at=at)
            capture.audit(
                metadata,
                actor=admin_name,
                role="manager",
                action="request.self_decided",
                task_id=request_id,
                detail=f"cancel {request_id} role={','.join(conflict_roles)}",
            )
        capture.finish(metadata, actor=admin_name, material_change=False)
        capture.validate_and_save(creator_path, metadata)
    return envelope.ok(
        f"{admin_name} {request_id} را لغو کرد: {text}",
        data={
            "path": str(creator_path),
            "sprint": context["name"],
            "revision": metadata.get("revision"),
            "request": peer.request_summary(stored),
            "self_decided": bool(conflict_roles),
            "conflict_roles": list(conflict_roles),
        },
        warnings=warnings,
    )


def question(
    vault: Path,
    *,
    sprint: str,
    request_id: str,
    text: str | None,
    actor: str | None = None,
    now_value: str | None = None,
    config_path: str | None = None,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    """A target's question-only reply: relayed to the creator, no deadline move."""
    body = str(text or "").strip()
    if not body:
        raise UsageError("--question is required")
    actor_name = rbac.normalize(actor)
    identity = draft_commands.resolve_identity(vault, actor_name, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    context = sprint_context(vault, sprint, config_path=config_path)
    _require_scrum(context)
    now = _now(context, now_value)
    creator, creator_path, _metadata, request = _load_request(
        vault, context["name"], request_id
    )
    target = rbac.normalize(request.get("target"))
    _actor_is(
        identity.actor.username,
        target,
        "REQUEST_NOT_TARGET",
        language.failure(
            "فقط مسئول درخواست همتا می‌تواند روی آن پرسش بفرستد",
            "پرسش را به مسئول بگویید",
        ),
        reason="not_the_target",
    )
    if request.get("state") not in ("pending_target", "target_countered"):
        raise _not_open(request_id, request.get("state"), "پرسش")
    at = model.now_iso()
    warnings = list(state.warnings)
    if effective_dry_run:
        return envelope.ok(
            f"اجرای آزمایشی: پرسشی روی {request_id} بازگو می‌شد",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "relay_question",
                        "path": str(creator_path),
                        "request_id": request_id,
                        "recipient": creator,
                        "deadline_at": request.get("deadline_at"),
                        "next_revision": _metadata.get("revision"),
                    }
                ]
            },
            data={"request_id": request_id},
            warnings=warnings,
        )
    with locking.lock_for(creator_path):
        metadata, _body = draft_commands.load_draft(creator_path)
        capture.check_base_revision(metadata, creator_path, base_revision)
        stored = peer.find_request(metadata, request_id)
        if stored is None:
            raise TaskError(
                language.failure(
                f"درخواست همتا `{request_id}` در پیش‌نویس سازنده نیست",
                "شناسه را با `request status` بررسی کنید",
            ),
                code="REQUEST_NOT_FOUND",
                details={"request_id": request_id},
            )
        peer.mark_question(stored, target=target, question=body, at=at)
        capture.audit(
            metadata,
            actor=identity.actor.username,
            role="developer",
            action="request.question",
            task_id=request_id,
            detail="question relayed to the creator; the deadline is unchanged",
        )
        capture.finish(metadata, actor=identity.actor.username, material_change=False)
        capture.validate_and_save(creator_path, metadata)
    delivered = True
    try:
        _deliver(
            vault,
            str(context["name"]),
            text=peer.render_question_dm(stored, target=target, question=body),
            recipient=creator,
            sequence=f"question:{request_id}",
        )
    except mattermost.MattermostUnavailable as exc:
        delivered = False
        warnings.append(
            language.failure(
                f"the question was recorded but the DM to {creator} failed ({exc})",
                "پویش بعدی دوباره تلاش می‌کند؛ این خطا را به مدیر سیستم بگویید",
                reader="operator",
            )
        )
    return envelope.ok(
        f"پرسش روی {request_id} برای {creator} بازگو شد؛ مهلت تغییری نکرده است",
        data={
            "path": str(creator_path),
            "revision": metadata.get("revision"),
            "request": peer.request_summary(stored),
            "deadline_at": stored.get("deadline_at"),
            "delivery": {"sent": delivered, "recipient": creator},
        },
        warnings=warnings,
    )
