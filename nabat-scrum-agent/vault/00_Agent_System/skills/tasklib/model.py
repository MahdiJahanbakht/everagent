"""Pure model for the Draft artifact.

A Draft is one developer's plan for one sprint. Its YAML frontmatter is the
canonical data; its Markdown body is generated from that data. This module owns
the schema version, the canonical shapes, id allocation, the derived-state
table, task transitions, validation, the freeze/deferred decision, and the body
renderer. It performs no I/O, so every rule here is testable in isolation.

The artifact contract is ``99_Templates/task-draft-template.md``; this module is
its executable form. Change both together and bump ``TEMPLATE_VERSION``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable, Mapping, Sequence

from . import dedup as dedup_engine
from . import language

SCHEMA_VERSION = 1
TEMPLATE_VERSION = 1
TEMPLATE_RELATIVE = "99_Templates/task-draft-template.md"
MAX_NAME_LENGTH = 120
MAX_TITLE_LENGTH = 255

# ── Enumerations (the template is normative) ────────────────────────────────

ROLES = ("developer", "peer", "manager", "agent", "scheduler", "system")
DRAFT_STATES = (
    "drafting",
    "ready",
    "manager_review",
    "approved",
    "writing",
    "written",
    "needs_refinement",
    "cancelled",
)
TASK_STATES = DRAFT_STATES
ORIGINS = ("sprint-plan", "ad-hoc", "manager-assigned", "peer-assigned", "carried")
PHASES = ("sprint-start", "mid-sprint", "carryover")
DEDUP_STATUSES = ("clear", "needs_clarification", "escalated")
DEDUP_RESOLUTIONS = (None, "new", "update_existing", "cancel")
MANAGER_CONSENT_STATES = ("not_requested", "pending", "approved", "sent_back")
CONSENT_SOURCES = (
    "review",
    "peer_override",
    "peer_override_after_decline",
    "self_consent",
    "previous_sprint",
)
ASSIGNEE_CONFIRMATION_STATES = (
    "not_required",
    "pending",
    "confirmed",
    "change_requested",
    "declined",
)
JIRA_WRITE_STATUSES = (
    "pending",
    "writing",
    "written",
    "failed",
    "partial",
    "gated",
    "blocked",
    "cancelled",
    "verification_pending",
)
JIRA_PENDING_ACTIONS = (None, "create", "update", "cancel", "attach", "verify")
CARRY_KINDS = (None, "valid", "reduced", "extend", "blocked", "scope_changed")
CARRY_STATUSES = (
    None,
    "pending_clarification",
    "proposed",
    "approved",
    "rejected",
    "applied",
    "unclarified",
    "not_approved",
    "skipped",
)
CARRY_APPLY_STATUSES = ("none", "pending", "applied", "failed", "skipped")
REQUEST_STATES = (
    "pending_target",
    "target_accepted",
    "target_countered",
    "target_declined",
    "manager_pending",
    "approved",
    "written",
    "cancelled",
    "escalated",
    "overridden",
)
PENDING_ACTIONS = (None, "intake_question", "capacity_consent", "confirm_submit")
CAPACITY_STATUSES = ("pending", "computed", "stale")
REVIEW_DECISIONS = (
    None,
    "accepted",
    "edited",
    "sent_back",
    "escalated",
    "cancelled",
    "expired",
    "self_consented",
)

# Canonical top-level key order. Anything else is a hand edit.
FRONTMATTER_KEYS = (
    "schema_version",
    "template_version",
    "sprint",
    "sprint_number",
    "sprint_registered",
    "developer",
    "display_name",
    "state",
    "state_reason",
    "capacity_hours",
    "capacity_status",
    "capacity_basis",
    "planned_hours",
    "utilization_pct",
    "declared_days_off",
    "overload_consent",
    "review",
    "pending",
    "deferred",
    "requests",
    "peer_declines",
    "tasks",
    "audit",
    "created_at",
    "updated_at",
    "updated_by",
    "revision",
)

# Keys a later slice added. A Draft written before the deploy lacks them and
# must keep validating; nothing is backfilled.
FRONTMATTER_OPTIONAL_KEYS = ("peer_declines",)

REVIEW_KEYS = (
    "round",
    "refinement_rounds",
    "plan_version",
    "open_batch",
    "last_decision",
    "last_reviewed_by",
    "last_reviewed_at",
    "escalated",
    "escalation_reason",
    "late_consent",
    "consent_at",
    "sprint_started_at",
    "report_sent_at",
)

PENDING_KEYS = (
    "action",
    "task_id",
    "field",
    "question",
    "proposal",
    "attempts",
    "asked_at",
    "expires_at",
)

PROPOSAL_KEYS = (
    "title",
    "cause",
    "proposed_solution",
    "acceptance_criteria",
    "hours_needed",
)

CAPACITY_BASIS_KEYS = (
    "workdays",
    "ceremony_days",
    "hours_per_day",
    "estimate_hours_per_day",
    "declared_off_hours",
    "holiday_hours",
    "formula",
    "snapshot",
)

OVERLOAD_CONSENT_KEYS = (
    "consented",
    "consented_by",
    "consented_at",
    "gap_hours",
    "plan_version",
    "note",
)

TASK_KEYS = (
    "id",
    "title",
    "creator",
    "assignee",
    "cause",
    "proposed_solution",
    "acceptance_criteria",
    "hours_needed",
    "origin",
    "phase",
    "state",
    "dedup_status",
    "dedup_reason",
    "dedup_candidates",
    "dedup_resolution",
    "dedup_resolution_key",
    "dedup_override",
    "dedup_resolved_by",
    "dedup_resolved_at",
    "dedup_log_ref",
    "manager_consent",
    "manager_consent_by",
    "manager_consent_at",
    "manager_consent_round",
    "consent_source",
    "consent_hash",
    "self_consented",
    "self_decided",
    "conflict_roles",
    "assignee_confirmation",
    "peer_request_id",
    "peer_accepted_by",
    "peer_accepted_at",
    "peer_override",
    "override_by",
    "override_at",
    "override_reason",
    "override_after_decline",
    "jira",
    "carry",
    "created_at",
    "updated_at",
    "updated_by",
)

JIRA_KEYS = (
    "key",
    "sprint_id",
    "issue_type",
    "reporter",
    "reporter_source",
    "write_status",
    "pending_action",
    "gate_reason",
    "cancel_mode",
    "cancel_reason",
    "written_at",
    "last_error",
    "error_class",
    "attempts",
    "consecutive_failures",
    "write_stuck",
    "last_attempt_at",
    "permission_reported_at",
    "notified",
    "overview_sync",
    "vault_sync",
    "draft_sync",
)

JIRA_OPTIONAL_KEYS = (
    "overview_sync",
    "vault_sync",
    "draft_sync",
    "error_class",
    "consecutive_failures",
    "write_stuck",
    "last_attempt_at",
    "permission_reported_at",
    "notified",
    "cancel_reason",
)

CARRY_KEYS = (
    "from_sprint",
    "original_hours",
    "last_known_remaining",
    "proposed_remaining",
    "kind",
    "progress_note",
    "blocked_reason",
    "scope_note",
    "source",
    "supplied_by",
    "proposal_id",
    "proposal_version",
    "replied_at",
    "status",
    "reviewed_by",
    "reviewed_at",
    "apply_status",
    "applied_at",
    "attempts",
    "last_error",
)

ASSIGNEE_CONFIRMATION_KEYS = ("state", "at", "note")

REQUEST_KEYS = (
    "id",
    "target",
    "state",
    "task_id",
    "title",
    "hours_needed",
    "cause",
    "proposed_solution",
    "acceptance_criteria",
    "phase_at_acceptance",
    "sprint",
    "sprint_number",
    "sent_at",
    "deadline_at",
    "reminder_sent_at",
    "escalated_at",
    "extended",
    "target_responded_at",
    "counter",
    "override",
    "question",
    "decline",
    "manager_consent",
    "manager_consent_by",
    "manager_consent_at",
    "self_decided",
    "conflict_roles",
    "self_decided_at",
    "contest",
    "escalation_source",
    "cancellation_reason",
    "note",
    "dedup_status",
    "dedup_reason",
    "dedup_candidates",
    "dedup_resolution",
    "dedup_resolution_key",
    "dedup_log_ref",
    "created_at",
    "updated_at",
)

REQUEST_COUNTER_KEYS = ("at", "hours_needed", "scope_note", "accepted_at", "deadline_at")
REQUEST_OVERRIDE_KEYS = ("by", "at", "reason")
REQUEST_QUESTION_KEYS = ("at", "by", "text")
# D4: the creator-side decline block carries the band and the deadline, never
# the exact code or the note. The three reason keys stay optional so a decline
# written before the deploy still validates.
REQUEST_DECLINE_KEYS = (
    "at",
    "reason_code",
    "note",
    "reason_band",
    "contest_deadline",
    "appealable",
)
REQUEST_DECLINE_OPTIONAL_KEYS = (
    "reason_code",
    "note",
    "reason_band",
    "contest_deadline",
    "appealable",
)
REQUEST_CONTEST_KEYS = ("by", "at", "reason", "outcome", "decided_by", "decided_at", "note")
CONTEST_OUTCOMES = ("pending", "upheld", "overridden", "withdrawn", "expired")

# The closed reason catalogue and the coarse band each code projects.
DECLINE_REASONS = {
    "capacity": "not_now",
    "conflict": "not_now",
    "skills": "wrong_ask",
    "scope_unclear": "wrong_ask",
    "other": "wrong_ask",
}
DECLINE_BANDS = ("not_now", "wrong_ask", "unspecified")

# The target's own record of a decline; the exact code and note live only here.
PEER_DECLINE_KEYS = (
    "request_id",
    "sprint",
    "creator",
    "title",
    "at",
    "reason_code",
    "note",
)

AUDIT_KEYS = ("seq", "at", "by", "role", "action", "task_id", "detail")

DEFERRED_KEYS = ("at", "by", "task_id", "field", "value", "reason")

_CONTENT_REQUIRED_STATES = ("ready", "manager_review", "approved", "writing", "written")

# ── Task transitions (D3) ───────────────────────────────────────────────────

TASK_TRANSITIONS: dict[str, frozenset[str]] = {
    "drafting": frozenset({"ready", "cancelled"}),
    "ready": frozenset({"drafting", "manager_review", "cancelled"}),
    "manager_review": frozenset({"approved", "needs_refinement", "cancelled"}),
    "needs_refinement": frozenset({"drafting", "cancelled"}),
    "approved": frozenset({"writing", "cancelled"}),
    "writing": frozenset({"written", "approved"}),
    "written": frozenset({"approved"}),
    "cancelled": frozenset(),
}

TRANSITION_ROLES: dict[tuple[str, str], frozenset[str]] = {
    ("drafting", "ready"): frozenset({"developer", "agent", "manager"}),
    ("ready", "drafting"): frozenset({"developer", "agent", "manager"}),
    ("ready", "manager_review"): frozenset({"agent", "scheduler"}),
    ("manager_review", "approved"): frozenset({"manager"}),
    ("manager_review", "needs_refinement"): frozenset({"manager"}),
    ("needs_refinement", "drafting"): frozenset({"developer", "agent"}),
    ("approved", "writing"): frozenset({"agent", "scheduler"}),
    ("writing", "written"): frozenset({"agent", "scheduler"}),
    ("writing", "approved"): frozenset({"agent", "scheduler"}),
    ("written", "approved"): frozenset({"manager"}),
}

_CANCELLABLE_STATES = ("drafting", "ready", "manager_review", "needs_refinement", "approved")


class DraftModelError(Exception):
    """A pure-model rule violation carrying a manifest-shaped code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        field_name: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field_name
        self.details = dict(details or {})


