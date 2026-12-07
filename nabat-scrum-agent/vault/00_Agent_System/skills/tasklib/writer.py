"""The one deterministic Jira writer.

An approved task becomes exactly one Jira ``Task`` issue. The writer owns every
rule in D13 that does not need a network client library:

* preflight (state, consent bundle, dedup, sprint, project, identity, content);
* the canonical managed description block and its exact marker;
* action selection (create, adopt, update, attach, verify, cancel);
* idempotency by ``Nabat-Draft-ID`` search before any create;
* attach only to the active sprint, never a move between sprints;
* read-back verification with a one-field correction;
* the task/Draft/audit/overview state after success or partial failure.

The transport is injected. Tests use the fixture transport; production uses the
MCP write transport. The module never prints, never touches the feature switch,
and never decides consent: it recomputes the bundle and refuses on a mismatch.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import yaml

from . import (
    atomic,
    checkpoint,
    dedup as dedup_engine,
    model,
    plan as plan_engine,
    review as review_engine,
)
from .errors import TaskError
from .transports.fixture import FixtureWriteTransport
from .transports.jira import JiraUnavailable
from .transports.jira_write import JiraWriteTransport

SKILL = "task-scheduler"
ACTOR = "task-scheduler"
ROLE = "scheduler"

MARKER_PREFIX = "Nabat-Draft-ID:"
ESTIMATE_PREFIX = "Nabat-Estimate:"
REMAINING_PREFIX = "Nabat-Remaining:"
DESCRIPTION_LIMIT = 30_000
STALE_WRITING_SECONDS = 600
SEARCH_LIMIT = 50
SPRINT_ROOT = "01_Sprints"
OVERVIEW_FILE = "00_Sprint_Overview.md"

GATE = "gated"
BLOCKED = "blocked"
READY = "ready"

# ── Configuration and identity ──────────────────────────────────────────────


@dataclass(frozen=True)
class WriterConfig:
    project_keys: tuple[str, ...] = ()
    service_username: str | None = None
    board_id: str | None = None
    cancel_status: str | None = None
    jira_logins: Mapping[str, str] = field(default_factory=dict)

    @property
    def project(self) -> str | None:
        return self.project_keys[0] if len(self.project_keys) == 1 else None


@dataclass(frozen=True)
class SprintContext:
    name: str
    number: int | None
    status: str | None
    method: str | None
    jira_sprint_id: str | None
    migration_status: str | None


def load_config(vault: Path, config_path: str | Path | None = None) -> WriterConfig:
    """Read only the Jira block and the Jira logins; absent means unconfigured."""
    from . import capacity as capacity_engine

    path = capacity_engine.resolve_config_path(Path(vault), config_path)
    raw: dict[str, Any] = {}
    if path is not None:
        try:
            loaded = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            loaded = {}
        if isinstance(loaded, Mapping):
            raw = dict(loaded)

    jira = raw.get("jira") if isinstance(raw.get("jira"), Mapping) else {}
    keys_value = jira.get("project_keys")
    if isinstance(keys_value, str):
        keys = tuple(part.strip() for part in keys_value.split(",") if part.strip())
    elif isinstance(keys_value, (list, tuple)):
        keys = tuple(str(part).strip() for part in keys_value if str(part).strip())
    else:
        keys = ()

    def _text(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        value = value.strip()
        return value or None

    return WriterConfig(
        project_keys=keys,
        service_username=_text(jira.get("service_username")),
        board_id=_text(jira.get("board_id") or jira.get("board")),
        cancel_status=_text(jira.get("cancel_status")),
        jira_logins=_team_logins(Path(vault)),
    )


def _team_logins(vault: Path) -> dict[str, str]:
    path = Path(vault) / "00_Agent_System/team-mapping.yaml"
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(raw, Mapping) or not isinstance(raw.get("developers"), list):
        return {}
    logins: dict[str, str] = {}
    for entry in raw["developers"]:
        if not isinstance(entry, Mapping):
            continue
        username = str(entry.get("mattermost_username") or "").strip().lower()
        login = str(entry.get("jira_username") or "").strip()
        if username and login:
            logins[username] = login
    return logins


def transport_for(env: Mapping[str, str] | None = None) -> Any:
    """Select the fixture transport in tests, the MCP write transport otherwise."""
    import os

    source = env if env is not None else os.environ
    fixture = source.get("TASK_JIRA_FIXTURE")
    if fixture:
        return FixtureWriteTransport(fixture)
    return JiraWriteTransport()


def sprint_context(vault: Path, sprint: str) -> SprintContext:
    """Resolve a sprint by folder name or number, refusing a missing registry."""
    from .commands import draft as draft_commands

    wanted = str(sprint or "").strip()
    sprints = draft_commands._registry_sprints(Path(vault))
    if sprints is None:
        raise WriterError(
            "the sprint registry does not exist; the writer needs a registered sprint",
            code="UNKNOWN_SPRINT",
            details={"sprint": wanted, "reason": "registry_missing"},
        )
    match: Mapping[str, Any] | None = None
    for entry in sprints:
        if str(entry.get("name") or "") == wanted:
            match = entry
            break
        number = entry.get("number")
        if wanted.isdigit() and isinstance(number, int) and number == int(wanted):
            match = entry
            break
    if match is None:
        raise WriterError(
            f"sprint {wanted!r} is not in the registry",
            code="UNKNOWN_SPRINT",
            details={
                "sprint": wanted,
                "candidates": [str(entry.get("name")) for entry in sprints if entry.get("name")],
            },
        )

    migration = match.get("jira_migration")
    migration_status = None
    if isinstance(migration, Mapping):
        migration_status = _text(migration.get("status"))
    elif isinstance(migration, str):
        migration_status = migration
    pending = match.get("pending_jira_migration")
    if pending and migration_status is None:
        migration_status = "pending"

    return SprintContext(
        name=str(match.get("name") or wanted),
        number=match.get("number") if isinstance(match.get("number"), int) else None,
        status=_text(match.get("status")),
        method=(_text(match.get("method")) or "").lower() or None,
        jira_sprint_id=_text(match.get("jira_sprint_id")),
        migration_status=migration_status,
    )


class WriterError(TaskError):
    """A handled writer refusal that the command may relay as an envelope."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = str(message)
        self.code = code
        self.details = dict(details or {})


