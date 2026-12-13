"""The one declarative schema for ``config.yaml``.

Hermes owns the top-level zone (``agent``, ``model``, ``providers``, ...); every
knob Nabat reads lives under the single ``nabat:`` mapping. This module is the
only place that knows a knob's type, default, range, reload class, reader and
documentation, so startup validation, ``task config check``, the generated
README reference and the tests all agree by construction.

An absent block means the documented default (today's behaviour). A key inside
``nabat:`` that is unknown, mistyped, out of range, or an embedded ``${VAR}``
fails closed and names the key. The previous release's top-level blocks are
still read with a deprecation warning; a disagreeing ``nabat`` twin is refused.

The schema deliberately imports nothing from the rest of tasklib except
``errors``: the engine modules import their defaults from here, not the other
way around, so there is no cycle and no second source of truth.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from .errors import TaskError

CONFIG_VERSION = 2

LIVE = "live"
NEXT_SPRINT = "next sprint"
RESTART = "restart"
RELOAD_CLASSES = (LIVE, NEXT_SPRINT, RESTART)

# ── Shipped defaults (config.yaml → nabat) ──────────────────────────────────

DEFAULT_WORKDAYS = ("sat", "sun", "mon", "tue", "wed")
DEFAULT_HOURS_PER_DAY = 9
DEFAULT_ESTIMATE_HOURS_PER_DAY = 8
DEFAULT_CEREMONY_DAYS = 1
DEFAULT_TASK_HOURS_STEP = 0.5
DEFAULT_UTILIZATION_DECIMALS = 1
DEFAULT_TIMEZONE = "Asia/Tehran"
DEFAULT_RETENTION_SPRINTS = 12
DEFAULT_DIGEST_HOUR = 12
DEFAULT_STOPWORDS = frozenset(
    {
        # English
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "but",
        "by", "can", "could", "did", "do", "does", "for", "from", "had", "has",
        "have", "he", "her", "here", "him", "his", "how", "i", "if", "in",
        "into", "is", "it", "its", "may", "me", "might", "more", "most", "must",
        "my", "no", "not", "of", "on", "one", "only", "or", "our", "out", "she",
        "should", "so", "some", "such", "than", "that", "the", "their", "them",
        "then", "there", "these", "they", "this", "those", "to", "up", "us",
        "was", "we", "were", "what", "when", "where", "which", "who", "why",
        "will", "with", "would", "you", "your",
        # Persian (a deliberately small list)
        "از", "است", "آن", "این", "بر", "برای", "به", "بود", "با", "در", "را",
        "شود", "که", "می", "هم", "و", "یا", "یک", "تا", "او", "ما", "شما",
    }
)

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
FULL_WEEKDAY_NAMES = {
    "monday": "mon",
    "tuesday": "tue",
    "wednesday": "wed",
    "thursday": "thu",
    "friday": "fri",
    "saturday": "sat",
    "sunday": "sun",
}


@dataclass(frozen=True)
class ScheduleDefault:
    """One shipped cron job: the key under ``nabat.schedules`` and its values."""

    key: str
    job: str
    cron: str
    skill: str
    prompt: str


SCHEDULE_DEFAULTS = (
    ScheduleDefault(
        key="nightly-audit",
        job="nightly-audit-and-ping",
        cron="0 20 * * *",
        skill="nightly-audit-and-ping",
        prompt=(
            "Run the nightly-audit-and-ping skill: cross-check active Jira tasks "
            "against GitLab activity, send at most one polite Mattermost DM per "
            "developer with anomalies, and log results in 01_Daily_Clarifications.md."
        ),
    ),
    ScheduleDefault(
        key="daily-report",
        job="daily-management-report",
        cron="0 12 * * *",
        skill="daily-management-report",
        prompt=(
            "Run the daily-management-report skill: generate the 48-hour management "
            "report with Mermaid diagrams, archive in 02_Daily_Reports/, commit/push, "
            "post to the management channel, then run `metrics digest` so the helper "
            "posts the totals-only team digest to the team channel."
        ),
    ),
    ScheduleDefault(
        key="sprint-lifecycle-tick",
        job="sprint-lifecycle-tick",
        cron="5 0 * * *",
        skill="sprint-lifecycle",
        prompt=(
            "Run the sprint-lifecycle skill in tick mode: execute its tick helper, "
            "post pending start/end/rollover announcements, create the 14-day "
            "rollover sprint when no next sprint exists, migrate unfinished tasks "
            "to the new Jira sprint, alert admins and the team, and commit/push the "
            "registry and sprint folders."
        ),
    ),
    ScheduleDefault(
        key="task-sweep",
        job="planner-reminder-sweep",
        cron="0 9,12,17 * * *",
        skill="task-scheduler",
        prompt=(
            "Run the task-scheduler skill in sweep mode: execute the scheduler "
            "sweep helper, send only due reminders as private DMs inside each "
            "recipient's preferred_dm_hours, record every send in the per-sprint "
            "notification ledger, retry failed sends, and never decide, approve, "
            "or post to the team channel."
        ),
    ),
)


# ── Field model ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Field:
    """One leaf of the ``nabat:`` zone."""

    path: str
    kind: str
    default: Any
    reload: str
    reader: str
    doc: str
    v1: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    code: str = "INVALID_CONFIG"


def _field(path: str, kind: str, default: Any, reload: str, reader: str, doc: str,
           *, v1: str | None = None, legacy: bool = True,
           minimum: float | None = None,
           maximum: float | None = None, code: str = "INVALID_CONFIG") -> Field:
    # ``legacy=False`` marks a v2-only key whose path would otherwise collide
    # with a Hermes zone of the same name (top-level ``gitlab``), so the v1
    # compatibility gate must not look for a twin there.
    return Field(
        path=path,
        kind=kind,
        default=default,
        reload=reload,
        reader=reader,
        doc=doc,
        v1=(v1 or path) if legacy else None,
        minimum=minimum,
        maximum=maximum,
        code=code,
    )


FIELDS: tuple[Field, ...] = (
    # Capacity — the calendar baseline. A change is pinned at sprint start and
    # applies to the next sprint; it never rewrites a declared capacity.
    _field("capacity.workdays", "weekdays", DEFAULT_WORKDAYS, NEXT_SPRINT,
           "tasklib.capacity", "Working weekdays, one of mon..sun; empty is invalid.",
           code="INVALID_WORKWEEK"),
    _field("capacity.hours_per_day", "number", DEFAULT_HOURS_PER_DAY, NEXT_SPRINT,
           "tasklib.capacity", "Hours in one full capacity day (1–24).",
           minimum=1, maximum=24, code="INVALID_HOURS_PER_DAY"),
    _field("capacity.estimate_hours_per_day", "number", DEFAULT_ESTIMATE_HOURS_PER_DAY,
           NEXT_SPRINT, "tasklib.intake",
           "Hours a day unit means at intake; a positive 0.5 multiple no greater "
           "than hours_per_day. Day and half-day are input units only.",
           minimum=0, code="INVALID_ESTIMATE_HOURS_PER_DAY"),
    _field("capacity.ceremony_days", "int", DEFAULT_CEREMONY_DAYS, NEXT_SPRINT,
           "tasklib.capacity", "Ceremony days deducted from each work week (>=0).",
           minimum=0),
    _field("capacity.task_hours_step", "number", DEFAULT_TASK_HOURS_STEP, NEXT_SPRINT,
           "tasklib.capacity", "Rounding step for task hours (>0).",
           minimum=0),
    _field("capacity.utilization_decimals", "int", DEFAULT_UTILIZATION_DECIMALS,
           NEXT_SPRINT, "tasklib.capacity",
           "Decimal places in a rendered utilization percentage (>=0).", minimum=0),
    # Dedup — live on the next command.
    _field("dedup.weights.title", "number", 0.6, LIVE, "tasklib.dedup",
           "Title contribution to the duplicate score.", minimum=0, maximum=1),
    _field("dedup.weights.cause", "number", 0.3, LIVE, "tasklib.dedup",
           "Cause contribution to the duplicate score.", minimum=0, maximum=1),
    _field("dedup.weights.assignee", "number", 0.1, LIVE, "tasklib.dedup",
           "Assignee contribution to the duplicate score.", minimum=0, maximum=1),
    _field("dedup.title_threshold", "number", 0.6, LIVE, "tasklib.dedup",
           "Title score at which a candidate is shown.", minimum=0, maximum=1),
    _field("dedup.likely_threshold", "number", 0.8, LIVE, "tasklib.dedup",
           "Combined score at which a candidate is a likely duplicate.",
           minimum=0, maximum=1),
    _field("dedup.shared_token_min", "int", 3, LIVE, "tasklib.dedup",
           "Shared tokens needed for an assignee match to count (>=0).", minimum=0),
    _field("dedup.jira_lookback_days", "int", 90, LIVE, "tasklib.dedup",
           "Jira lookback window for duplicate search, in days (>=0).", minimum=0),
    _field("dedup.jira_max_results", "int", 50, LIVE, "tasklib.dedup",
           "Maximum Jira results per duplicate search (>=1).", minimum=1),
    _field("dedup.max_candidates", "int", 3, LIVE, "tasklib.dedup",
           "Maximum duplicate candidates shown per task (>=1).", minimum=1),
    _field("dedup.max_query_tokens", "int", 5, LIVE, "tasklib.dedup",
           "Maximum title/cause tokens in a Jira query (>=1).", minimum=1),
    _field("dedup.stopwords", "stopwords", DEFAULT_STOPWORDS, LIVE, "tasklib.dedup",
           "Extra bilingual stopwords; merged with the built-in seed list."),
    # Metrics — live. Retention caps snapshots only; the per-person series is
    # outside this knob.
    _field("metrics.retention_sprints", "int", DEFAULT_RETENTION_SPRINTS, LIVE,
           "tasklib.metrics", "Sprints of snapshots kept before pruning (>=0).",
           minimum=0, code="PRUNE_RETENTION_INVALID"),
    _field("metrics.digest_hour", "int", DEFAULT_DIGEST_HOUR, LIVE,
           "tasklib.metrics",
           "Local hour (0–23) at or after which the daily team digest fires.",
           minimum=0, maximum=23),
    # Faults — live on the next detection or decision.
    _field("faults.decision_working_days", "int", 2, LIVE, "tasklib.faults",
           "Working days an admin has to decide a fault proposal (>=0).", minimum=0),
    _field("faults.reproposal_cooldown_sprints", "int", 2, LIVE, "tasklib.faults",
           "Sprints before a dismissed fault pattern may be proposed again (>=0).",
           minimum=0),
    _field("faults.types.commitment_pattern.min_consecutive_sprints", "int", 2, LIVE,
           "tasklib.faults", "Consecutive sprints that raise a commitment pattern (>=1).",
           minimum=1),
    _field("faults.types.responsiveness_pattern.min_sprints", "int", 2, LIVE,
           "tasklib.faults", "Sprints that raise a responsiveness pattern (>=1).",
           minimum=1),
    _field("faults.types.peer_pattern.min_expired", "int", 2, LIVE, "tasklib.faults",
           "Expired peer requests that raise a peer pattern (>=1).", minimum=1),
    _field("faults.types.peer_pattern.min_sprints", "int", 2, LIVE, "tasklib.faults",
           "Sprints that raise a peer pattern (>=1).", minimum=1),
    _field("faults.severity.medium_at_consecutive_sprints", "int", 3, LIVE,
           "tasklib.faults", "Consecutive sprints that make a fault medium (>=1).",
           minimum=1),
    _field("faults.severity.high_at_consecutive_sprints", "int", 4, LIVE,
           "tasklib.faults", "Consecutive sprints that make a fault high (>=1).",
           minimum=1),
    # Thresholds — live. stall_hours and mr_review_wait_hours are read by the
    # nightly audit skill; both are declared here so the model sees one source.
    _field("thresholds.stall_hours", "number", 24, LIVE, "nightly-audit-and-ping",
           "In Progress with no GitLab activity for this many hours is a stall (>=0).",
           minimum=0),
    _field("thresholds.mr_review_wait_hours", "number", 48, LIVE,
           "nightly-audit-and-ping",
           "An open MR without review activity for this many hours is a wait (>=0).",
           minimum=0),
    # Sprint — the registry path is read live; the zone needs a recreate because
    # it is also the container clock.
    _field("sprint.registry", "nullable_str", None, LIVE, "tasklib.tick",
           "Sprint registry path; absent means <vault>/01_Sprints/sprint-registry.yaml "
           "and SPRINT_REGISTRY remains the operator override."),
    _field("sprint.timezone", "timezone", DEFAULT_TIMEZONE, RESTART,
           "tasklib.tick", "Sprint and container timezone; TZ must equal it."),
    # Jira read-side — the writer reads these on every write. Hermes reads its
    # own MCP settings from mcp_servers.jira, not here.
    _field("jira.base_url", "nullable_str", None, LIVE, "tasklib.writer",
           "Jira base URL; keep it in the environment and name it here."),
    _field("jira.service_username", "nullable_str", None, LIVE, "tasklib.writer",
           "Service account used as the reporter fallback."),
    _field("jira.project_keys", "project_keys", (), LIVE, "tasklib.writer",
           "Jira project key(s): a comma-separated string or a list."),
    _field("jira.board_id", "nullable_str", None, LIVE, "tasklib.writer",
           "Optional Scrum board id."),
    _field("jira.board_name", "nullable_str", None, LIVE, "tasklib.writer",
           "Preferred Scrum board name (case and separator insensitive)."),
    _field("jira.board_aliases", "nullable_str", None, LIVE, "tasklib.writer",
           "Comma-separated board alias=target pairs."),
    _field("jira.cancel_status", "nullable_str", None, LIVE, "tasklib.writer",
           "Optional transition name used to cancel an issue."),
    # GitLab read-side — the close snapshot's merged-MR count. Absent projects
    # means no read and a null count; the token stays in the environment.
    _field("gitlab.base_url", "nullable_str", None, LIVE, "tasklib.metrics",
           "GitLab base URL; keep it in the environment and name it here.",
           legacy=False),
    _field("gitlab.projects", "project_keys", (), LIVE, "tasklib.metrics",
           "GitLab projects whose merged MRs feed the close metrics: ids or "
           "group/project paths, a comma-separated string or a list. Absent "
           "means no read and a null count. The token comes from "
           "GITLAB_METRICS_TOKEN, then GITLAB_GROUP_ACCESS_TOKEN, then "
           "GITLAB_TOKEN.", legacy=False),
)

for _schedule in SCHEDULE_DEFAULTS:
    FIELDS += (
        _field(f"schedules.{_schedule.key}.job", "str", _schedule.job, RESTART,
               "tasklib.cron", "Hermes cron job name (managed by `cron reconcile`)."),
        _field(f"schedules.{_schedule.key}.cron", "cron", _schedule.cron, RESTART,
               "tasklib.cron", "Five-field cron expression."),
        _field(f"schedules.{_schedule.key}.skill", "str", _schedule.skill, RESTART,
               "tasklib.cron", "Skill the job runs."),
        _field(f"schedules.{_schedule.key}.prompt", "text", _schedule.prompt, RESTART,
               "tasklib.cron", "Self-contained prompt handed to Hermes."),
    )

FIELDS_BY_PATH = {entry.path: entry for entry in FIELDS}


# Constants that stay code because they are structural, not policy. Rendered in
# the reference so nothing looks configurable that is not.
NOT_CONFIGURABLE: tuple[tuple[str, str, str], ...] = (
    ("config_version", "2", "Artifact schema gate, not a policy knob."),
    ("sprint length", "14 days", "Rollover is a lifecycle rule; changing it is a code change."),
    ("sprint calendar", "planning/calendar.yaml", "Per-sprint team off days live in the sprint record, not the global config."),
    ("nightly anomaly DM cap", "1 per developer per run", "A variable cap is a later policy change; the cron prompt states the literal."),
    ("notification ledger schema", "1", "Stored state shape; a new shape is a migration, not a knob."),
    ("cron managed-state path", "$HERMES_HOME/nabat/managed-crons.json", "Reconcile bookmark; derived, never hand-edited."),
)


class ConfigFieldError(TaskError):
    """One ``nabat:`` value is malformed, mistyped, out of range or unknown."""

    reader = "operator"

    def __init__(self, message: str, *, key: str, code: str = "INVALID_CONFIG",
                 details: Mapping[str, Any] | None = None) -> None:
        super().__init__(
            message,
            code=code,
            details={"key": key, **(details or {})},
        )
        self.key = key


@dataclass(frozen=True)
class Effective:
    """The fully validated, defaulted view of one config document."""

    path: Any
    version: int
    values: Mapping[str, Any]
    sources: Mapping[str, str]
    warnings: tuple[str, ...] = ()
    disabled: frozenset[str] = frozenset()

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def subtree(self, prefix: str) -> dict[str, Any]:
        """A nested mapping of every effective value under ``prefix``."""
        root: dict[str, Any] = {}
        head = prefix + "."
        for key, value in self.values.items():
            if key == prefix:
                continue
            if not key.startswith(head):
                continue
            parts = key[len(head):].split(".")
            node = root
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = value
        return root

    def schedules(self) -> list[dict[str, Any]]:
        return [self.subtree(f"schedules.{schedule.key}") | {"key": schedule.key}
                for schedule in SCHEDULE_DEFAULTS if schedule.key not in self.disabled]

    def as_data(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "values": [
                {
                    "key": entry.path,
                    "value": _json_value(self.values.get(entry.path)),
                    "type": _type_name(entry.kind),
                    "default": _json_value(entry.default),
                    "reload": entry.reload,
                    "reader": entry.reader,
                    "source": self.sources.get(entry.path, "default"),
                    "documented": entry.doc,
                }
                for entry in FIELDS
            ],
            "not_configurable": [
                {"name": name, "value": value, "reason": reason}
                for name, value, reason in NOT_CONFIGURABLE
            ],
            "warnings": list(self.warnings),
        }


# ── Validation ──────────────────────────────────────────────────────────────


_MALFORMED = object()
_PLACEHOLDER = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_EMBEDDED = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")
_CRON = re.compile(r"^[0-9*/,\-]+$")


def _build_tree() -> dict[str, Any]:
    tree: dict[str, Any] = {}
    for entry in FIELDS:
        parts = entry.path.split(".")
        node = tree
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):  # pragma: no cover - schema is fixed
                raise AssertionError(f"schema path collision at {entry.path}")
        node[parts[-1]] = entry
    return tree


TREE = _build_tree()


def _dig(document: Any, path: str) -> tuple[bool, Any]:
    node = document
    for part in path.split("."):
        if not isinstance(node, Mapping):
            return True, _MALFORMED
        if part not in node:
            return False, None
        node = node[part]
    return True, node


def _json_value(value: Any) -> Any:
    if isinstance(value, frozenset):
        return sorted(value)
    if isinstance(value, tuple):
        return list(value)
    return value


def _type_name(kind: str) -> str:
    return {
        "number": "number",
        "int": "integer",
        "bool": "boolean",
        "str": "string",
        "nullable_str": "string (optional)",
        "weekdays": "weekday list",
        "stopwords": "string list",
        "project_keys": "string or list",
        "cron": "5-field cron",
        "timezone": "IANA timezone",
        "text": "text",
    }.get(kind, kind)


def env_reference(value: Any) -> str | None:
    """The env variable named by a whole ``${VAR}`` value, else ``None``."""
    match = _PLACEHOLDER.match(str(value or ""))
    return match.group(1) if match else None


def _placeholder(value: str, key: str) -> str | None:
    """Return the env var when the whole value names one, else raise on embedding."""
    if "${" not in value:
        return None
    match = _PLACEHOLDER.match(value)
    if not match:
        raise ConfigFieldError(
            f"{key} may only name an env source as a whole ${{VAR}} reference",
            key=key,
            details={"value": value},
        )
    return match.group(1)


def _number(entry: Field, raw: Any) -> int | float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ConfigFieldError(f"{entry.path} must be a number", key=entry.path,
                               code=entry.code, details={"value": raw})
    value: int | float = raw
    if entry.minimum is not None and float(value) < entry.minimum:
        raise ConfigFieldError(
            f"{entry.path} must be at least {entry.minimum:g}", key=entry.path,
            code=entry.code, details={"value": raw, "minimum": entry.minimum})
    if entry.maximum is not None and float(value) > entry.maximum:
        raise ConfigFieldError(
            f"{entry.path} must be at most {entry.maximum:g}", key=entry.path,
            code=entry.code, details={"value": raw, "maximum": entry.maximum})
    return value


def _integer(entry: Field, raw: Any) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ConfigFieldError(f"{entry.path} must be an integer", key=entry.path,
                               code=entry.code, details={"value": raw})
    if entry.minimum is not None and raw < entry.minimum:
        raise ConfigFieldError(
            f"{entry.path} must be at least {entry.minimum:g}", key=entry.path,
            code=entry.code, details={"value": raw, "minimum": entry.minimum})
    if entry.maximum is not None and raw > entry.maximum:
        raise ConfigFieldError(
            f"{entry.path} must be at most {entry.maximum:g}", key=entry.path,
            code=entry.code, details={"value": raw, "maximum": entry.maximum})
    return raw


def _weekdays(entry: Field, raw: Any) -> tuple[str, ...]:
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise ConfigFieldError(f"{entry.path} must be a list of weekdays",
                               key=entry.path, code=entry.code, details={"value": raw})
    days: list[str] = []
    for item in raw:
        text = str(item).strip().lower()
        name = FULL_WEEKDAY_NAMES.get(text, text)
        if name not in WEEKDAYS:
            raise ConfigFieldError(
                f"{entry.path} names an unknown weekday {item!r}",
                key=entry.path, code=entry.code, details={"value": item})
        if name not in days:
            days.append(name)
    if not days:
        raise ConfigFieldError(f"{entry.path} must not be empty", key=entry.path,
                               code=entry.code, details={"empty": True})
    return tuple(days)


def _stopwords(entry: Field, raw: Any) -> frozenset[str]:
    if not isinstance(raw, (list, tuple, set, frozenset)):
        raise ConfigFieldError(f"{entry.path} must be a list of words", key=entry.path,
                               code=entry.code, details={"value": raw})
    extra = {str(item).strip().lower() for item in raw if str(item).strip()}
    return frozenset(entry.default) | extra


def _project_keys(entry: Field, raw: Any) -> tuple[str, ...]:
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return ()
        _placeholder(text, entry.path)
        return tuple(part.strip() for part in text.split(",") if part.strip())
    if isinstance(raw, (list, tuple)):
        keys: list[str] = []
        for item in raw:
            text = str(item).strip()
            if text:
                _placeholder(text, entry.path)
                keys.append(text)
        return tuple(keys)
    raise ConfigFieldError(f"{entry.path} must be a string or a list", key=entry.path,
                           code=entry.code, details={"value": raw})


def _cron(entry: Field, raw: Any) -> str:
    if not isinstance(raw, str):
        raise ConfigFieldError(f"{entry.path} must be a cron string", key=entry.path,
                               code=entry.code, details={"value": raw})
    parts = raw.split()
    if len(parts) != 5 or any(not _CRON.match(part) for part in parts):
        raise ConfigFieldError(f"{entry.path} is not a five-field cron expression",
                               key=entry.path, code=entry.code, details={"value": raw})
    return " ".join(parts)


def _timezone(entry: Field, raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigFieldError(f"{entry.path} must be an IANA timezone", key=entry.path,
                               code=entry.code, details={"value": raw})
    value = raw.strip()
    if _placeholder(value, entry.path):
        return value
    try:
        ZoneInfo(value)
    except Exception as exc:  # noqa: BLE001 - any failure is an invalid zone
        raise ConfigFieldError(
            f"{entry.path} is not a known timezone: {value}",
            key=entry.path, code=entry.code,
            details={"value": value, "error": str(exc)},
        ) from exc
    return value


def _text(entry: Field, raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigFieldError(f"{entry.path} must be non-empty text", key=entry.path,
                               code=entry.code, details={"value": raw})
    return raw.strip()


def _nullable_str(entry: Field, raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ConfigFieldError(f"{entry.path} must be a string", key=entry.path,
                               code=entry.code, details={"value": raw})
    value = raw.strip()
    if not value:
        return None
    _placeholder(value, entry.path)
    return value


def _plain_str(entry: Field, raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigFieldError(f"{entry.path} must be a non-empty string", key=entry.path,
                               code=entry.code, details={"value": raw})
    value = raw.strip()
    _placeholder(value, entry.path)
    return value


_PARSERS: dict[str, Callable[[Field, Any], Any]] = {
    "number": _number,
    "int": _integer,
    "weekdays": _weekdays,
    "stopwords": _stopwords,
    "project_keys": _project_keys,
    "cron": _cron,
    "timezone": _timezone,
    "text": _text,
    "nullable_str": _nullable_str,
    "str": _plain_str,
}


def _check_unknown(node: Mapping[str, Any], tree: Mapping[str, Any], prefix: str) -> None:
    for key, value in node.items():
        full = f"{prefix}{key}"
        if key not in tree:
            raise ConfigFieldError(f"unknown key inside nabat: {full}", key=full,
                                   details={"key": full})
        child = tree[key]
        if isinstance(child, Field):
            continue
        if not isinstance(value, Mapping):
            raise ConfigFieldError(f"{full} must be a mapping", key=full,
                                   details={"key": full})
        _check_unknown(value, child, full + ".")


def _check_estimate_day(values: Mapping[str, Any], sources: Mapping[str, str]) -> None:
    """``estimate_hours_per_day`` is a positive 0.5 multiple within the capacity day.

    The upper bound depends on another key, so it cannot live on the field's own
    ``minimum``/``maximum`` pair. A default that a shrunken capacity day makes
    invalid is refused too: absent means the default, and the default must obey
    the same rule.
    """
    key = "capacity.estimate_hours_per_day"
    estimate = values.get(key)
    if estimate is None:
        return
    number = float(estimate)
    if number <= 0 or abs(round(number * 2) - number * 2) > 1e-9:
        raise ConfigFieldError(
            f"{key} must be a positive multiple of 0.5",
            key=key,
            code="INVALID_ESTIMATE_HOURS_PER_DAY",
            details={"value": estimate, "source": sources.get(key, "default")},
        )
    hours = values.get("capacity.hours_per_day")
    if hours is not None and number > float(hours):
        raise ConfigFieldError(
            f"{key} must be at most capacity.hours_per_day ({float(hours):g})",
            key=key,
            code="INVALID_ESTIMATE_HOURS_PER_DAY",
            details={
                "value": estimate,
                "hours_per_day": hours,
                "source": sources.get(key, "default"),
            },
        )


def validate(document: Mapping[str, Any]) -> Effective:
    """Validate one config document and return every effective value."""
    version = document.get("config_version")
    if version is not None and version != CONFIG_VERSION:
        raise ConfigFieldError(
            f"config_version must be {CONFIG_VERSION}, got {version!r}",
            key="config_version", details={"value": version},
        )

    nabat = document.get("nabat")
    if nabat is not None and not isinstance(nabat, Mapping):
        raise ConfigFieldError("nabat must be a mapping", key="nabat",
                               details={"value": nabat})
    nabat = nabat or {}
    _check_unknown(nabat, TREE, "")

    # A present `schedules:` mapping is the complete set of desired jobs; a key
    # it omits is not desired (and a managed job of that name is removed). An
    # absent block still means the four documented defaults.
    schedule_block = None
    if isinstance(nabat.get("schedules"), Mapping):
        schedule_block = nabat["schedules"]
    elif isinstance(document.get("schedules"), Mapping):
        schedule_block = document["schedules"]
    disabled: frozenset[str] = frozenset()
    if schedule_block is not None:
        disabled = frozenset(
            schedule.key for schedule in SCHEDULE_DEFAULTS
            if schedule.key not in schedule_block
        )

    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    warnings: list[str] = []
    legacy_keys: list[str] = []

    for entry in FIELDS:
        if entry.path.startswith("schedules.") and entry.path.split(".")[1] in disabled:
            values[entry.path] = None
            sources[entry.path] = "absent"
            continue
        new_present, new_raw = _dig(nabat, entry.path)
        old_present, old_raw = (False, None)
        if entry.v1:
            old_present, old_raw = _dig(document, entry.v1)

        if new_present and new_raw is not _MALFORMED:
            if old_present and old_raw is not _MALFORMED:
                if old_raw != new_raw:
                    raise ConfigFieldError(
                        f"config.yaml sets both {entry.v1} and nabat.{entry.path} "
                        "with different values",
                        key=f"nabat.{entry.path}",
                        details={"legacy": entry.v1, "v1_value": old_raw,
                                 "nabat_value": new_raw},
                    )
                warnings.append(
                    f"{entry.v1} duplicates nabat.{entry.path}; remove the v1 twin"
                )
            source = "nabat"
            raw = new_raw
        elif old_present:
            source = "v1"
            raw = old_raw
            legacy_keys.append(entry.v1 or entry.path)
        else:
            source = "default"
            raw = entry.default

        if raw is _MALFORMED:
            prefix = (entry.path if source == "nabat" else (entry.v1 or entry.path))
            block = prefix.rsplit(".", 1)[0]
            key = f"nabat.{block}" if source == "nabat" else block
            raise ConfigFieldError(f"{key} must be a mapping", key=key,
                                   code="INVALID_CONFIG")
        parser = _PARSERS[entry.kind]
        try:
            values[entry.path] = parser(entry, raw)
        except ConfigFieldError as exc:
            exc.details.setdefault("source", source)
            raise
        sources[entry.path] = source

    _check_estimate_day(values, sources)

    if legacy_keys:
        warned = sorted(set(legacy_keys))
        warnings.insert(
            0,
            "config.yaml uses the v1 top-level blocks below nabat:; move them under "
            "nabat: before the next release (read for one more release): "
            + ", ".join(warned),
        )
    if version is None and not legacy_keys:
        warnings.insert(0, "config_version: 2 is missing; add it to the config")

    job_names = [values[f"schedules.{schedule.key}.job"]
                 for schedule in SCHEDULE_DEFAULTS if schedule.key not in disabled]
    if len(job_names) != len(set(job_names)):
        raise ConfigFieldError(
            "two nabat.schedules entries name the same Hermes job",
            key="schedules",
            details={"jobs": job_names},
        )

    return Effective(
        path=None,
        version=CONFIG_VERSION if version == CONFIG_VERSION else 1,
        values=values,
        sources=sources,
        warnings=tuple(dict.fromkeys(warnings)),
        disabled=disabled,
    )


def defaults() -> dict[str, Any]:
    """Every effective value from the documented defaults alone."""
    values: dict[str, Any] = {}
    for entry in FIELDS:
        values[entry.path] = _PARSERS[entry.kind](entry, entry.default)
    return values


# ── Generated reference ─────────────────────────────────────────────────────


def _render_default(entry: Field) -> str:
    if entry.kind == "stopwords":
        return f"built-in {len(entry.default)}-word bilingual seed"
    return _render_scalar(_json_value(entry.default))


def _render_scalar(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (list, tuple)):
        return ", ".join(_render_scalar(item) for item in value)
    return str(value).replace("|", "\\|")


def render_reference() -> str:
    """Markdown for the generated README/reference section."""
    lines = [
        "Every key below lives under `nabat:` in `config.yaml`. An absent block",
        "means the documented default. A malformed, mistyped, out-of-range or",
        "unknown key inside `nabat:` fails closed and names the key.",
        "",
        "### `nabat:` keys",
        "",
        "| Key | Type | Default | Reload | Read by | Meaning |",
        "|---|---|---|---|---|---|",
    ]
    for entry in FIELDS:
        # Escape outside the f-string: Python 3.11 rejects a backslash inside
        # an f-string expression, and the image still runs 3.11.
        doc = entry.doc.replace("|", "\\|")
        lines.append(
            f"| `{entry.path}` | {_type_name(entry.kind)} | {_render_default(entry)} "
            f"| {entry.reload} | `{entry.reader}` | {doc} |"
        )
    lines += [
        "",
        "### Cron jobs",
        "",
        "`nabat.schedules` is the only cron definition; `task cron reconcile`",
        "creates, edits in place, or removes the managed Hermes jobs. Skill",
        "frontmatter carries `schedule: config`, never an expression.",
        "",
        "| Config key | Job | Cron | Skill | Reload |",
        "|---|---|---|---|---|",
    ]
    for schedule in SCHEDULE_DEFAULTS:
        lines.append(
            f"| `schedules.{schedule.key}` | `{schedule.job}` | `{schedule.cron}` "
            f"| `{schedule.skill}` | {RESTART} |"
        )
    lines += [
        "",
        "### Not configurable",
        "",
        "| Constant | Value | Why it stays in code |",
        "|---|---|---|",
    ]
    for name, value, reason in NOT_CONFIGURABLE:
        lines.append(f"| {name} | {value} | {reason} |")
    return "\n".join(lines) + "\n"


REFERENCE_BEGIN = "<!-- BEGIN GENERATED CONFIG REFERENCE -->"
REFERENCE_END = "<!-- END GENERATED CONFIG REFERENCE -->"


def replace_reference(text: str) -> str:
    """Return ``text`` with the generated reference section rewritten."""
    if REFERENCE_BEGIN not in text or REFERENCE_END not in text:
        raise ValueError("the reference has no generated-section markers")
    before, rest = text.split(REFERENCE_BEGIN, 1)
    _old, after = rest.split(REFERENCE_END, 1)
    return f"{before}{REFERENCE_BEGIN}\n{render_reference()}{REFERENCE_END}{after}"


def write_reference(path: Path) -> bool:
    """Rewrite the generated section in ``path``; return True if it changed."""
    text = path.read_text(encoding="utf-8")
    updated = replace_reference(text)
    if updated == text:
        return False
    path.write_text(updated, encoding="utf-8")
    return True


__all__ = (
    "CONFIG_VERSION",
    "ConfigFieldError",
    "DEFAULT_CEREMONY_DAYS",
    "DEFAULT_DIGEST_HOUR",
    "DEFAULT_ESTIMATE_HOURS_PER_DAY",
    "DEFAULT_HOURS_PER_DAY",
    "DEFAULT_RETENTION_SPRINTS",
    "DEFAULT_STOPWORDS",
    "DEFAULT_TASK_HOURS_STEP",
    "DEFAULT_TIMEZONE",
    "DEFAULT_UTILIZATION_DECIMALS",
    "DEFAULT_WORKDAYS",
    "Effective",
    "FIELDS",
    "LIVE",
    "NEXT_SPRINT",
    "NOT_CONFIGURABLE",
    "REFERENCE_BEGIN",
    "REFERENCE_END",
    "RELOAD_CLASSES",
    "RESTART",
    "SCHEDULE_DEFAULTS",
    "WEEKDAYS",
    "defaults",
    "env_reference",
    "render_reference",
    "replace_reference",
    "validate",
    "write_reference",
)


if __name__ == "__main__":
    readme = Path(__file__).resolve().parents[4] / "README.md"
    changed = write_reference(readme)
    print(("updated" if changed else "already current") + f": {readme}")