# ── Timestamps and serialisation ────────────────────────────────────────────


def iso_moment(value: datetime) -> str:
    """One timestamp shape for every record: ISO 8601, microseconds dropped."""
    return value.replace(microsecond=0).isoformat()


def isoformat(value: Any) -> Any:
    """Render a date or datetime as an ISO string; leave other values alone."""
    if isinstance(value, datetime):
        return iso_moment(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


def jsonable(value: Any) -> Any:
    """Recursively make a parsed YAML tree safe for JSON and stable compares."""
    if isinstance(value, Mapping):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return isoformat(value)


def now_iso() -> str:
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def digest_text(text: str) -> str:
    """The one text digest: ``sha256:<hex>`` over the UTF-8 bytes."""
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


# ── id allocation ───────────────────────────────────────────────────────────


def _next_id(owner: str, items: Iterable[Any], marker: str) -> str:
    pattern = re.compile(rf"^{re.escape(str(owner))}{marker}(\d+)$", re.IGNORECASE)
    highest = 0
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        match = pattern.match(str(item.get("id") or ""))
        if match:
            highest = max(highest, int(match.group(1)))
    return f"{owner}{marker}{highest + 1}"


def next_task_id(assignee: str, tasks: Iterable[Any]) -> str:
    """``<assignee>-T<n>`` with ``max + 1``: a cancelled id is never reused."""
    return _next_id(assignee, tasks, "-T")


def next_request_id(creator: str, requests: Iterable[Any]) -> str:
    """``<creator>-R<n>`` with ``max + 1``: a cancelled id is never reused."""
    return _next_id(creator, requests, "-R")


def id_suffix_pattern(owner: str, marker: str) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(str(owner))}{marker}([1-9]\d*)$")


# ── Derived draft state ─────────────────────────────────────────────────────