# ── Canonical description ───────────────────────────────────────────────────


def render_hours(value: Any) -> str:
    """``6`` → ``6h``; ``4.5`` → ``4.5h`` (never ``4.50``)."""
    number = float(value)
    if number.is_integer():
        return f"{int(number)}h"
    return f"{number:.1f}".rstrip("0").rstrip(".") + "h"


def managed_block(task: Mapping[str, Any]) -> str:
    """The fixed order D13 defines; integers and halves only."""
    criteria = [
        str(item).strip()
        for item in task.get("acceptance_criteria") or []
        if isinstance(item, (str, int, float)) and str(item).strip()
    ]
    hours = render_hours(task.get("hours_needed"))
    lines = [
        f"{MARKER_PREFIX} {task.get('id')}",
        f"{ESTIMATE_PREFIX} {hours}",
        f"{REMAINING_PREFIX} {hours}",
        "",
        "## Cause",
        str(task.get("cause") or "").strip(),
        "",
        "## Proposed Solution",
        str(task.get("proposed_solution") or "").strip(),
        "",
        "## Acceptance Criteria",
    ]
    lines.extend(f"- {criterion}" for criterion in criteria)
    return "\n".join(lines)


def _plain_text(value: Any) -> str:
    """Flatten a Jira description (HTML or plain text) to comparable lines."""
    if value is None:
        return ""
    if isinstance(value, Mapping):
        return _adf_text(value)
    if isinstance(value, (list, tuple)):
        return "\n".join(_plain_text(item) for item in value)
    text = str(value)
    if "<" not in text and "&" not in text:
        return text
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|li|h[1-6])>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "- ", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return text


def _adf_text(node: Mapping[str, Any]) -> str:
    kind = node.get("type")
    if kind == "text":
        return str(node.get("text") or "")
    if kind == "hardBreak":
        return "\n"
    children = node.get("content")
    separator = "\n" if kind in ("paragraph", "heading", "listItem", "doc") else ""
    if isinstance(children, list):
        return separator.join(_adf_text(child) for child in children if isinstance(child, Mapping))
    return ""


def marker_of(description: Any) -> str | None:
    text = _plain_text(description)
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(MARKER_PREFIX):
            value = stripped[len(MARKER_PREFIX) :].strip()
            if value:
                return value
    return None


def marker_line(task_id: str) -> str:
    return f"{MARKER_PREFIX} {task_id}"


def block_present(description: Any, task: Mapping[str, Any]) -> bool:
    text = "\n".join(line.rstrip() for line in _plain_text(description).splitlines())
    expected = "\n".join(line.rstrip() for line in managed_block(task).splitlines())
    return expected in text


def compose_description(task: Mapping[str, Any], existing: Any = None) -> str:
    """Whole managed block on create; appended/replaced from the marker on update.

    Human text above an existing marker is preserved; everything from the
    marker to EOF is replaced.
    """
    block = managed_block(task)
    text = _plain_text(existing)
    if not text.strip():
        return block
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.strip().startswith(MARKER_PREFIX):
            above = "\n".join(lines[:index]).rstrip()
            return (above + "\n\n" + block) if above else block
    return text.rstrip() + "\n\n" + block


def description_fits(description: str) -> bool:
    return len(description) <= DESCRIPTION_LIMIT


# ── Preflight ───────────────────────────────────────────────────────────────


@dataclass
class Work:
    ok: bool
    status: str
    action: str | None = None
    reason: str | None = None
    project: str | None = None
    summary: str | None = None
    assignee: str | None = None
    reporter: str | None = None
    reporter_source: str | None = None
    key: str | None = None
    description: str | None = None
    attach: bool = False

    @property
    def blocked(self) -> bool:
        return self.status == BLOCKED


def _refusal(status: str, reason: str) -> Work:
    return Work(ok=False, status=status, reason=reason)