def _task_states(tasks: Iterable[Any]) -> list[str]:
    return [
        str(task.get("state") or "") for task in tasks or [] if isinstance(task, Mapping)
    ]


def derive_state(tasks: Iterable[Any]) -> tuple[str, str]:
    """The first matching row of the derived-state table, plus a human reason."""
    tasks = [task for task in tasks or [] if isinstance(task, Mapping)]
    if not tasks:
        return "drafting", "هنوز تسکی نیست"

    states = _task_states(tasks)
    if all(state == "cancelled" for state in states):
        return "cancelled", f"همه {len(tasks)} تسک لغو شده است"
    if any(state == "needs_refinement" for state in states):
        count = states.count("needs_refinement")
        return "needs_refinement", f"{count} تسک به اصلاح نیاز دارد"
    if any(state == "manager_review" for state in states):
        count = states.count("manager_review")
        return "manager_review", f"{count} تسک منتظر تأیید مدیر است"
    if any(state == "writing" for state in states):
        count = states.count("writing")
        return "writing", f"{count} تسک در حال نوشتن در Jira است"
    if any(state == "drafting" for state in states):
        count = states.count("drafting")
        return "drafting", f"{count} تسک هنوز در حال پیش‌نویس‌نویسی است"
    if any(state == "ready" for state in states):
        count = states.count("ready")
        return "ready", f"{count} تسک آماده بازبینی است"
    if any(state == "approved" for state in states):
        count = states.count("approved")
        return "approved", f"{count} تسک تأیید شده است؛ منتظر نویسنده شروع اسپرینت است"
    if all(state == "written" for state in states if state != "cancelled"):
        return "written", "همه تسک‌ها نوشته شده‌اند"
    return "drafting", "هیچ وضعیتی با وضعیت تسک‌ها هم‌خوان نبود؛ وضعیت تسک‌ها را بررسی کنید"


def derive_state_only(tasks: Iterable[Any]) -> str:
    return derive_state(tasks)[0]


# ── Task transitions ────────────────────────────────────────────────────────


def transition_allowed(current: str, new: str, role: str) -> tuple[bool, str | None]:
    """Check one transition against the state table and its allowed actors."""
    if current not in TASK_STATES:
        return False, f"وضعیت فعلی تسک `{current}` شناخته‌شده نیست"
    if new not in TASK_STATES:
        return False, f"وضعیت جدید تسک `{new}` شناخته‌شده نیست"
    if current == new:
        return True, None
    if new == "cancelled":
        if current not in _CANCELLABLE_STATES:
            return False, f"تسک در وضعیت `{current}` را نمی‌توان لغو کرد"
        if role not in ("developer", "manager", "agent"):
            return False, f"نقش `{role}` نمی‌تواند تسکی را لغو کند"
        return True, None
    if new not in TASK_TRANSITIONS.get(current, frozenset()):
        return False, f"تسک را نمی‌توان از وضعیت `{current}` به `{new}` برد"
    allowed = TRANSITION_ROLES.get((current, new))
    if allowed is not None and role not in allowed:
        return False, f"نقش `{role}` نمی‌تواند تسک را از وضعیت `{current}` به `{new}` ببرد"
    return True, None


# ── Freeze and deferred changes ─────────────────────────────────────────────


@dataclass(frozen=True)
class EditDecision:
    allowed: bool
    frozen: bool = False
    code: str | None = None
    message: str | None = None
    deferred: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "frozen": self.frozen,
            "code": self.code,
            "message": self.message,
            "deferred": self.deferred,
        }


def make_deferred_entry(
    *, at: str, by: str, task_id: str, field_name: str, value: Any, reason: str
) -> dict[str, Any]:
    return {
        "at": isoformat(at),
        "by": by,
        "task_id": task_id,
        "field": field_name,
        "value": jsonable(value),
        "reason": reason,
    }


def check_task_editable(
    draft: Mapping[str, Any],
    task_id: str,
    *,
    role: str,
    field_name: str,
    value: Any,
    at: str,
    by: str,
) -> EditDecision:
    """The freeze hook every later mutation command calls before a write.

    While a task sits in ``review.open_batch``, developer-originated edits are
    rejected and recorded in ``deferred`` instead. Admin edits stay allowed and
    are re-hashed by the review flow.
    """
    review = draft.get("review") if isinstance(draft, Mapping) else None
    open_batch = review.get("open_batch") if isinstance(review, Mapping) else None
    ids = [str(item) for item in open_batch or []]
    if role == "manager" or task_id not in ids:
        return EditDecision(allowed=True)
    entry = make_deferred_entry(
        at=at,
        by=by,
        task_id=task_id,
        field_name=field_name,
        value=value,
        reason="draft_frozen",
    )
    return EditDecision(
        allowed=False,
        frozen=True,
        code="DRAFT_FROZEN",
        message=(
            f"تسک `{task_id}` در دسته بازبینی باز است؛ تغییر به تعویق افتاد و اعمال نشد"
        ),
        deferred=entry,
    )


# ── Validation ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    field: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "field": self.field, "message": self.message}


@dataclass
class ValidationReport:
    errors: list[ValidationIssue] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.errors

    def error(self, code: str, field_name: str, message: str) -> None:
        self.errors.append(ValidationIssue(code, field_name, message))

    def warn(self, code: str, field_name: str, message: str) -> None:
        self.warnings.append(ValidationIssue(code, field_name, message))

    def to_data(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "errors": [issue.to_dict() for issue in self.errors],
            "warnings": [issue.to_dict() for issue in self.warnings],
        }


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _check_hours(
    report: ValidationReport, field_name: str, value: Any, *, required: bool
) -> None:
    if value is None:
        if required:
            report.error("MISSING_VALUE", field_name, "`hours_needed` لازم است")
        return
    if not _is_number(value):
        report.error("INVALID_TYPE", field_name, "`hours_needed` باید عدد باشد")
        return
    if value <= 0:
        report.error("INVALID_HOURS", field_name, "`hours_needed` باید بزرگ‌تر از صفر باشد")
        return
    if abs(round(float(value) * 2) - float(value) * 2) > 1e-9:
        report.error("INVALID_HOURS", field_name, "`hours_needed` باید مضربی از 0.5 باشد")


def _check_keys(
    report: ValidationReport,
    value: Mapping[str, Any],
    keys: Sequence[str],
    prefix: str,
    *,
    unknown_is_error: bool = False,
    optional: Sequence[str] = (),
) -> None:
    for key in keys:
        if key not in value and key not in optional:
            report.error("MISSING_FIELD", f"{prefix}.{key}", f"فیلد `{prefix}.{key}` لازم است")
    for key in value:
        if key not in keys:
            if unknown_is_error:
                report.error(
                    "UNKNOWN_FIELD",
                    f"{prefix}.{key}",
                    f"فیلد `{prefix}.{key}` در قالب پیش‌نویس نیست",
                )
            else:
                report.warn(
                    "UNKNOWN_FIELD",
                    f"{prefix}.{key}",
                    f"فیلد `{prefix}.{key}` در قالب پیش‌نویس نیست",
                )


def _check_enum(
    report: ValidationReport, field_name: str, value: Any, allowed: Sequence[Any]
) -> None:
    if value not in allowed:
        shown = "null" if value is None else repr(value)
        report.error(
            "INVALID_ENUM",
            field_name,
            f"مقدار `{field_name}` باید یکی از "
            f"`{', '.join(str(item) for item in allowed)}` باشد، نه `{shown}`",
        )


def _check_audit(report: ValidationReport, audit: Any) -> None:
    if not isinstance(audit, list):
        report.error("INVALID_TYPE", "audit", "`audit` باید لیست باشد")
        return
    for index, entry in enumerate(audit):
        prefix = f"audit[{index}]"
        if not isinstance(entry, Mapping):
            report.error("INVALID_TYPE", prefix, "هر ردیف `audit` باید `mapping` باشد")
            continue
        _check_keys(report, entry, AUDIT_KEYS, prefix)
        expected = index + 1
        if entry.get("seq") != expected:
            report.error(
                "AUDIT_SEQ_GAP",
                f"{prefix}.seq",
                f"شماره ردیف `audit.seq` باید {expected} باشد، نه `{entry.get('seq')}`",
            )
        if not _is_text(entry.get("by")):
            report.error("MISSING_VALUE", f"{prefix}.by", "ردیف `audit` به `by` نیاز دارد")
        _check_enum(report, f"{prefix}.role", entry.get("role"), ROLES)
        if not _is_text(entry.get("action")):
            report.error("MISSING_VALUE", f"{prefix}.action", "ردیف `audit` به `action` نیاز دارد")


def _check_task(
    report: ValidationReport,
    task: Mapping[str, Any],
    index: int,
    developer: str,
    open_batch: Sequence[str],
) -> None:
    prefix = f"tasks[{index}]"
    if not isinstance(task, Mapping):
        report.error("INVALID_TYPE", prefix, "هر تسک باید `mapping` باشد")
        return
    _check_keys(
        report,
        task,
        TASK_KEYS,
        prefix,
        optional=("consent_hash", "self_decided", "conflict_roles", "override_after_decline"),
    )

    state = task.get("state")
    requires_content = state in _CONTENT_REQUIRED_STATES
    _check_enum(report, f"{prefix}.state", state, TASK_STATES)
    _check_enum(report, f"{prefix}.origin", task.get("origin"), ORIGINS)
    _check_enum(report, f"{prefix}.phase", task.get("phase"), PHASES)
    _check_enum(report, f"{prefix}.dedup_status", task.get("dedup_status"), DEDUP_STATUSES)
    _check_enum(report, f"{prefix}.dedup_resolution", task.get("dedup_resolution"), DEDUP_RESOLUTIONS)
    candidates = task.get("dedup_candidates")
    if not isinstance(candidates, list):
        report.error("INVALID_TYPE", f"{prefix}.dedup_candidates", "`dedup_candidates` باید لیست باشد")
    else:
        for candidate_index, candidate in enumerate(candidates):
            candidate_prefix = f"{prefix}.dedup_candidates[{candidate_index}]"
            if not isinstance(candidate, Mapping):
                report.error("INVALID_TYPE", candidate_prefix, "هر کاندید تکراری باید `mapping` باشد")
                continue
            for key in ("key", "summary", "source", "score", "why", "label"):
                if key not in candidate:
                    report.error(
                        "MISSING_FIELD", f"{candidate_prefix}.{key}", f"فیلد `{key}` در کاندید تکراری نیست"
                    )
    if task.get("dedup_resolution") == "update_existing" and not _is_text(
        task.get("dedup_resolution_key")
    ):
        report.error(
            "MISSING_VALUE",
            f"{prefix}.dedup_resolution_key",
            "تصمیم `update_existing` به `dedup_resolution_key` نیاز دارد",
        )
    if not isinstance(task.get("dedup_override"), bool):
        report.error("INVALID_TYPE", f"{prefix}.dedup_override", "`dedup_override` باید `true` یا `false` باشد")
    if requires_content:
        blocking = dedup_engine.blocking_reasons(task)
        if blocking:
            report.error(
                "DEDUP_UNRESOLVED",
                f"{prefix}.dedup_status",
                "تکراری‌زدایی هنوز قطعی نیست (`" + "`, `".join(blocking) + "`) و تسک نمی‌تواند در وضعیت `" + str(state) + "` باشد",
            )
    _check_enum(report, f"{prefix}.manager_consent", task.get("manager_consent"), MANAGER_CONSENT_STATES)
    _check_enum(report, f"{prefix}.consent_source", task.get("consent_source"), CONSENT_SOURCES)

    task_id = task.get("id")
    if not isinstance(task_id, str):
        report.error("MISSING_VALUE", f"{prefix}.id", "شناسه تسک لازم است")
    else:
        if not id_suffix_pattern(str(task.get("assignee") or developer), "-T").match(task_id):
            report.error(
                "INVALID_ID",
                f"{prefix}.id",
                f"شناسه تسک `{task_id}` باید به شکل `<assignee>-T<n>` باشد",
            )
    if task.get("assignee") != developer:
        report.error(
            "INVALID_ASSIGNEE",
            f"{prefix}.assignee",
            f"پیش‌نویس `{developer}` نمی‌تواند تسکی با مسئول `{task.get('assignee')}` داشته باشد",
        )

    title = task.get("title")
    if title is not None and not isinstance(title, str):
        report.error("INVALID_TYPE", f"{prefix}.title", "عنوان تسک باید متن باشد")
    elif _is_text(title):
        if len(str(title).strip()) > MAX_TITLE_LENGTH:
            report.error(
                "INVALID_TITLE",
                f"{prefix}.title",
                f"عنوان تسک حداکثر {MAX_TITLE_LENGTH} نویسه است",
            )
    elif requires_content:
        report.error("MISSING_VALUE", f"{prefix}.title", f"وقتی وضعیت تسک `{state}` است، عنوان لازم است")

    if requires_content:
        for key in ("cause", "proposed_solution"):
            if not _is_text(task.get(key)):
                report.error("MISSING_VALUE", f"{prefix}.{key}", f"وقتی وضعیت تسک `{state}` است، `{key}` لازم است")
        criteria = task.get("acceptance_criteria")
        if not isinstance(criteria, list) or not any(_is_text(item) for item in criteria):
            report.error(
                "MISSING_CRITERIA",
                f"{prefix}.acceptance_criteria",
                "وقتی وضعیت تسک `" + str(state) + "` است، دست‌کم یک معیار پذیرش غیرخالی لازم است",
            )
    _check_hours(
        report,
        f"{prefix}.hours_needed",
        task.get("hours_needed"),
        required=requires_content,
    )

    criteria = task.get("acceptance_criteria")
    if criteria is not None and not isinstance(criteria, list):
        report.error("INVALID_TYPE", f"{prefix}.acceptance_criteria", "`acceptance_criteria` باید لیست باشد")

    jira = task.get("jira")
    if isinstance(jira, Mapping):
        _check_keys(
            report,
            jira,
            JIRA_KEYS,
            f"{prefix}.jira",
            optional=JIRA_OPTIONAL_KEYS,
        )
        _check_enum(report, f"{prefix}.jira.write_status", jira.get("write_status"), JIRA_WRITE_STATUSES)
        _check_enum(report, f"{prefix}.jira.pending_action", jira.get("pending_action"), JIRA_PENDING_ACTIONS)
    else:
        report.error("INVALID_TYPE", f"{prefix}.jira", "`jira` باید `mapping` باشد")

    carry = task.get("carry")
    if isinstance(carry, Mapping):
        _check_keys(
            report,
            carry,
            CARRY_KEYS,
            f"{prefix}.carry",
            optional=("attempts",),
        )
        _check_enum(report, f"{prefix}.carry.kind", carry.get("kind"), CARRY_KINDS)
        _check_enum(report, f"{prefix}.carry.status", carry.get("status"), CARRY_STATUSES)
        _check_enum(report, f"{prefix}.carry.apply_status", carry.get("apply_status"), CARRY_APPLY_STATUSES)
    else:
        report.error("INVALID_TYPE", f"{prefix}.carry", "`carry` باید `mapping` باشد")

    confirmation = task.get("assignee_confirmation")
    if isinstance(confirmation, Mapping):
        _check_keys(
            report, confirmation, ASSIGNEE_CONFIRMATION_KEYS, f"{prefix}.assignee_confirmation"
        )
        _check_enum(
            report,
            f"{prefix}.assignee_confirmation.state",
            confirmation.get("state"),
            ASSIGNEE_CONFIRMATION_STATES,
        )
    else:
        report.error(
            "INVALID_TYPE",
            f"{prefix}.assignee_confirmation",
            "`assignee_confirmation` باید `mapping` باشد",
        )

    if task_id in open_batch and state != "manager_review":
        report.error(
            "OPEN_BATCH_STATE",
            f"{prefix}.state",
            f"تسک `{task_id}` در دسته بازبینی است و وضعیتش باید `manager_review` باشد، نه `{state}`",
        )