def _valid_hours(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    number = float(value)
    if number <= 0:
        return False
    return abs(round(number * 2) - number * 2) <= 1e-9


def _valid_login(login: str | None) -> bool:
    if not login or not str(login).strip():
        return False
    value = str(login).strip()
    return not bool(re.search(r"\s", value)) and "<" not in value and ">" not in value


def _batch_for_task(
    record: Mapping[str, Any] | None, task_id: str
) -> Mapping[str, Any] | None:
    if not isinstance(record, Mapping):
        return None
    for batch in record.get("batches") or []:
        if not isinstance(batch, Mapping):
            continue
        identifiers = {
            str(item.get("id"))
            for item in batch.get("tasks") or []
            if isinstance(item, Mapping)
        }
        if task_id in identifiers and batch.get("decision") == "accepted":
            return batch
    return None


def verify_consent(
    metadata: Mapping[str, Any],
    task: Mapping[str, Any],
    record: Mapping[str, Any] | None,
) -> str | None:
    """Recompute the accepted batch bundle; return a refusal code or ``None``."""
    if task.get("manager_consent") != "approved":
        return "consent_missing"
    batch = _batch_for_task(record, str(task.get("id")))
    if batch is None:
        return "consent_missing"
    bundle = review_engine.internal_bundle(batch)
    live_ids = {
        str(item.get("id"))
        for item in batch.get("tasks") or []
        if isinstance(item, Mapping)
        and item.get("decision") not in ("cancelled", "expired")
    }
    tasks = [
        item
        for item in metadata.get("tasks") or []
        if isinstance(item, Mapping)
        and str(item.get("id")) in live_ids
        and item.get("state") != "cancelled"
    ]
    try:
        plan_engine.verify_bundle(metadata, bundle, tasks)
    except plan_engine.PlanError:
        return "consent_stale"
    return None


def preflight(
    *,
    sprint: SprintContext,
    config: WriterConfig,
    metadata: Mapping[str, Any],
    task: Mapping[str, Any],
    record: Mapping[str, Any] | None,
) -> Work:
    """Every rule that can refuse a write before the first Jira call."""
    jira = task.get("jira") if isinstance(task.get("jira"), Mapping) else {}
    key = _text(jira.get("key"))
    status = _text(jira.get("write_status")) or "pending"
    pending_action = _text(jira.get("pending_action"))
    resolution = _text(task.get("dedup_resolution"))

    if task.get("state") != "approved":
        return _refusal(BLOCKED, "not_approved")

    # ── Sprint preflight ────────────────────────────────────────────────────
    if sprint.number is None:
        return _refusal(GATE, "sprint_unregistered")
    if sprint.method != "scrum":
        return _refusal(GATE, "sprint_not_scrum")
    if sprint.status != "active":
        return _refusal(GATE, "sprint_not_active")
    if sprint.migration_status in ("pending", "failed"):
        return _refusal(GATE, "sprint_migration")
    if not sprint.jira_sprint_id:
        return _refusal(GATE, "sprint_id_missing")

    # ── Consent and dedup ───────────────────────────────────────────────────
    if resolution == "cancel":
        return _refusal(BLOCKED, "dedup_cancel")
    consent = verify_consent(metadata, task, record)
    if consent is not None:
        return _refusal(BLOCKED, consent)
    if not dedup_engine.settled(task):
        return _refusal(BLOCKED, "dedup_unresolved")
    if resolution == "update_existing" and not (
        _text(task.get("dedup_resolution_key")) or key
    ):
        return _refusal(BLOCKED, "needs_clarification")

    # ── Project and action ──────────────────────────────────────────────────
    if len(config.project_keys) != 1 or not config.project:
        return _refusal(BLOCKED, "multi_project")
    project = config.project

    if status == "written" and pending_action is None:
        return _refusal(BLOCKED, "already_written")
    if status not in ("pending", "failed", "partial", "gated", "blocked", "verification_pending"):
        return _refusal(BLOCKED, "write_status")

    if resolution == "update_existing":
        action = "update"
        target_key = _text(task.get("dedup_resolution_key")) or key
        if not target_key:
            return _refusal(BLOCKED, "needs_clarification")
    elif pending_action == "attach" and key:
        action, target_key = "attach", key
    elif pending_action == "verify" and key:
        action, target_key = "verify", key
    elif key:
        action, target_key = "adopt", key
    else:
        action, target_key = "create", None

    if action == "create" and key:
        return _refusal(BLOCKED, "key_unexpected")
    if action in ("update", "attach", "verify", "adopt") and not target_key:
        return _refusal(BLOCKED, "key_missing")

    # ── Content and identity ────────────────────────────────────────────────
    title = str(task.get("title") or "").strip()
    if not 1 <= len(title) <= model.MAX_TITLE_LENGTH:
        return _refusal(BLOCKED, "invalid_title")
    if not _valid_hours(task.get("hours_needed")):
        return _refusal(BLOCKED, "invalid_hours")

    assignee_login = config.jira_logins.get(str(task.get("assignee") or "").lower())
    if not _valid_login(assignee_login):
        return _refusal(BLOCKED, "unknown_assignee")

    reporter = None
    reporter_source = None
    if action == "create":
        reporter = config.jira_logins.get(str(task.get("creator") or "").lower())
        reporter_source = "creator" if reporter else None
        if not _valid_login(reporter):
            reporter = config.service_username
            reporter_source = "service" if reporter else None
        if not _valid_login(reporter):
            return _refusal(BLOCKED, "reporter_missing")

    description = managed_block(task)
    if not description_fits(description):
        return _refusal(BLOCKED, "content_too_large")

    return Work(
        ok=True,
        status=READY,
        action=action,
        project=project,
        summary=title,
        assignee=assignee_login,
        reporter=reporter,
        reporter_source=reporter_source,
        key=target_key,
        description=description,
        attach=action in ("create", "adopt", "attach", "update"),
    )


# ── Jira document helpers ───────────────────────────────────────────────────


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _fields(issue: Mapping[str, Any]) -> Mapping[str, Any]:
    fields = issue.get("fields")
    return fields if isinstance(fields, Mapping) else {}


def issue_key(issue: Mapping[str, Any]) -> str | None:
    return _text(issue.get("key"))


def issue_summary(issue: Mapping[str, Any]) -> str | None:
    return _text(_fields(issue).get("summary"))


def issue_description(issue: Mapping[str, Any]) -> Any:
    return _fields(issue).get("description")


def issue_project(issue: Mapping[str, Any]) -> str | None:
    project = _fields(issue).get("project")
    if isinstance(project, Mapping):
        return _text(project.get("key"))
    key = issue_key(issue)
    return key.split("-", 1)[0] if key and "-" in key else None


def _login(value: Any) -> str | None:
    if isinstance(value, Mapping):
        for name in ("name", "accountId", "emailAddress", "displayName"):
            found = _text(value.get(name))
            if found:
                return found
        return None
    return _text(value)


def issue_assignee(issue: Mapping[str, Any]) -> str | None:
    return _login(_fields(issue).get("assignee"))


def issue_reporter(issue: Mapping[str, Any]) -> str | None:
    return _login(_fields(issue).get("reporter"))


def issue_sprint_id(issue: Mapping[str, Any]) -> str | None:
    sprint = _fields(issue).get("sprint")
    if isinstance(sprint, Mapping):
        return _text(sprint.get("id"))
    if isinstance(sprint, (list, tuple)) and sprint:
        return issue_sprint_id({"fields": {"sprint": sprint[-1]}})
    return _text(sprint)


def _same_login(actual: str | None, expected: str | None) -> bool:
    if actual is None or expected is None:
        return actual == expected
    left = actual.strip().lower()
    right = expected.strip().lower()
    return left == right or left.split("@")[0] == right.split("@")[0]


def _checked(document: Any, tool: str) -> Mapping[str, Any]:
    """Reject a structured-looking result that still carries a failure."""
    if not isinstance(document, Mapping):
        raise JiraUnavailable(f"{tool} returned an unstructured result")
    if document.get("isError"):
        raise JiraUnavailable(f"{tool} reported isError")
    if document.get("operations_failed") not in (None, [], {}):
        raise JiraUnavailable(f"{tool} reported operations_failed")
    if document.get("error") not in (None, "", {}):
        raise JiraUnavailable(f"{tool} returned an error")
    return document


def marker_jql(project: str, task_id: str) -> str:
    return f'project = {project} AND text ~ "Nabat-Draft-ID: {task_id}"'


def description_jql(project: str, task_id: str) -> str:
    return f'project = {project} AND description ~ "Nabat-Draft-ID: {task_id}"'


def _search_all(transport: Any, jql: str) -> list[Mapping[str, Any]]:
    """One paged, structured search; an incomplete page is not "no match"."""
    page = transport.search(jql, limit=SEARCH_LIMIT)
    page = _checked(page, "jira_search")
    issues = page.get("issues")
    if not isinstance(issues, list) or not all(isinstance(item, Mapping) for item in issues):
        raise JiraUnavailable("jira_search returned an unstructured issue list")
    collected = list(issues)
    total = page.get("total")
    total = int(total) if isinstance(total, int) else len(collected)
    start = int(page.get("start_at") or 0)
    while len(collected) < total:
        if not hasattr(transport, "search_page"):
            raise JiraUnavailable("jira_search returned an incomplete page")
        start = start + len(collected) if start == 0 else start + SEARCH_LIMIT
        more = transport.search_page(jql, SEARCH_LIMIT, start)
        more = _checked(more, "jira_search")
        values = more.get("issues")
        if not isinstance(values, list) or not values:
            raise JiraUnavailable("jira_search paging stalled before the total")
        collected.extend(item for item in values if isinstance(item, Mapping))
    return collected


def find_marker(
    transport: Any, project: str, task_id: str
) -> tuple[Mapping[str, Any] | None, str | None]:
    """Zero/one exact marker; a refusal code on conflict or unavailability."""
    for jql in (marker_jql(project, task_id), description_jql(project, task_id)):
        candidates = _search_all(transport, jql)
        exact: dict[str, Mapping[str, Any]] = {}
        for candidate in candidates:
            key = issue_key(candidate)
            if not key:
                raise JiraUnavailable("jira_search returned an issue without a key")
            full = _checked(transport.get_issue(key), "jira_get_issue")
            if marker_of(issue_description(full)) == task_id:
                exact[str(key)] = full
        if exact:
            if len(exact) > 1:
                return None, "conflict"
            issue = next(iter(exact.values()))
            if issue_project(issue) not in (None, project):
                return None, "conflict"
            return issue, None
        if candidates:
            # The text search saw the project but no exact marker: no fallback
            # is needed, and inventing one would be a second search.
            return None, None
    return None, None


# ── Results and state ───────────────────────────────────────────────────────


@dataclass
class TaskResult:
    task_id: str
    developer: str
    action: str | None
    status: str
    write_status: str | None = None
    gate_reason: str | None = None
    jira_key: str | None = None
    sprint_id: str | None = None
    created: bool = False
    attached: bool = False
    adopted: bool = False
    verified: bool = False
    planned_calls: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_data(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "developer": self.developer,
            "action": self.action,
            "status": self.status,
            "write_status": self.write_status,
            "gate_reason": self.gate_reason,
            "jira_key": self.jira_key,
            "sprint_id": self.sprint_id,
            "created": self.created,
            "attached": self.attached,
            "adopted": self.adopted,
            "verified": self.verified,
            "planned_calls": list(self.planned_calls),
            "warnings": list(self.warnings),
        }


def _jira(task: dict[str, Any]) -> dict[str, Any]:
    jira = task.get("jira")
    if not isinstance(jira, dict):
        jira = {}
        task["jira"] = jira
    return jira


def _audit(
    metadata: dict[str, Any],
    *,
    action: str,
    task_id: str,
    payload: Mapping[str, Any],
) -> None:
    """An enum-only audit detail: no title, description, or provider text."""
    entries = metadata.get("audit")
    if not isinstance(entries, list):
        entries = []
        metadata["audit"] = entries
    detail = " ".join(
        f"{name}={_enum(value)}" for name, value in payload.items() if value is not None
    )
    entries.append(
        {
            "seq": len(entries) + 1,
            "at": model.now_iso(),
            "by": ACTOR,
            "role": ROLE,
            "action": action,
            "task_id": task_id,
            "detail": detail or "none",
        }
    )


def _enum(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _payload(task: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    jira = task.get("jira") if isinstance(task.get("jira"), Mapping) else {}
    base = {
        "task_id": task.get("id"),
        "origin": task.get("origin"),
        "phase": task.get("phase"),
        "write_mode": extra.pop("write_mode", None),
        "jira_key": jira.get("key"),
        "sprint_id": jira.get("sprint_id"),
        "created": extra.pop("created", None),
        "late": extra.pop("late", None),
        "attempt": jira.get("attempts"),
        "error_class": extra.pop("error_class", None),
        "gate_reason": extra.pop("gate_reason", None),
        "latency_ms": extra.pop("latency_ms", None),
        "attached": extra.pop("attached", None),
    }
    base.update(extra)
    return base


def writing_stale(task: Mapping[str, Any], *, now: datetime | None = None) -> bool:
    """A ``writing`` older than ten minutes may be reset and retried."""
    if task.get("state") != "writing":
        return False
    timestamp = _text(task.get("updated_at"))
    if not timestamp:
        return False
    try:
        moment = datetime.fromisoformat(timestamp)
    except ValueError:
        return False
    current = now or datetime.now(moment.tzinfo)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=current.tzinfo)
    return (current - moment).total_seconds() > STALE_WRITING_SECONDS


def reset_stale_writing(task: dict[str, Any], *, now: datetime | None = None) -> bool:
    """A ``writing`` older than ten minutes returns to ``approved``."""
    if not writing_stale(task, now=now):
        return False
    task["state"] = "approved"
    jira = _jira(task)
    if jira.get("write_status") == "writing":
        jira["write_status"] = "pending"
    task["updated_at"] = model.now_iso()
    task["updated_by"] = ACTOR
    return True


def _apply_refusal(task: dict[str, Any], work: Work) -> None:
    jira = _jira(task)
    previous = _text(jira.get("pending_action"))
    jira["write_status"] = work.status
    jira["gate_reason"] = work.reason
    jira["last_error"] = work.reason
    jira["attempts"] = int(jira.get("attempts") or 0) + 1
    if previous is None:
        jira["pending_action"] = None


def _apply_partial_attach(task: dict[str, Any], key: str) -> None:
    jira = _jira(task)
    jira["key"] = key
    jira["write_status"] = "partial"
    jira["pending_action"] = "attach"
    jira["gate_reason"] = None
    jira["last_error"] = "attach_failed"
    jira["attempts"] = int(jira.get("attempts") or 0) + 1
    task["state"] = "approved"
    task["updated_at"] = model.now_iso()
    task["updated_by"] = ACTOR


def _apply_verification_pending(task: dict[str, Any], key: str) -> None:
    jira = _jira(task)
    jira["key"] = key
    jira["write_status"] = "verification_pending"
    jira["pending_action"] = "verify"
    jira["gate_reason"] = None
    jira["last_error"] = "read_back_unavailable"
    jira["attempts"] = int(jira.get("attempts") or 0) + 1
    task["state"] = "approved"
    task["updated_at"] = model.now_iso()
    task["updated_by"] = ACTOR


def _apply_written(
    task: dict[str, Any],
    *,
    key: str,
    sprint_id: str,
    work: Work,
) -> None:
    jira = _jira(task)
    jira["key"] = key
    jira["sprint_id"] = sprint_id
    jira["write_status"] = "written"
    jira["pending_action"] = None
    jira["gate_reason"] = None
    jira["last_error"] = None
    jira["written_at"] = model.now_iso()
    jira["attempts"] = int(jira.get("attempts") or 0) + 1
    if work.reporter:
        jira["reporter"] = work.reporter
        jira["reporter_source"] = work.reporter_source
    jira.setdefault("overview_sync", "pending")
    jira.setdefault("vault_sync", "pending")
    task["state"] = "written"
    task["updated_at"] = model.now_iso()
    task["updated_by"] = ACTOR


# ── Sprint existence and attachment ─────────────────────────────────────────


def _sprint_state(transport: Any, config: WriterConfig, sprint_id: str) -> tuple[str, str | None]:
    """``("present"|"missing"|"closed"|"unverified", reason)``."""
    if not config.board_id:
        return "unverified", "sprint_unverified"
    try:
        sprints = transport.list_sprints(config.board_id)
    except JiraUnavailable:
        return "unverified", "sprint_unverified"
    for sprint in sprints:
        if str(sprint.get("id")) != str(sprint_id):
            continue
        state = str(sprint.get("state") or "").lower()
        if state in ("closed", "completed"):
            return "closed", "sprint_closed"
        return "present", None
    return "missing", "sprint_missing"


def _attach(
    transport: Any,
    *,
    key: str,
    sprint_id: str,
) -> str | None:
    """Attach one issue; return a gate code, ``None`` on success, ``"failed"``."""
    try:
        current = _checked(transport.get_issue(key), "jira_get_issue")
    except JiraUnavailable:
        return "failed"
    existing = issue_sprint_id(current)
    if existing == str(sprint_id):
        return "already"
    if existing:
        return "wrong_sprint"
    try:
        transport.add_to_sprint(str(sprint_id), key)
    except JiraUnavailable:
        return "failed"
    return None


# ── Read-back ───────────────────────────────────────────────────────────────


def _verify(
    transport: Any,
    *,
    key: str,
    work: Work,
    task: Mapping[str, Any],
    created: bool,
) -> tuple[Mapping[str, Any] | None, list[str], str | None]:
    """Return ``(issue, mismatched_fields, refusal)`` after one read-back."""
    try:
        issue = _checked(transport.get_issue(key), "jira_get_issue")
    except JiraUnavailable:
        return None, [], "unavailable"
    if issue_key(issue) != key:
        return issue, ["key"], "conflict"

    mismatched: list[str] = []
    if issue_summary(issue) != work.summary:
        mismatched.append("summary")
    if not _same_login(issue_assignee(issue), work.assignee):
        mismatched.append("assignee")
    if created and work.reporter and not _same_login(issue_reporter(issue), work.reporter):
        mismatched.append("reporter")
    if marker_of(issue_description(issue)) != str(task.get("id")):
        mismatched.append("marker")
    expected = compose_description(task, issue_description(issue))
    if not block_present(issue_description(issue), task):
        mismatched.append("description")
    elif created and _plain_text(issue_description(issue)).strip() != expected.strip():
        mismatched.append("description")
    return issue, mismatched, None


def _correct(
    transport: Any,
    *,
    key: str,
    fields: Sequence[str],
    work: Work,
    task: Mapping[str, Any],
) -> list[str]:
    """Correct only the named fields; return the fields that stayed wrong."""
    payload: dict[str, Any] = {}
    uncorrectable: list[str] = []
    if "reporter" in fields:
        # Reporter is a create-only field; it is never corrected in place.
        uncorrectable.append("reporter")
    if "summary" in fields:
        payload["summary"] = work.summary
    if "assignee" in fields:
        payload["assignee"] = {"name": work.assignee}
    if "marker" in fields or "description" in fields:
        try:
            existing = _checked(transport.get_issue(key), "jira_get_issue")
        except JiraUnavailable:
            existing = {}
        payload["description"] = compose_description(task, issue_description(existing))
    if not payload:
        return uncorrectable
    try:
        transport.update_issue(key, payload)
    except JiraUnavailable:
        return list(fields)
    return uncorrectable


# ── Overview row ────────────────────────────────────────────────────────────


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def _split_row(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def update_overview(
    vault: Path,
    *,
    sprint_name: str,
    task: Mapping[str, Any],
    key: str,
) -> None:
    """Fill the ``Key`` cell of the matching/carried row, or append an ad-hoc row."""
    path = Path(vault) / SPRINT_ROOT / sprint_name / OVERVIEW_FILE
    title = _cell(task.get("title"))
    assignee = _cell(task.get("assignee"))
    hours = render_hours(task.get("hours_needed"))
    values = {
        "key": key,
        "title": title,
        "assignee": assignee,
        "hours": hours,
        "status": "To Do",
    }

    if not path.is_file():
        atomic.atomic_write_text(
            path,
            "\n".join(
                [
                    f"# {sprint_name}",
                    "",
                    "## Tasks",
                    "",
                    "| # | Key | Title | Assignee | Hours | Status |",
                    "|---|-----|-------|----------|-------|--------|",
                    f"| 1 | {key} | {title} | {assignee} | {hours} | To Do |",
                    "",
                ]
            ),
        )
        return

    lines = path.read_text(encoding="utf-8").splitlines()
    header_index = None
    header: list[str] = []
    for index, line in enumerate(lines):
        if not line.strip().startswith("|"):
            continue
        cells = _split_row(line)
        lowered = [cell.lower() for cell in cells]
        if "key" in lowered and "status" in lowered:
            header_index = index
            header = cells
            break
    if header_index is None:
        lines.extend(
            [
                "",
                "## Tasks",
                "",
                "| # | Key | Title | Assignee | Hours | Status |",
                "|---|-----|-------|----------|-------|--------|",
                f"| 1 | {key} | {title} | {assignee} | {hours} | To Do |",
                "",
            ]
        )
        atomic.atomic_write_text(path, "\n".join(lines))
        return

    lowered = [cell.lower() for cell in header]
    index_of = {name: position for position, name in enumerate(lowered)}
    cursor = header_index + 1
    if cursor < len(lines) and re.fullmatch(r"[|\-: ]+", lines[cursor].strip()):
        cursor += 1
    end = cursor
    while end < len(lines) and lines[end].strip().startswith("|"):
        end += 1

    carried = task.get("origin") == "carried" or bool(
        isinstance(task.get("carry"), Mapping) and task["carry"].get("from_sprint")
    )
    replaced = False
    for row_index in range(cursor, end):
        cells = _split_row(lines[row_index])
        key_cell = cells[index_of["key"]] if len(cells) > index_of["key"] else ""
        title_cell = (
            cells[index_of["title"]] if "title" in index_of and len(cells) > index_of["title"] else ""
        )
        same_key = key_cell and key_cell == key
        carried_match = carried and not key_cell and title_cell == title
        if not (same_key or carried_match):
            continue
        width = max(len(cells), len(header))
        cells = cells + [""] * (width - len(cells))
        for name, value in values.items():
            if name in index_of:
                cells[index_of[name]] = value
        lines[row_index] = "| " + " | ".join(cells[: len(header)]) + " |"
        replaced = True
        break

    if not replaced:
        count = sum(
            1
            for row_index in range(cursor, end)
            if _split_row(lines[row_index])
        )
        number = str(count + 1)
        row = [""] * len(header)
        if "#" in index_of:
            row[index_of["#"]] = number
        for name, value in values.items():
            if name in index_of:
                row[index_of[name]] = value
        lines.insert(end, "| " + " | ".join(row) + " |")

    atomic.atomic_write_text(path, "\n".join(lines))


# ── The write ───────────────────────────────────────────────────────────────


def write_task(
    *,
    vault: Path,
    sprint: SprintContext,
    config: WriterConfig,
    metadata: dict[str, Any],
    task: dict[str, Any],
    record: Mapping[str, Any] | None,
    transport: Any,
    dry_run: bool,
    late: bool = False,
    persist: Callable[[], None] | None = None,
) -> TaskResult:
    """Write one task exactly once, or explain why not."""
    task_id = str(task.get("id"))
    developer = str(metadata.get("developer") or "")

    if reset_stale_writing(task):
        _audit(
            metadata,
            action="jira.write.recovered",
            task_id=task_id,
            payload=_payload(task, write_mode="recover", gate_reason="stale_writing"),
        )
        if persist is not None:
            persist()

    work = preflight(
        sprint=sprint,
        config=config,
        metadata=metadata,
        task=task,
        record=record,
    )
    if not work.ok:
        result = TaskResult(
            task_id=task_id,
            developer=developer,
            action=None,
            status=work.status,
            gate_reason=work.reason,
        )
        if not dry_run:
            _apply_refusal(task, work)
            _audit(
                metadata,
                action="jira.write.gated" if work.status == GATE else "jira.write.blocked",
                task_id=task_id,
                payload=_payload(
                    task,
                    write_mode="write",
                    gate_reason=work.reason,
                    late=late,
                ),
            )
            if persist is not None:
                persist()
        return result

    if dry_run:
        return _dry_run(
            transport=transport,
            config=config,
            sprint=sprint,
            task=task,
            work=work,
            developer=developer,
            late=late,
        )

    if work.action in ("update", "adopt", "attach", "verify") and work.key:
        if _key_collision(vault, sprint.name, str(work.key), task_id):
            return _finish_gate(
                metadata, task, work, "hard_collision", str(work.key), persist, late
            )

    _audit(
        metadata,
        action="jira.write.started",
        task_id=task_id,
        payload=_payload(
            task,
            write_mode=work.action,
            created=work.action == "create",
            late=late,
        ),
    )
    if persist is not None:
        persist()

    created = False
    adopted = False
    key = work.key

    # 0. The target Jira sprint must exist before the first write. An orphan
    #    issue is worse than a gated task, so this check precedes the create.
    if work.attach:
        state, reason = _sprint_state(transport, config, str(sprint.jira_sprint_id))
        if state != "present":
            return _finish_gate(
                metadata, task, work, reason or "sprint_unverified", "-", persist, late
            )

    # 1. Resolve the key: marker search before a create, never a blind retry.
    if work.action in ("create", "adopt"):
        try:
            existing, refusal = find_marker(transport, str(work.project), task_id)
        except JiraUnavailable:
            return _finish_gate(
                metadata, task, work, "search_unavailable", "-", persist, late
            )
        if refusal is not None:
            return _finish_gate(metadata, task, work, refusal, "-", persist, late)
        if existing is not None:
            key = issue_key(existing)
            adopted = True
            if not key:
                return _finish_gate(
                    metadata, task, work, "conflict", "-", persist, late
                )
            collision = _key_collision(vault, sprint.name, key, task_id)
            if collision:
                return _finish_gate(
                    metadata, task, work, "hard_collision", "-", persist, late
                )
            jira = _jira(task)
            jira["key"] = key
            jira["write_status"] = "writing"
            jira["attempts"] = int(jira.get("attempts") or 0) + 1
            task["state"] = "writing"
            if persist is not None:
                persist()
            try:
                transport.update_issue(
                    key,
                    {
                        "summary": work.summary,
                        "description": compose_description(
                            task, issue_description(existing)
                        ),
                    },
                )
            except JiraUnavailable:
                return _finish_failed(
                    metadata, task, work, key, "update_failed", persist, late
                )
        elif work.action == "adopt":
            # A key without a marker is an update target, never a new issue.
            collision = _key_collision(vault, sprint.name, str(key), task_id)
            if collision:
                return _finish_gate(
                    metadata, task, work, "hard_collision", "-", persist, late
                )
            if not _update_existing(transport, task, work, key):
                return _finish_failed(
                    metadata, task, work, key, "update_failed", persist, late
                )
        else:
            created = True
            try:
                document = _checked(
                    transport.create_issue(
                        project_key=str(work.project),
                        summary=work.summary,
                        description=work.description or managed_block(task),
                        assignee=str(work.assignee),
                        reporter=work.reporter,
                    ),
                    "jira_create_issue",
                )
            except JiraUnavailable:
                return _finish_failed(
                    metadata, task, work, None, "create_failed", persist, late
                )
            key = issue_key(document)
            if not key:
                return _finish_failed(
                    metadata, task, work, None, "create_no_key", persist, late
                )
            jira = _jira(task)
            jira["key"] = key
            jira["write_status"] = "writing"
            jira["attempts"] = int(jira.get("attempts") or 0) + 1
            task["state"] = "writing"
            # The key is recorded before the attach call so a crash cannot
            # produce a second issue.
            if persist is not None:
                persist()

    if work.action == "update":
        if not _update_existing(transport, task, work, str(key)):
            return _finish_failed(
                metadata, task, work, key, "update_failed", persist, late
            )

    # 2. Attach only to the target sprint; the sprint already exists.
    attached = False
    if work.attach:
        outcome = _attach(
            transport, key=str(key), sprint_id=str(sprint.jira_sprint_id)
        )
        if outcome == "wrong_sprint":
            if created or adopted:
                _apply_partial_attach(task, str(key))
            try:
                current = _checked(transport.get_issue(str(key)), "jira_get_issue")
                _jira(task)["sprint_id"] = issue_sprint_id(current)
            except JiraUnavailable:
                pass
            return _finish_gate(
                metadata, task, work, "wrong_sprint", str(key), persist, late
            )
        if outcome == "failed":
            if created or adopted:
                _apply_partial_attach(task, str(key))
                _audit(
                    metadata,
                    action="jira.write.partial",
                    task_id=task_id,
                    payload=_payload(
                        task,
                        write_mode="attach",
                        jira_key=key,
                        created=created,
                        attached=False,
                        error_class="transient",
                        late=late,
                    ),
                )
                if persist is not None:
                    persist()
                return TaskResult(
                    task_id=task_id,
                    developer=developer,
                    action="create" if created else "adopt",
                    status="partial",
                    write_status="partial",
                    gate_reason=None,
                    jira_key=str(key),
                    created=created,
                    adopted=adopted,
                    warnings=["the issue was created but the sprint attach failed; retry attach only"],
                )
            return _finish_gate(
                metadata, task, work, "attach_failed", str(key), persist, late
            )
        attached = outcome is None

    # 3. Read back and correct only a mismatched field.
    issue, mismatched, refusal = _verify(
        transport, key=str(key), work=work, task=task, created=created
    )
    if refusal == "unavailable":
        _apply_verification_pending(task, str(key))
        _audit(
            metadata,
            action="jira.write.partial",
            task_id=task_id,
            payload=_payload(
                task,
                write_mode="verify",
                jira_key=key,
                created=created,
                attached=attached,
                error_class="transient",
                late=late,
            ),
        )
        if persist is not None:
            persist()
        return TaskResult(
            task_id=task_id,
            developer=developer,
            action=work.action,
            status="verification_pending",
            write_status="verification_pending",
            jira_key=str(key),
            created=created,
            adopted=adopted,
            attached=attached,
            warnings=["the Jira read-back was unavailable; verification is pending"],
        )
    if refusal == "conflict":
        return _finish_gate(metadata, task, work, "conflict", str(key), persist, late)

    if mismatched:
        remaining = _correct(
            transport, key=str(key), fields=mismatched, work=work, task=task
        )
        if remaining:
            jira = _jira(task)
            jira["key"] = str(key)
            jira["write_status"] = "partial"
            jira["pending_action"] = "verify"
            jira["last_error"] = "read_back_mismatch"
            jira["attempts"] = int(jira.get("attempts") or 0) + 1
            task["state"] = "approved"
            _audit(
                metadata,
                action="jira.write.partial",
                task_id=task_id,
                payload=_payload(
                    task,
                    write_mode="verify",
                    jira_key=key,
                    created=created,
                    attached=attached,
                    error_class="validation",
                    late=late,
                ),
            )
            if persist is not None:
                persist()
            return TaskResult(
                task_id=task_id,
                developer=developer,
                action=work.action,
                status="partial",
                write_status="partial",
                jira_key=str(key),
                created=created,
                adopted=adopted,
                attached=attached,
                warnings=[
                    "the read-back mismatched and could not be corrected: "
                    + ", ".join(remaining)
                ],
            )
        # A corrected field still needs one confirming read.
        issue, mismatched, refusal = _verify(
            transport, key=str(key), work=work, task=task, created=created
        )
        if refusal == "unavailable" or mismatched:
            _apply_verification_pending(task, str(key))
            if persist is not None:
                persist()
            return TaskResult(
                task_id=task_id,
                developer=developer,
                action=work.action,
                status="verification_pending",
                write_status="verification_pending",
                jira_key=str(key),
                created=created,
                adopted=adopted,
                attached=attached,
            )

    # 4. Success. Jira is the source of truth; the vault follows.
    _apply_written(
        task, key=str(key), sprint_id=str(sprint.jira_sprint_id), work=work
    )
    jira = _jira(task)
    jira["overview_sync"] = "done"
    jira["vault_sync"] = "done"
    _audit(
        metadata,
        action="jira.write.succeeded",
        task_id=task_id,
        payload=_payload(
            task,
            write_mode=work.action,
            jira_key=key,
            sprint_id=sprint.jira_sprint_id,
            created=created,
            attached=attached,
            late=late,
        ),
    )
    if persist is not None:
        persist()

    warnings: list[str] = []
    try:
        update_overview(vault, sprint_name=sprint.name, task=task, key=str(key))
    except OSError:
        jira["overview_sync"] = "pending"
        warnings.append("Jira succeeded but the sprint overview update failed")
        if persist is not None:
            persist()

    commit_warnings = checkpoint.checkpoint(
        vault,
        developer=developer,
        sprint=sprint.name,
        event="task written",
    )
    if any(
        marker in warning
        for warning in commit_warnings
        for marker in ("failed", "timed out")
    ):
        jira["vault_sync"] = "pending"
        warnings.extend(commit_warnings)
        if persist is not None:
            persist()

    return TaskResult(
        task_id=task_id,
        developer=developer,
        action=work.action,
        status="written",
        write_status="written",
        jira_key=str(key),
        sprint_id=str(sprint.jira_sprint_id),
        created=created,
        adopted=adopted,
        attached=attached or not work.attach,
        verified=True,
        warnings=warnings,
    )


def _key_collision(vault: Path, sprint_name: str, key: str, task_id: str) -> bool:
    try:
        references = dedup_engine.key_references(Path(vault), sprint_name)
    except Exception:
        return False
    for reference in references.get(key) or []:
        if str(reference.get("task_id")) != task_id:
            return True
    return False


def _update_existing(transport: Any, task: Mapping[str, Any], work: Work, key: str) -> bool:
    try:
        issue = _checked(transport.get_issue(key), "jira_get_issue")
    except JiraUnavailable:
        return False
    try:
        transport.update_issue(
            key,
            {
                "summary": work.summary,
                "description": compose_description(task, issue_description(issue)),
            },
        )
    except JiraUnavailable:
        return False
    return True


def _finish_gate(
    metadata: dict[str, Any],
    task: dict[str, Any],
    work: Work,
    reason: str,
    key: str,
    persist: Callable[[], None] | None,
    late: bool,
) -> TaskResult:
    jira = _jira(task)
    if key and key != "-":
        jira["key"] = key
    status = GATE if reason in (
        "search_unavailable",
        "sprint_missing",
        "sprint_closed",
        "sprint_unverified",
        "wrong_sprint",
        "attach_failed",
    ) else BLOCKED
    jira["write_status"] = status
    jira["gate_reason"] = reason
    jira["last_error"] = reason
    jira["attempts"] = int(jira.get("attempts") or 0) + 1
    _audit(
        metadata,
        action="jira.write.gated" if status == GATE else "jira.write.blocked",
        task_id=str(task.get("id")),
        payload=_payload(
            task,
            write_mode=work.action,
            jira_key=jira.get("key"),
            created=False,
            attached=False,
            gate_reason=reason,
            late=late,
        ),
    )
    if persist is not None:
        persist()
    return TaskResult(
        task_id=str(task.get("id")),
        developer=str(metadata.get("developer") or ""),
        action=work.action,
        status=status,
        write_status=status,
        gate_reason=reason,
        jira_key=_text(jira.get("key")),
    )


def _finish_failed(
    metadata: dict[str, Any],
    task: dict[str, Any],
    work: Work,
    key: str | None,
    error_class: str,
    persist: Callable[[], None] | None,
    late: bool,
) -> TaskResult:
    jira = _jira(task)
    if key:
        jira["key"] = key
    jira["write_status"] = "failed"
    jira["pending_action"] = work.action if work.action in ("create", "update", "attach") else None
    jira["gate_reason"] = None
    jira["last_error"] = error_class
    jira["attempts"] = int(jira.get("attempts") or 0) + 1
    task["state"] = "approved"
    _audit(
        metadata,
        action="jira.write.failed",
        task_id=str(task.get("id")),
        payload=_payload(
            task,
            write_mode=work.action,
            jira_key=jira.get("key"),
            error_class=error_class,
            late=late,
        ),
    )
    if persist is not None:
        persist()
    return TaskResult(
        task_id=str(task.get("id")),
        developer=str(metadata.get("developer") or ""),
        action=work.action,
        status="failed",
        write_status="failed",
        jira_key=_text(jira.get("key")),
        warnings=[f"the Jira {work.action} call failed; the task stays approved for a retry"],
    )


def _dry_run(
    *,
    transport: Any,
    config: WriterConfig,
    sprint: SprintContext,
    task: Mapping[str, Any],
    work: Work,
    developer: str,
    late: bool,
) -> TaskResult:
    """Reads, preflight, marker search, and the planned calls; writes nothing."""
    calls: list[dict[str, Any]] = []
    result = TaskResult(
        task_id=str(task.get("id")),
        developer=developer,
        action=work.action,
        status="dry_run",
        write_status=None,
        gate_reason=None,
        jira_key=work.key,
    )
    if work.action in ("create", "adopt"):
        try:
            existing, refusal = find_marker(transport, str(work.project), str(task.get("id")))
        except JiraUnavailable:
            result.status = GATE
            result.gate_reason = "search_unavailable"
            return result
        if refusal is not None:
            result.status = BLOCKED if refusal != "search_unavailable" else GATE
            result.gate_reason = refusal
            return result
        if existing is not None:
            result.adopted = True
            result.jira_key = issue_key(existing)
            calls.append({"call": "jira_update_issue", "issue_key": result.jira_key})
        elif work.action == "adopt":
            calls.append({"call": "jira_update_issue", "issue_key": work.key})
        else:
            calls.append(
                {
                    "call": "jira_create_issue",
                    "project_key": work.project,
                    "issue_type": "Task",
                    "summary": work.summary,
                    "assignee": work.assignee,
                    "reporter": work.reporter,
                    "reporter_source": work.reporter_source,
                    "description_chars": len(work.description or ""),
                }
            )
    elif work.action == "update":
        calls.append({"call": "jira_update_issue", "issue_key": work.key})

    if work.attach:
        state, reason = _sprint_state(transport, config, str(sprint.jira_sprint_id))
        if state != "present":
            result.status = GATE
            result.gate_reason = reason or "sprint_unverified"
            return result
        calls.append(
            {
                "call": "jira_add_issues_to_sprint",
                "sprint_id": sprint.jira_sprint_id,
                "issue_keys": [result.jira_key or "created-key"],
            }
        )
    calls.append({"call": "jira_get_issue", "issue_key": result.jira_key or "created-key"})
    result.planned_calls = calls
    result.verified = True
    return result


__all__ = (
    "ACTOR",
    "BLOCKED",
    "DESCRIPTION_LIMIT",
    "FixtureWriteTransport",
    "GATE",
    "MARKER_PREFIX",
    "READY",
    "SprintContext",
    "TaskResult",
    "Work",
    "WriterConfig",
    "WriterError",
    "block_present",
    "compose_description",
    "description_fits",
    "find_marker",
    "load_config",
    "managed_block",
    "marker_jql",
    "marker_of",
    "preflight",
    "render_hours",
    "reset_stale_writing",
    "sprint_context",
    "transport_for",
    "update_overview",
    "verify_consent",
    "write_task",
    "writing_stale",
)