def _check_request(report: ValidationReport, request: Any, index: int, creator: str) -> None:
    prefix = f"requests[{index}]"
    if not isinstance(request, Mapping):
        report.error("INVALID_TYPE", prefix, "هر درخواست همتا باید `mapping` باشد")
        return
    _check_keys(
        report,
        request,
        REQUEST_KEYS,
        prefix,
        optional=(
            "self_decided",
            "conflict_roles",
            "self_decided_at",
            "contest",
            "escalation_source",
        ),
    )
    request_id = request.get("id")
    if not isinstance(request_id, str) or not id_suffix_pattern(creator, "-R").match(request_id):
        report.error(
            "INVALID_ID",
            f"{prefix}.id",
            f"شناسه درخواست `{request_id}` باید به شکل `<creator>-R<n>` باشد",
        )
    _check_enum(report, f"{prefix}.state", request.get("state"), REQUEST_STATES)
    if not _is_text(request.get("target")):
        report.error("MISSING_VALUE", f"{prefix}.target", "درخواست همتا به `target` نیاز دارد")
    _check_enum(report, f"{prefix}.dedup_status", request.get("dedup_status"), DEDUP_STATUSES)
    _check_enum(
        report, f"{prefix}.dedup_resolution", request.get("dedup_resolution"), DEDUP_RESOLUTIONS
    )
    candidates = request.get("dedup_candidates")
    if candidates is not None and not isinstance(candidates, list):
        report.error(
            "INVALID_TYPE", f"{prefix}.dedup_candidates", "`dedup_candidates` باید لیست باشد"
        )
    if not isinstance(request.get("extended"), bool):
        report.error("INVALID_TYPE", f"{prefix}.extended", "`extended` باید `true` یا `false` باشد")
    for name, keys in (
        ("counter", REQUEST_COUNTER_KEYS),
        ("override", REQUEST_OVERRIDE_KEYS),
        ("question", REQUEST_QUESTION_KEYS),
    ):
        nested = request.get(name)
        if isinstance(nested, Mapping):
            _check_keys(report, nested, keys, f"{prefix}.{name}")
    decline = request.get("decline")
    if isinstance(decline, Mapping):
        _check_keys(
            report,
            decline,
            REQUEST_DECLINE_KEYS,
            f"{prefix}.decline",
            optional=REQUEST_DECLINE_OPTIONAL_KEYS,
        )
        _check_enum(
            report,
            f"{prefix}.decline.reason_band",
            decline.get("reason_band"),
            (None,) + DECLINE_BANDS,
        )
    contest = request.get("contest")
    if isinstance(contest, Mapping):
        _check_keys(report, contest, REQUEST_CONTEST_KEYS, f"{prefix}.contest")
        _check_enum(
            report, f"{prefix}.contest.outcome", contest.get("outcome"), CONTEST_OUTCOMES
        )
    _check_enum(
        report,
        f"{prefix}.escalation_source",
        request.get("escalation_source"),
        (None, "declined"),
    )


def validate_draft(draft: Any) -> ValidationReport:
    """Validate schema, shape, and invariants. Pure: reads nothing, writes nothing."""
    report = ValidationReport()
    if not isinstance(draft, Mapping):
        report.error("INVALID_TYPE", "$", "frontmatter پیش‌نویس باید `mapping` باشد")
        return report

    schema = draft.get("schema_version")
    if schema != SCHEMA_VERSION:
        report.error(
            "SCHEMA_UNSUPPORTED",
            "schema_version",
            f"`schema_version` برابر `{schema}` پشتیبانی نمی‌شود؛ این نسخه `{SCHEMA_VERSION}` را نصب می‌کند",
        )
    template = draft.get("template_version")
    if template is not None and template != TEMPLATE_VERSION:
        if _is_number(template) and template < TEMPLATE_VERSION:
            report.error(
                "TEMPLATE_OUTDATED",
                "template_version",
                f"template_version {template!r} is older than the installed {TEMPLATE_VERSION}",
            )
        else:
            report.error(
                "TEMPLATE_TOO_NEW",
                "template_version",
                f"template_version {template!r} is newer than the installed {TEMPLATE_VERSION}",
            )

    for key in FRONTMATTER_KEYS:
        if key not in draft and key not in FRONTMATTER_OPTIONAL_KEYS:
            report.error("MISSING_FIELD", key, f"فیلد `{key}` لازم است")
    for key in draft:
        if key not in FRONTMATTER_KEYS:
            report.error("UNKNOWN_FIELD", str(key), f"فیلد `{key}` در قالب پیش‌نویس نیست")

    if not _is_text(draft.get("sprint")):
        report.error("MISSING_VALUE", "sprint", "`sprint` لازم است")
    if not _is_text(draft.get("developer")):
        report.error("MISSING_VALUE", "developer", "`developer` لازم است")
    number = draft.get("sprint_number")
    if number is not None and (not isinstance(number, int) or isinstance(number, bool) or number < 1):
        report.error("INVALID_TYPE", "sprint_number", "`sprint_number` باید عدد صحیح مثبت یا `null` باشد")
    if not isinstance(draft.get("sprint_registered"), bool):
        report.error("INVALID_TYPE", "sprint_registered", "`sprint_registered` باید `true` یا `false` باشد")
    _check_enum(report, "state", draft.get("state"), DRAFT_STATES)
    if not isinstance(draft.get("state_reason"), str):
        report.error("INVALID_TYPE", "state_reason", "`state_reason` باید متن باشد")
    _check_enum(report, "capacity_status", draft.get("capacity_status"), CAPACITY_STATUSES)
    if draft.get("capacity_hours") is not None and not _is_number(draft.get("capacity_hours")):
        report.error("INVALID_TYPE", "capacity_hours", "`capacity_hours` باید عدد یا `null` باشد")
    if not _is_number(draft.get("planned_hours")) or draft.get("planned_hours") < 0:
        report.error("INVALID_TYPE", "planned_hours", "`planned_hours` باید عدد نامنفی باشد")
    utilization = draft.get("utilization_pct")
    if utilization is not None and not _is_number(utilization):
        report.error("INVALID_TYPE", "utilization_pct", "`utilization_pct` باید عدد یا `null` باشد")
    revision = draft.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        report.error("INVALID_TYPE", "revision", "`revision` باید عدد صحیح مثبت باشد")
    for key in ("created_at", "updated_at", "updated_by"):
        if not _is_text(draft.get(key)):
            report.error("MISSING_VALUE", key, f"`{key}` لازم است")

    basis = draft.get("capacity_basis")
    if isinstance(basis, Mapping):
        _check_keys(
            report,
            basis,
            CAPACITY_BASIS_KEYS,
            "capacity_basis",
            optional=("snapshot", "estimate_hours_per_day"),
        )
    elif basis is not None:
        report.error("INVALID_TYPE", "capacity_basis", "`capacity_basis` باید `mapping` یا `null` باشد")

    consent = draft.get("overload_consent")
    if isinstance(consent, Mapping):
        _check_keys(report, consent, OVERLOAD_CONSENT_KEYS, "overload_consent")
    else:
        report.error("INVALID_TYPE", "overload_consent", "`overload_consent` باید `mapping` باشد")

    review = draft.get("review")
    open_batch: list[str] = []
    if isinstance(review, Mapping):
        _check_keys(
            report,
            review,
            REVIEW_KEYS,
            "review",
            optional=("consent_at", "sprint_started_at"),
        )
        _check_enum(report, "review.last_decision", review.get("last_decision"), REVIEW_DECISIONS)
        round_number = review.get("round")
        if not isinstance(round_number, int) or isinstance(round_number, bool) or round_number < 1:
            report.error("INVALID_TYPE", "review.round", "`review.round` باید عدد صحیح مثبت باشد")
        refinements = review.get("refinement_rounds")
        if (
            not isinstance(refinements, int)
            or isinstance(refinements, bool)
            or refinements < 0
        ):
            report.error(
                "INVALID_TYPE",
                "review.refinement_rounds",
                "`review.refinement_rounds` باید عدد صحیح نامنفی باشد",
            )
        batch = review.get("open_batch")
        if not isinstance(batch, list):
            report.error("INVALID_TYPE", "review.open_batch", "`review.open_batch` باید لیست باشد")
        else:
            open_batch = [str(item) for item in batch]
        if isinstance(consent, Mapping) and consent.get("consented") is True:
            bound = consent.get("plan_version")
            if not isinstance(bound, str) or not bound:
                report.error(
                    "CONSENT_WITHOUT_PLAN",
                    "overload_consent.plan_version",
                    "تأیید اضافه‌بار باید به نسخه برنامه‌ای که برایش داده شده گره بخورد",
                )
            elif review.get("plan_version") is not None and bound != review.get("plan_version"):
                report.error(
                    "CONSENT_STALE",
                    "overload_consent.plan_version",
                    "تأیید اضافه‌بار به نسخه برنامه دیگری گره خورده است",
                )
    else:
        report.error("INVALID_TYPE", "review", "`review` باید `mapping` باشد")

    pending = draft.get("pending")
    if isinstance(pending, Mapping):
        _check_keys(report, pending, PENDING_KEYS, "pending")
        _check_enum(report, "pending.action", pending.get("action"), PENDING_ACTIONS)
        if pending.get("proposal") is not None:
            proposal = pending.get("proposal")
            if isinstance(proposal, Mapping):
                _check_keys(report, proposal, PROPOSAL_KEYS, "pending.proposal")
            else:
                report.error("INVALID_TYPE", "pending.proposal", "`pending.proposal` باید `mapping` باشد")
    else:
        report.error("INVALID_TYPE", "pending", "`pending` باید `mapping` باشد")

    tasks = draft.get("tasks")
    if not isinstance(tasks, list):
        report.error("INVALID_TYPE", "tasks", "`tasks` باید لیست باشد")
        tasks = []
    requests = draft.get("requests")
    if not isinstance(requests, list):
        report.error("INVALID_TYPE", "requests", "`requests` باید لیست باشد")
        requests = []
    deferred = draft.get("deferred")
    if not isinstance(deferred, list):
        report.error("INVALID_TYPE", "deferred", "`deferred` باید لیست باشد")
        deferred = []

    task_ids: set[str] = set()
    for index, task in enumerate(tasks):
        _check_task(report, task, index, str(draft.get("developer") or ""), open_batch)
        if isinstance(task, Mapping):
            task_id = task.get("id")
            if isinstance(task_id, str):
                if task_id in task_ids:
                    report.error("DUPLICATE_ID", f"tasks[{index}].id", f"شناسه تسک `{task_id}` تکراری است")
                task_ids.add(task_id)

    for request_index, request in enumerate(requests):
        _check_request(report, request, request_index, str(draft.get("developer") or ""))

    peer_declines = draft.get("peer_declines")
    if peer_declines is None:
        peer_declines = []
    if not isinstance(peer_declines, list):
        report.error("INVALID_TYPE", "peer_declines", "peer_declines must be a list")
        peer_declines = []
    for decline_index, entry in enumerate(peer_declines):
        prefix = f"peer_declines[{decline_index}]"
        if not isinstance(entry, Mapping):
            report.error("INVALID_TYPE", prefix, "each peer decline must be a mapping")
            continue
        _check_keys(report, entry, PEER_DECLINE_KEYS, prefix)
        _check_enum(
            report,
            f"{prefix}.reason_code",
            entry.get("reason_code"),
            tuple(DECLINE_REASONS),
        )

    for batch_id in open_batch:
        if batch_id not in task_ids:
            report.error(
                "OPEN_BATCH_UNKNOWN",
                "review.open_batch",
                f"شناسه `{batch_id}` در دسته بازبینی در `tasks` نیست",
            )

    for index, entry in enumerate(deferred):
        prefix = f"deferred[{index}]"
        if not isinstance(entry, Mapping):
            report.error("INVALID_TYPE", prefix, "هر ردیف `deferred` باید `mapping` باشد")
            continue
        _check_keys(report, entry, DEFERRED_KEYS, prefix)

    _check_audit(report, draft.get("audit"))

    if draft.get("state") in DRAFT_STATES:
        derived, _reason = derive_state(tasks)
        if draft.get("state") != derived:
            report.error(
                "STATE_MISMATCH",
                "state",
                f"وضعیت ذخیره‌شده `{draft.get('state')}` با وضعیت مشتق‌شده `{derived}` هم‌خوان نیست",
            )

    planned = 0.0
    for task in tasks:
        if not isinstance(task, Mapping) or task.get("state") == "cancelled":
            continue
        hours = task.get("hours_needed")
        if _is_number(hours):
            planned += float(hours)
    stored_planned = draft.get("planned_hours")
    if _is_number(stored_planned) and abs(float(stored_planned) - planned) > 1e-9:
        report.error(
            "PLANNED_HOURS_MISMATCH",
            "planned_hours",
            f"`planned_hours` برابر `{stored_planned}` است اما جمع تسک‌های لغو‌نشده {planned:g} است",
        )

    capacity = draft.get("capacity_hours")
    if utilization is not None and (capacity is None or capacity == 0):
        report.error(
            "UTILIZATION_WITHOUT_CAPACITY",
            "utilization_pct",
            "`utilization_pct` باید تا وقتی `capacity_hours` خالی یا صفر است `null` باشد",
        )
    if draft.get("capacity_status") == "computed" and capacity is None:
        report.error(
            "CAPACITY_STATUS_WITHOUT_HOURS",
            "capacity_hours",
            "`capacity_status` برابر `computed` است اما `capacity_hours` خالی است",
        )

    return report


# ── Body rendering ──────────────────────────────────────────────────────────


def _text(value: Any, fallback: str = "—") -> str:
    rendered = isoformat(value)
    if rendered is None or rendered == "":
        return fallback
    return str(rendered)


def _display_date(value: Any) -> str:
    """A team-facing date: Gregorian ISO with the Jalali date in parentheses."""
    text = _text(value)
    if text == "—":
        return text
    try:
        return language.format_date(date.fromisoformat(text[:10]))
    except (TypeError, ValueError):
        return text


def _display_moment(value: Any) -> str:
    """A team-facing deadline: the date with Jalali, clock time kept Latin."""
    text = _text(value)
    if text == "—":
        return text
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return text
    label = language.format_date(moment.date())
    if "T" in text or " " in text:
        return f"{label} {moment.strftime('%H:%M')}"
    return label


def _number(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _hours(value: Any) -> str:
    return f"{_number(value)}h" if _is_number(value) else "—"


def _boolean(value: Any) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    return _text(value)


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    lines = [
        "| " + " | ".join(_cell(header) for header in headers) + " |",
        "|" + "|".join("---" for _ in headers) + "|",
    ]
    if rows:
        lines.extend("| " + " | ".join(_cell(cell) for cell in row) + " |" for row in rows)
    else:
        lines.append("—")
    return lines


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _task_flags(task: Mapping[str, Any], draft: Mapping[str, Any]) -> str:
    flags: list[str] = []
    consent = draft.get("overload_consent") or {}
    if isinstance(consent, Mapping) and (consent.get("consented") or (consent.get("gap_hours") or 0) > 0):
        flags.append("overload")
    review = draft.get("review") or {}
    if isinstance(review, Mapping):
        if str(task.get("id")) in [str(item) for item in review.get("open_batch") or []]:
            flags.append("frozen")
        if review.get("late_consent"):
            flags.append("late_consent")
    if task.get("dedup_status") == "escalated":
        flags.append("dedup_escalated")
    if task.get("self_consented"):
        flags.append("self_consented")
    if task.get("origin") == "peer-assigned":
        flags.append("peer_assigned")
    carry = task.get("carry") or {}
    if isinstance(carry, Mapping) and carry.get("status") == "unclarified":
        flags.append("carry_unclarified")
    jira = task.get("jira") or {}
    if isinstance(jira, Mapping):
        if jira.get("write_status") == "failed":
            flags.append("write_failed")
        if jira.get("write_status") == "gated":
            flags.append("write_gated")
    if not flags:
        return "—"
    return ", ".join(f"`{flag}`" for flag in flags)


def render_body(draft: Mapping[str, Any]) -> str:
    """Render the Markdown body from the frontmatter. Never reads the old body."""
    tasks = [task for task in draft.get("tasks") or [] if isinstance(task, Mapping)]
    requests = [request for request in draft.get("requests") or [] if isinstance(request, Mapping)]
    audit = [entry for entry in draft.get("audit") or [] if isinstance(entry, Mapping)]
    deferred = [entry for entry in draft.get("deferred") or [] if isinstance(entry, Mapping)]
    state, reason = derive_state(tasks)
    stored_state = draft.get("state") or state
    stored_reason = draft.get("state_reason") or reason

    written = sum(1 for task in tasks if task.get("state") == "written")
    cancelled = sum(1 for task in tasks if task.get("state") == "cancelled")
    review = draft.get("review") if isinstance(draft.get("review"), Mapping) else {}
    basis = draft.get("capacity_basis") if isinstance(draft.get("capacity_basis"), Mapping) else {}
    consent = draft.get("overload_consent") if isinstance(draft.get("overload_consent"), Mapping) else {}
    planned = draft.get("planned_hours")
    capacity = draft.get("capacity_hours")
    headroom = (
        round(float(capacity) - float(planned), 1)
        if _is_number(capacity) and _is_number(planned)
        else None
    )

    lines: list[str] = [
        f"{language.HEADINGS['draft']} {_text(draft.get('display_name'))} · {_text(draft.get('sprint'))}",
        "",
        "> این فایل از روی frontmatter و به‌صورت خودکار ساخته می‌شود؛ فقط از Mattermost ویرایش کنید.",
        f"> نسخه {_text(draft.get('revision'))} · آخرین به‌روزرسانی {_text(draft.get('updated_at'))} توسط {_text(draft.get('updated_by'))}.",
        "",
        language.HEADINGS["summary"],
        "",
        language.FIELD_VALUE_HEADER,
        language.TABLE_SEPARATOR,
        f"| وضعیت | {stored_state} — {stored_reason} |",
        f"| اسپرینت | {_text(draft.get('sprint'))} ({_text(draft.get('sprint_number'))}) |",
        f"| ثبت‌شده | {_boolean(draft.get('sprint_registered'))} |",
        f"| تسک‌ها | {len(tasks)} ({written} نوشته‌شده، {cancelled} لغوشده) |",
        f"| برنامه‌ریزی‌شده / ظرفیت | {_hours(planned)} / {_hours(capacity)} |",
        f"| وضعیت ظرفیت | {_text(draft.get('capacity_status'))} |",
        f"| درصد استفاده | {_text(draft.get('utilization_pct'))}{'%' if _is_number(draft.get('utilization_pct')) else ''} |",
        f"| بازبینی | دور {_text(review.get('round'))} · {_text(review.get('last_decision'))} · نسخه برنامه {_text(review.get('plan_version'))} |",
        "",
        language.HEADINGS["capacity"],
        "",
        "| روزهای کاری | روزهای مراسم | مرخصی اعلام‌شده | تعطیلات | ظرفیت | برنامه‌ریزی‌شده | باقی‌مانده | تأیید اضافه‌بار |",
        "|---|---|---|---|---|---|---|---|",
        f"| {_text(basis.get('workdays'))} | {_text(basis.get('ceremony_days'))} | {_hours(basis.get('declared_off_hours'))} | {_hours(basis.get('holiday_hours'))} | {_hours(capacity)} | {_hours(planned)} | {_hours(headroom)} | {_boolean(consent.get('consented'))} |",
        "",
        language.HEADINGS["declared_days_off"],
        "",
    ]
    days_off = [day for day in draft.get("declared_days_off") or [] if isinstance(day, Mapping)]
    lines.extend(
        _table(
            ("تاریخ", "ساعت", "نوع", "دلیل", "منبع"),
            [
                (
                    _display_date(day.get("date")),
                    _hours(day.get("hours")),
                    _text(day.get("kind")),
                    _text(day.get("reason")),
                    _text(day.get("source")),
                )
                for day in days_off
            ],
        )
    )

    lines.extend(["", language.HEADINGS["tasks"], ""])
    if tasks:
        for task in tasks:
            lines.extend(
                [
                    f"### {_text(task.get('id'))} · {_text(task.get('title'))} — {_text(task.get('state'))}",
                    "",
                    language.FIELD_VALUE_HEADER,
                    language.TABLE_SEPARATOR,
                    f"| مسئول | {_text(task.get('assignee'))} |",
                    f"| منشأ / مرحله | {_text(task.get('origin'))} / {_text(task.get('phase'))} |",
                    f"| ساعت | {_hours(task.get('hours_needed'))} |",
                    f"| تکراری‌زدایی | {_text(task.get('dedup_status'))} · {_text(task.get('dedup_resolution'))} · مرجع {_text(task.get('dedup_log_ref'))} |",
                    f"| تأیید مدیر | {_text(task.get('manager_consent'))} · دور {_text(task.get('manager_consent_round'))} · {_text(task.get('consent_source'))} |",
                    f"| Jira | {_text(_mapping(task.get('jira')).get('key'))} · {_text(_mapping(task.get('jira')).get('write_status'))} · اقدام {_text(_mapping(task.get('jira')).get('pending_action'))} |",
                    f"| انتقال | {_text(_mapping(task.get('carry')).get('status'))} · {_hours(_mapping(task.get('carry')).get('last_known_remaining'))} → {_hours(_mapping(task.get('carry')).get('proposed_remaining'))} |",
                    "",
                    "**علت**",
                    "",
                    _text(task.get("cause")),
                    "",
                    "**راه‌حل پیشنهادی**",
                    "",
                    _text(task.get("proposed_solution")),
                    "",
                    "**معیارهای پذیرش**",
                    "",
                ]
            )
            criteria = [
                str(item)
                for item in task.get("acceptance_criteria") or []
                if _is_text(item)
            ]
            if criteria:
                lines.extend(f"- {criterion}" for criterion in criteria)
            else:
                lines.append("—")
            lines.extend(["", f"**نشانه‌ها** — {_task_flags(task, draft)}", ""])
    else:
        lines.extend(["—", ""])

    lines.extend([language.HEADINGS["peer_requests"], ""])
    if requests:
        for request in requests:
            lines.extend(
                [
                    f"### {_text(request.get('id'))} · → {_text(request.get('target'))} — {_text(request.get('state'))}",
                    "",
                    language.FIELD_VALUE_HEADER,
                    language.TABLE_SEPARATOR,
                    f"| تسک | {_text(request.get('task_id'))} |",
                    f"| ساعت | {_hours(request.get('hours_needed'))} |",
                    f"| مهلت | {_display_moment(request.get('deadline_at'))} |",
                    f"| تأیید مدیر | {_text(request.get('manager_consent'))} |",
                    "",
                ]
            )
    else:
        lines.extend(["—", ""])

    lines.extend([language.HEADINGS["deferred_changes"], ""])
    lines.extend(
        _table(
            ("زمان", "توسط", "تسک", "فیلد", "مقدار درخواستی", "دلیل"),
            [
                (
                    _text(entry.get("at")),
                    _text(entry.get("by")),
                    _text(entry.get("task_id")),
                    _text(entry.get("field")),
                    _text(entry.get("value")),
                    _text(entry.get("reason")),
                )
                for entry in deferred
            ],
        )
    )

    lines.extend(["", language.HEADINGS["audit"], ""])
    lines.extend(
        _table(
            ("ردیف", "زمان", "توسط", "نقش", "اقدام", "تسک", "جزئیات"),
            [
                (
                    _text(entry.get("seq")),
                    _text(entry.get("at")),
                    _text(entry.get("by")),
                    _text(entry.get("role")),
                    _text(entry.get("action")),
                    _text(entry.get("task_id")),
                    _text(entry.get("detail")),
                )
                for entry in audit
            ],
        )
    )

    lines.extend(
        [
            "",
            language.HEADINGS["metrics_captured"],
            "",
            "- این سند انبار متریک نیست. هر گذار بالا یک رویداد در",
            "  `02_Daily_Reports/team-metrics/<developer>.yaml` ثبت می‌کند.",
            "- خانواده‌ها: `intake.*`، `review.*`، `task.*`، `peer.*`، `adhoc.*`، `carry.*`، `jira.write.*`.",
            "- متن آزاد (`progress_note`، `deferred.reason`) هرگز به دفتر متریک وارد نمی‌شود.",
            "",
        ]
    )
    return "\n".join(lines)


def body_matches(draft: Mapping[str, Any], body: str) -> bool:
    """Compare a stored body with a fresh render, ignoring trailing newlines."""
    return render_body(draft).rstrip("\n") == str(body or "").rstrip("\n")
