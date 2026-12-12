"""Fault proposals, manager consent, correction, and the manager-only ledger.

The ledger is ``02_Daily_Reports/team-metrics/fault-proposals.yaml``. It is
manager-only and append-only at the history level: a proposal, a decision, a
correction, and a retraction each add a history row and move ``current_state``
forward. History is never rewritten and the ledger is never pruned.

A fault is a repeated, developer-attributable pattern that survived normal
handling. Detection runs in the existing 12:00 daily report (no new cron) and
only proposes evidence:

* ``commitment_pattern`` — two or more consecutive sprints with a written
  sprint-plan task that ended not Done, and no carry proposal or accepted
  clarification for it.
* ``responsiveness_pattern`` — two or more sprints with a required workflow DM
  unanswered after its escalation.
* ``peer_pattern`` — two or more expired peer requests across two or more
  sprints. A decline is a valid choice and never counts.

Nothing is recorded without an explicit admin decision. Silence expires the
proposal. ``fault.proposed`` and ``fault.dismissed`` never enter the developer's
metrics log; ``fault.recorded``, ``fault.corrected``, and ``fault.retracted``
do. No fault content is ever posted to a team channel.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

import frontmatter
import yaml

from . import atomic, capacity, identity, language, locking, metrics, rbac, scheduler
from .transports import mattermost
from .errors import TaskError

SCHEMA_VERSION = 1
TEMPLATE_VERSION = 1
LEDGER_RELATIVE = "02_Daily_Reports/team-metrics/fault-proposals.yaml"
LOCK_RELATIVE = "02_Daily_Reports/team-metrics/.locks/fault-proposals.lock"
SPRINT_ROOT = "01_Sprints"
TEAM_MAPPING_RELATIVE = "00_Agent_System/team-mapping.yaml"

FAULT_TYPES = ("commitment_pattern", "responsiveness_pattern", "peer_pattern")
STATES = ("proposed", "recorded", "dismissed", "expired", "corrected", "retracted")
SEVERITIES = ("low", "medium", "high")
REASON_CODES = (
    "not_a_fault",
    "insufficient_evidence",
    "already_addressed",
    "manager_discretion",
)
DECISIONS = ("record", "dismiss")
COMPLETED_STATUSES = frozenset({"completed", "closed", "completed_late"})
AGENT_ROLES = frozenset({"agent", "scheduler", "system"})

# The notification kinds that require the developer to act. Notices,
# announcements, and reminders that need no reply are deliberately absent.
REQUIRED_DM_KINDS = frozenset({"intake_reminder", "carry_open", "carry_reply"})
ESCALATION_KINDS = frozenset({"escalation", "carry_decision_open", "carry_reply"})
RESPONSE_EVENTS = frozenset(
    {
        "intake.submitted",
        "carry.clarification_received",
        "carry.proposal_supplied",
        "carry.decided",
    }
)

# The conflict-resolution order for an evidence count used to derive severity.
DEFAULT_CONFIG: dict[str, Any] = {
    "decision_working_days": 2,
    "reproposal_cooldown_sprints": 2,
    "types": {
        "commitment_pattern": {"min_consecutive_sprints": 2},
        "responsiveness_pattern": {"min_sprints": 2},
        "peer_pattern": {"min_expired": 2, "min_sprints": 2},
    },
    "severity": {
        "medium_at_consecutive_sprints": 3,
        "high_at_consecutive_sprints": 4,
    },
}

_TRAILING_NUMBER = re.compile(r"(\d+)\s*$")


class FaultError(TaskError):
    """A handled fault failure carrying a manifest code."""

    code = "FAULT_LEDGER_INVALID"
    reader = "operator"


def _operator(problem: str) -> str:
    """Frame an exact English operator diagnostic for the person who saw it."""
    return language.failure(
        problem,
        "این خطا را به مدیر سیستم بگویید تا دفتر ایرادها و رویدادهای متریک را بررسی کند",
        reader="operator",
    )


# ── Configuration and paths ─────────────────────────────────────────────────


def ledger_path(vault: Path) -> Path:
    return Path(vault) / LEDGER_RELATIVE


def lock_path(vault: Path) -> Path:
    return Path(vault) / LOCK_RELATIVE


def _now() -> str:
    from . import model

    return model.now_iso()


def load_config(vault: Path) -> dict[str, Any]:
    """Read ``nabat.faults`` through the one config reader."""
    from . import configfile

    return configfile.load_effective(Path(vault)).subtree("faults")


def _int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def config_int(config: Mapping[str, Any], *path: str, default: int) -> int:
    current: Any = config
    for key in path:
        if not isinstance(current, Mapping):
            return default
        current = current.get(key)
    return _int(current, default)


# ── Ledger store ────────────────────────────────────────────────────────────


def empty_ledger() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "template_version": TEMPLATE_VERSION,
        "proposals": [],
    }


def load_ledger(vault: Path) -> dict[str, Any]:
    path = ledger_path(vault)
    if not path.is_file():
        return empty_ledger()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise FaultError(
            _operator(f"cannot read the fault ledger {path}: {type(exc).__name__}"),
            code="FAULT_LEDGER_INVALID",
            details={"path": str(path)},
        ) from exc
    except yaml.YAMLError as exc:
        raise FaultError(
            _operator(f"the fault ledger {path} is not valid YAML"),
            code="FAULT_LEDGER_INVALID",
            details={"path": str(path)},
        ) from exc
    if not isinstance(raw, Mapping):
        raise FaultError(
            _operator(f"the fault ledger {path} must be a mapping"),
            code="FAULT_LEDGER_INVALID",
            details={"path": str(path)},
        )
    document = empty_ledger()
    document.update(dict(raw))
    proposals = document.get("proposals")
    if not isinstance(proposals, list) or any(
        not isinstance(item, Mapping) for item in proposals
    ):
        raise FaultError(
            _operator(f"the fault ledger {path} has a malformed proposals list"),
            code="FAULT_LEDGER_INVALID",
            details={"path": str(path)},
        )
    document["proposals"] = [dict(item) for item in proposals]
    return document


def save_ledger(vault: Path, document: Mapping[str, Any]) -> None:
    path = ledger_path(vault)
    text = yaml.safe_dump(
        dict(document), sort_keys=False, allow_unicode=True, default_flow_style=False
    )
    atomic.atomic_write_text(path, text)


def _write_locked(vault: Path, change) -> dict[str, Any]:
    path = ledger_path(vault)
    with locking.FileLock(path, path=lock_path(vault)):
        document = load_ledger(vault)
        change(document)
        save_ledger(vault, document)
        return document


def proposals(vault: Path) -> list[dict[str, Any]]:
    return list(load_ledger(vault).get("proposals") or [])


def find(vault: Path, proposal_id: str) -> dict[str, Any] | None:
    for item in proposals(vault):
        if str(item.get("proposal_id")) == str(proposal_id):
            return item
    return None


# ── Time and sprint helpers ─────────────────────────────────────────────────


def parse_moment(value: str | None) -> datetime:
    if value:
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError as exc:
            from .errors import UsageError

            raise UsageError(
                "--now must be an ISO date-time, for example 2026-12-08T12:00:00+03:30",
                details={"now": value},
            ) from exc
    return datetime.fromisoformat(_now())


def _registry_sprints(vault: Path) -> list[dict[str, Any]]:
    path = Path(vault) / SPRINT_ROOT / "sprint-registry.yaml"
    if not path.is_file():
        return []
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    items = raw.get("sprints") if isinstance(raw, Mapping) else None
    if not isinstance(items, list):
        return []
    return [dict(item) for item in items if isinstance(item, Mapping)]


def _entry(vault: Path, sprint: str) -> dict[str, Any] | None:
    for item in _registry_sprints(vault):
        if str(item.get("name") or "") == str(sprint):
            return item
        number = item.get("number")
        if number is not None and str(number) == str(sprint):
            return item
    return None


def _number(vault: Path, sprint: str) -> int:
    entry = _entry(vault, sprint)
    if entry is not None and entry.get("number") is not None:
        return _int(entry.get("number"), metrics.sprint_number(vault, sprint))
    return metrics.sprint_number(vault, sprint)


def _reporting_name(vault: Path, sprint: str) -> str:
    entry = _entry(vault, sprint)
    if entry is not None and entry.get("name"):
        return str(entry["name"])
    return str(sprint)


def _closed_sprints(vault: Path, reporting_number: int) -> list[dict[str, Any]]:
    """Registry sprints strictly before the reporting sprint and already closed."""
    result: list[dict[str, Any]] = []
    for item in _registry_sprints(vault):
        number = _int(item.get("number"), 0)
        if number <= 0 or number >= reporting_number:
            continue
        status = str(item.get("status") or "").strip().lower()
        if status in COMPLETED_STATUSES:
            result.append(item)
    result.sort(key=lambda item: _int(item.get("number"), 0))
    return result


def _sprint_is_closed(vault: Path, sprint: str) -> bool:
    entry = _entry(vault, sprint)
    if entry is None:
        return False
    return str(entry.get("status") or "").strip().lower() in COMPLETED_STATUSES


def _working_days(vault: Path) -> tuple[str, ...]:
    path = capacity.resolve_config_path(Path(vault))
    return capacity.load_config(path).workdays


def _add_working_days(moment: datetime, count: int, workdays: Sequence[str]) -> datetime:
    names = {str(name).lower() for name in workdays}
    current = moment
    added = 0
    for _ in range(400):
        if added >= max(0, count):
            break
        current += timedelta(days=1)
        if capacity.WEEKDAYS[current.weekday()] in names:
            added += 1
    return current


def _deadline(vault: Path, proposed_at: datetime, config: Mapping[str, Any]) -> datetime:
    days = config_int(config, "decision_working_days", default=2)
    return _add_working_days(proposed_at, days, _working_days(vault))


def _sprint_name_for_number(vault: Path, number: int, fallback: str) -> str:
    for item in _registry_sprints(vault):
        if _int(item.get("number"), 0) == number and item.get("name"):
            return str(item["name"])
    match = _TRAILING_NUMBER.search(str(fallback or ""))
    if match:
        return f"{str(fallback)[: match.start()]}{number}"
    return f"Sprint-{number}"


def _is_expired(proposal: Mapping[str, Any], *, now: datetime) -> bool:
    if str(proposal.get("current_state")) != "proposed":
        return False
    deadline = proposal.get("deadline_at")
    if isinstance(deadline, str) and deadline:
        try:
            if now >= datetime.fromisoformat(deadline.replace("Z", "+00:00")):
                return True
        except ValueError:
            pass
    return False


def _expire(proposal: dict[str, Any], *, at: str, by: str) -> None:
    proposal["current_state"] = "expired"
    proposal.setdefault("history", []).append(
        {"at": at, "state": "expired", "by": by}
    )


# ── Evidence sources ────────────────────────────────────────────────────────


def _log_events(
    vault: Path, developer: str, sprint: str
) -> list[dict[str, Any]] | None:
    """The developer's events for one sprint, or ``None`` when no log exists."""
    path = metrics.log_path(vault, developer)
    if not path.is_file() or path.is_dir():
        return None
    try:
        document = metrics.load_log(path, developer=developer)
    except Exception:  # noqa: BLE001 - a corrupt log is no evidence, never a fault
        return None
    return [
        dict(event)
        for event in document.get("events") or []
        if isinstance(event, Mapping) and event.get("sprint") == sprint
    ]


def _snapshot_jira_failed(vault: Path, sprint: str) -> bool:
    try:
        snapshot = metrics.load_snapshot(vault, sprint)
    except Exception:  # noqa: BLE001 - an unreadable snapshot is not evidence
        return True
    if snapshot is None:
        return False
    return str(snapshot.get("jira_read") or "ok") == "failed"


def _draft(vault: Path, sprint: str, developer: str) -> dict[str, Any] | None:
    path = Path(vault) / SPRINT_ROOT / sprint / "drafts" / f"{developer}.md"
    if not path.is_file():
        return None
    try:
        document = frontmatter.loads(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    metadata = document.metadata if isinstance(document.metadata, dict) else {}
    return dict(metadata) if metadata else None


def _carry_index(vault: Path, sprint: str) -> tuple[set[str], set[str]]:
    """``(proposed_task_ids, clarified_task_ids)`` from the carry record."""
    path = Path(vault) / SPRINT_ROOT / sprint / "planning" / "carry-over-review.md"
    if not path.is_file():
        return set(), set()
    try:
        document = frontmatter.loads(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return set(), set()
    record = document.metadata if isinstance(document.metadata, dict) else {}
    proposed: set[str] = set()
    for item in record.get("proposals") or []:
        if isinstance(item, Mapping) and item.get("task_id"):
            proposed.add(str(item["task_id"]))
    clarified: set[str] = set()
    for entry in record.get("audit") or []:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("action") in ("carry.clarification_received", "carry.proposal_supplied"):
            if entry.get("task_id"):
                clarified.add(str(entry["task_id"]))
    return proposed, clarified


def _carry_target(task: Mapping[str, Any]) -> bool:
    carry = task.get("carry") if isinstance(task.get("carry"), Mapping) else {}
    return bool(
        carry.get("proposal_id")
        or carry.get("proposal_version")
        or carry.get("replied_at")
        or carry.get("status")
        or carry.get("kind") == "blocked"
    )


def _written(task: Mapping[str, Any]) -> bool:
    jira = task.get("jira") if isinstance(task.get("jira"), Mapping) else {}
    return bool(
        task.get("state") == "written"
        or jira.get("write_status") == "written"
    ) and bool(jira.get("key"))


def _completed_task_ids(events: Sequence[Mapping[str, Any]]) -> set[str]:
    return {
        str(event.get("task_id"))
        for event in events
        if event.get("event") == "task.done" and event.get("task_id")
    }


def _commitment_sprint(
    vault: Path, sprint: str, developer: str
) -> list[str] | None:
    """Qualifying task ids for one closed sprint, or ``None`` when unevaluable."""
    if _snapshot_jira_failed(vault, sprint):
        return None
    events = _log_events(vault, developer, sprint)
    if events is None:
        return None
    metadata = _draft(vault, sprint, developer)
    if metadata is None:
        return None
    proposed, clarified = _carry_index(vault, sprint)
    done = _completed_task_ids(events)
    qualifying: list[str] = []
    for task in metadata.get("tasks") or []:
        if not isinstance(task, Mapping):
            continue
        task_id = str(task.get("id") or "")
        if not task_id:
            continue
        if str(task.get("state")) == "cancelled":
            continue
        if str(task.get("origin")) != "sprint-plan":
            continue
        if not _written(task):
            continue
        if task_id in done:
            continue
        if task_id in proposed or task_id in clarified or _carry_target(task):
            continue
        qualifying.append(task_id)
    return sorted(qualifying)


def _commitment_candidate(
    vault: Path,
    *,
    developer: str,
    closed: Sequence[Mapping[str, Any]],
    config: Mapping[str, Any],
) -> dict[str, Any] | None:
    minimum = config_int(
        config,
        "types",
        "commitment_pattern",
        "min_consecutive_sprints",
        default=2,
    )
    facts: list[tuple[int, str, list[str]]] = []
    for item in closed:
        number = _int(item.get("number"), 0)
        name = str(item.get("name") or "")
        if not name:
            continue
        qualifying = _commitment_sprint(vault, name, developer)
        facts.append((number, name, qualifying or []))
    facts.sort(key=lambda item: item[0])

    best: list[tuple[int, str, list[str]]] = []
    current: list[tuple[int, str, list[str]]] = []
    for index, fact in enumerate(facts):
        if fact[2]:
            if current and fact[0] != current[-1][0] + 1:
                current = []
            current.append(fact)
            if len(current) >= len(best):
                best = list(current)
        else:
            current = []
    if len(best) < max(1, minimum):
        return None
    task_ids = sorted({task_id for _number, _name, ids in best for task_id in ids})
    return {
        "subject": developer,
        "type": "commitment_pattern",
        "severity": _severity(len(best), config),
        "evidence": {
            "consecutive_sprints": len(best),
            "sprint_ids": [name for _number, name, _ids in best],
            "occurrence_count": sum(len(ids) for _number, _name, ids in best),
            "task_ids": task_ids,
            "reminder_keys": [],
            "peer_request_ids": [],
        },
    }


def _notification_entries(vault: Path, sprint: str) -> list[dict[str, Any]]:
    path = Path(vault) / SPRINT_ROOT / sprint / "planning" / "notifications.yaml"
    if not path.is_file():
        return []
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    entries = raw.get("entries") if isinstance(raw, Mapping) else None
    return [dict(item) for item in entries or [] if isinstance(item, Mapping)]


def _responsiveness_sprint(
    vault: Path, sprint: str, developer: str
) -> list[str] | None:
    entries = _notification_entries(vault, sprint)
    if not entries:
        return None
    sent = [item for item in entries if str(item.get("state")) == "sent"]
    escalated = any(str(item.get("kind")) in ESCALATION_KINDS for item in sent)
    required = [
        str(item.get("key"))
        for item in sent
        if normalize_user(item.get("recipient")) == developer
        and str(item.get("kind")) in REQUIRED_DM_KINDS
    ]
    if not escalated or not required:
        return None
    events = _log_events(vault, developer, sprint) or []
    if any(str(event.get("event")) in RESPONSE_EVENTS for event in events):
        return None
    return sorted(required)


def _responsiveness_candidate(
    vault: Path,
    *,
    developer: str,
    closed: Sequence[Mapping[str, Any]],
    config: Mapping[str, Any],
) -> dict[str, Any] | None:
    minimum = config_int(
        config, "types", "responsiveness_pattern", "min_sprints", default=2
    )
    sprints: list[str] = []
    keys: list[str] = []
    for item in closed:
        name = str(item.get("name") or "")
        if not name:
            continue
        found = _responsiveness_sprint(vault, name, developer)
        if found:
            sprints.append(name)
            keys.extend(found)
    if len(sprints) < max(1, minimum):
        return None
    return {
        "subject": developer,
        "type": "responsiveness_pattern",
        "severity": _severity(len(sprints), config),
        "evidence": {
            "consecutive_sprints": len(sprints),
            "sprint_ids": sprints,
            "occurrence_count": len(keys),
            "task_ids": [],
            "reminder_keys": sorted(set(keys)),
            "peer_request_ids": [],
        },
    }


def _peer_candidate(
    vault: Path,
    *,
    developer: str,
    closed: Sequence[Mapping[str, Any]],
    config: Mapping[str, Any],
) -> dict[str, Any] | None:
    min_expired = config_int(config, "types", "peer_pattern", "min_expired", default=2)
    min_sprints = config_int(config, "types", "peer_pattern", "min_sprints", default=2)
    requests: list[str] = []
    sprints: list[str] = []
    for item in closed:
        name = str(item.get("name") or "")
        if not name:
            continue
        events = _log_events(vault, developer, name) or []
        expired = sorted(
            {
                str(event.get("task_id"))
                for event in events
                if event.get("event") == "peer.expired" and event.get("task_id")
            }
        )
        if not expired:
            continue
        sprints.append(name)
        requests.extend(expired)
    if len(requests) < max(1, min_expired) or len(sprints) < max(1, min_sprints):
        return None
    return {
        "subject": developer,
        "type": "peer_pattern",
        "severity": _severity(len(sprints), config),
        "evidence": {
            "consecutive_sprints": len(sprints),
            "sprint_ids": sprints,
            "occurrence_count": len(requests),
            "task_ids": [],
            "reminder_keys": [],
            "peer_request_ids": sorted(set(requests)),
        },
    }


def _severity(count: int, config: Mapping[str, Any]) -> str:
    medium_at = config_int(
        config, "severity", "medium_at_consecutive_sprints", default=3
    )
    high_at = config_int(
        config, "severity", "high_at_consecutive_sprints", default=4
    )
    if count >= high_at:
        return "high"
    if count >= medium_at:
        return "medium"
    return "low"


def _subjects(
    vault: Path, closed: Sequence[Mapping[str, Any]]
) -> list[str]:
    found: set[str] = set()
    for item in closed:
        name = str(item.get("name") or "")
        if not name:
            continue
        drafts = Path(vault) / SPRINT_ROOT / name / "drafts"
        if drafts.is_dir():
            for path in drafts.glob("*.md"):
                if path.name.startswith("."):
                    continue
                metadata = _draft(vault, name, path.stem)
                if metadata:
                    developer = normalize_user(metadata.get("developer")) or path.stem
                    if developer:
                        found.add(developer)
        for entry in _notification_entries(vault, name):
            if str(entry.get("kind")) in REQUIRED_DM_KINDS:
                developer = normalize_user(entry.get("recipient"))
                if developer:
                    found.add(developer)
    root = metrics.root_path(vault)
    if root.is_dir():
        for path in root.glob("*.yaml"):
            if path.name.startswith(".") or path.name == "fault-proposals.yaml":
                continue
            found.add(normalize_user(path.stem))
    return sorted(name for name in found if name and name != metrics.TEAM_SENTINEL)


def normalize_user(value: Any) -> str:
    return rbac.normalize(value)


# ── Detection ───────────────────────────────────────────────────────────────


def detect(vault: Path, *, sprint: str, config: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Every pattern that crosses its threshold for the reporting sprint."""
    config = config or load_config(vault)
    name = _reporting_name(vault, sprint)
    number = _number(vault, name)
    closed = _closed_sprints(vault, number)
    if not closed:
        return []
    candidates: list[dict[str, Any]] = []
    for developer in _subjects(vault, closed):
        for builder in (_commitment_candidate, _responsiveness_candidate, _peer_candidate):
            found = builder(vault, developer=developer, closed=closed, config=config)
            if found is not None:
                candidates.append(found)
    return candidates


# ── Proposal lifecycle ──────────────────────────────────────────────────────


def _existing(vault: Path, subject: str, fault_type: str) -> list[dict[str, Any]]:
    return [
        item
        for item in proposals(vault)
        if str(item.get("subject")) == subject and str(item.get("type")) == fault_type
    ]


def _skip_reason(
    vault: Path,
    candidate: Mapping[str, Any],
    *,
    reporting: str,
    reporting_number: int,
) -> str | None:
    proposal_id = f"{reporting}:{candidate['subject']}:{candidate['type']}"
    existing = _existing(vault, str(candidate["subject"]), str(candidate["type"]))
    if any(str(item.get("proposal_id")) == proposal_id for item in existing):
        return "duplicate"
    if any(str(item.get("current_state")) == "proposed" for item in existing):
        return "open_proposal"
    for item in existing:
        until = item.get("cooldown_until_sprint")
        if not isinstance(until, str) or not until:
            continue
        until_number = _number(vault, until)
        if reporting_number <= until_number and str(item.get("current_state")) in (
            "dismissed",
            "expired",
        ):
            return "cooldown"
    return None


def _proposal(
    *,
    proposal_id: str,
    subject: str,
    fault_type: str,
    at: str,
    deadline: str,
    severity: str,
    evidence: Mapping[str, Any],
    actor: str,
) -> dict[str, Any]:
    return {
        "proposal_id": proposal_id,
        "subject": subject,
        "type": fault_type,
        "proposed_at": at,
        "deadline_at": deadline,
        "current_state": "proposed",
        "current_severity": severity,
        "cooldown_until_sprint": None,
        "evidence": dict(evidence),
        "history": [{"at": at, "state": "proposed", "by": actor}],
    }


def _expire_stale(
    document: dict[str, Any], *, at: str, by: str, now: datetime, vault: Path
) -> list[str]:
    expired: list[str] = []
    for item in document.get("proposals") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("current_state")) != "proposed":
            continue
        stale = _is_expired(item, now=now)
        if not stale and _sprint_is_closed(vault, str(item.get("proposal_id", "")).split(":")[0]):
            stale = True
        if stale:
            _expire(item, at=at, by=by)
            expired.append(str(item.get("proposal_id")))
    return expired


def _team_mapping(vault: Path) -> dict[str, dict[str, Any]]:
    path = Path(vault) / TEAM_MAPPING_RELATIVE
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    developers = raw.get("developers") if isinstance(raw, Mapping) else None
    result: dict[str, dict[str, Any]] = {}
    for entry in developers or []:
        if not isinstance(entry, Mapping):
            continue
        username = identity.mattermost_username(entry)
        if username:
            result[username] = dict(entry)
    return result


def _within_window(vault: Path, recipient: str, now: datetime) -> bool:
    mapping = _team_mapping(vault)
    window = scheduler.preferred_window(mapping.get(recipient))
    return scheduler.window_contains(window, now)


def _admin_recipients(env: Mapping[str, str] | None, subject: str) -> list[str]:
    return [
        admin
        for admin in rbac.admins(dict(env) if env is not None else None)
        if admin != subject
    ]


def proposal_dm(
    proposal: Mapping[str, Any], *, deadline_at: str, evidence: Mapping[str, Any]
) -> str:
    task_ids = evidence.get("task_ids") or []
    reminder_keys = evidence.get("reminder_keys") or []
    peer_ids = evidence.get("peer_request_ids") or []
    lines = [
        "# Nabat · پیشنهاد ایراد",
        "",
        f"پیشنهاد: `{proposal['proposal_id']}`",
        f"موضوع: {proposal['subject']}",
        f"نوع: {proposal['type']}",
        f"شدت پیشنهادی: {proposal['current_severity']}",
        f"شواهد: {evidence.get('consecutive_sprints', 0)} اسپرینت، "
        f"{evidence.get('occurrence_count', 0)} رخداد",
    ]
    if task_ids:
        lines.append("تسک‌ها: " + ", ".join(str(item) for item in task_ids))
    if reminder_keys:
        lines.append("یادآورها: " + ", ".join(str(item) for item in reminder_keys))
    if peer_ids:
        lines.append("درخواست‌های همتا: " + ", ".join(str(item) for item in peer_ids))
    lines.extend(
        [
            f"مهلت: {language.format_moment(deadline_at)}",
            "",
            "با "
            f"`faults decide --proposal {proposal['proposal_id']} "
            "--decision record|dismiss` ثبت یا ردش کن.",
            "سکوت تا پس از مهلت چیزی ثبت نمی‌کند. این پیام خصوصی ادمین‌هاست "
            "و هرگز در کانال تیم منتشر نمی‌شود.",
        ]
    )
    return "\n".join(lines)


def recorded_dm(proposal: Mapping[str, Any]) -> str:
    evidence = proposal.get("evidence") or {}
    lines = [
        "# Nabat · ایراد ثبت شد",
        "",
        f"{proposal['subject']}، یک الگوی تکرارشونده در سوابق فرایند خصوصی تو "
        "ثبت شد.",
        "",
        f"- نوع: {proposal['type']}",
        f"- شدت: {proposal['current_severity']}",
        f"- شواهد: {evidence.get('consecutive_sprints', 0)} اسپرینت، "
        f"{evidence.get('occurrence_count', 0)} رخداد",
    ]
    task_ids = evidence.get("task_ids") or []
    if task_ids:
        lines.append("- تسک‌ها: " + ", ".join(str(item) for item in task_ids))
    lines.extend(
        [
            "",
            "می‌توانی اعتراض کنی: از یک ادمین بخواه شدت را اصلاح یا آن را پس بگیرد. "
            "تاریخچه هرگز حذف نمی‌شود و پس‌گیری آن را از شمارش کنونی و "
            "آینده بیرون می‌گذارد.",
            "این پیام خصوصی است و در کانال تیم منتشر نشده است.",
        ]
    )
    return "\n".join(lines)


def propose(
    vault: Path,
    *,
    sprint: str,
    actor: str,
    now: datetime,
    env: Mapping[str, str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Append new proposals, expire stale ones, and DM admins except the subject."""
    config = load_config(vault)
    reporting = _reporting_name(vault, sprint)
    reporting_number = _number(vault, reporting)
    at = now.replace(microsecond=0).isoformat()
    candidates = detect(vault, sprint=reporting, config=config)

    skipped: list[dict[str, Any]] = []
    planned: list[dict[str, Any]] = []
    for candidate in candidates:
        reason = _skip_reason(
            vault,
            candidate,
            reporting=reporting,
            reporting_number=reporting_number,
        )
        if reason:
            skipped.append(
                {
                    "subject": candidate["subject"],
                    "type": candidate["type"],
                    "reason": reason,
                }
            )
            continue
        proposal_id = f"{reporting}:{candidate['subject']}:{candidate['type']}"
        deadline = _deadline(vault, now, config)
        planned.append(
            _proposal(
                proposal_id=proposal_id,
                subject=str(candidate["subject"]),
                fault_type=str(candidate["type"]),
                at=at,
                deadline=deadline.replace(microsecond=0).isoformat(),
                severity=str(candidate["severity"]),
                evidence=candidate["evidence"],
                actor=actor,
            )
        )

    if dry_run:
        return {
            "sprint": reporting,
            "proposals": [item["proposal_id"] for item in planned],
            "skipped": skipped,
            "expired": [
                str(item.get("proposal_id"))
                for item in proposals(vault)
                if _is_expired(item, now=now)
            ],
            "dry_run": True,
        }

    existing = proposals(vault)
    stale = [
        item
        for item in existing
        if str(item.get("current_state")) == "proposed"
        and (
            _is_expired(item, now=now)
            or _sprint_is_closed(vault, str(item.get("proposal_id", "")).split(":")[0])
        )
    ]
    if not planned and not stale:
        return {
            "sprint": reporting,
            "proposals": [],
            "skipped": skipped,
            "expired": [],
            "warnings": [],
            "dry_run": False,
        }

    new_proposals: list[dict[str, Any]] = []
    expired: list[str] = []

    def change(document: dict[str, Any]) -> None:
        expired.extend(_expire_stale(document, at=at, by=actor, now=now, vault=vault))
        known = {
            str(item.get("proposal_id"))
            for item in document.get("proposals") or []
            if isinstance(item, Mapping)
        }
        for candidate in planned:
            proposal = dict(candidate)
            if proposal["proposal_id"] in known:
                continue
            document.setdefault("proposals", []).append(proposal)
            known.add(proposal["proposal_id"])
            if not _admin_recipients(env, proposal["subject"]):
                # The subject is the only admin: the proposal expires undecided.
                _expire(proposal, at=at, by="system")
            new_proposals.append(proposal)

    _write_locked(vault, change)

    warnings: list[str] = []
    transport = None
    for proposal in new_proposals:
        if str(proposal.get("current_state")) != "proposed":
            continue
        recipients = _admin_recipients(env, str(proposal["subject"]))
        for admin in recipients:
            if not _within_window(vault, admin, now):
                warnings.append(
                    f"`{proposal['proposal_id']}`: پیام مستقیم به {admin} تا آغاز "
                    "بازه دلخواه او در صف می‌ماند"
                )
                continue
            try:
                transport = transport or mattermost.transport_for(
                    dict(env) if env is not None else None
                )
                transport.send_dm(
                    admin,
                    proposal_dm(
                        proposal,
                        deadline_at=str(proposal["deadline_at"]),
                        evidence=proposal["evidence"],
                    ),
                )
            except mattermost.MattermostUnavailable as exc:
                warnings.append(
                    language.failure(
                        f"{proposal['proposal_id']}: the DM to {admin} failed ({exc})",
                        "پیشنهاد ذخیره شده است و ادمین می‌تواند آن را با `faults pending` "
                        "ببیند؛ این خطا را به مدیر سیستم بگویید",
                        reader="operator",
                    )
                )

    return {
        "sprint": reporting,
        "proposals": [item["proposal_id"] for item in new_proposals],
        "skipped": skipped,
        "expired": expired,
        "warnings": warnings,
        "dry_run": False,
    }


# ── Decisions, correction, and retraction ───────────────────────────────────


def _fault_events(vault: Path, proposal_id: str, subject: str) -> list[dict[str, Any]]:
    path = metrics.log_path(vault, subject)
    if not path.is_file() or path.is_dir():
        return []
    try:
        document = metrics.load_log(path, developer=subject)
    except Exception:  # noqa: BLE001 - no log means no target to correct
        return []
    return [
        dict(event)
        for event in document.get("events") or []
        if isinstance(event, Mapping)
        and str(event.get("event"))
        in ("fault.recorded", "fault.corrected", "fault.retracted")
        and str((event.get("payload") or {}).get("proposal_id")) == proposal_id
    ]


def _emit_fault(
    vault: Path,
    *,
    event: str,
    proposal: Mapping[str, Any],
    at: str,
    actor: str,
    severity: str | None,
    corrects_event_id: str | None = None,
) -> str | None:
    subject = str(proposal["subject"])
    proposal_id = str(proposal["proposal_id"])
    sprint = proposal_id.split(":", 1)[0]
    number = _number(vault, sprint)
    existing = _fault_events(vault, proposal_id, subject)
    key = proposal_id if event == "fault.recorded" else f"{proposal_id}:{len(existing) + 1}"
    payload: dict[str, Any] = {
        "fault_type": str(proposal["type"]),
        "proposal_id": proposal_id,
        "decided_by": actor,
    }
    if severity:
        payload["severity"] = severity
    evidence = proposal.get("evidence") or {}
    for field in (
        "consecutive_sprints",
        "occurrence_count",
        "sprint_ids",
        "task_ids",
        "reminder_keys",
        "peer_request_ids",
    ):
        value = evidence.get(field)
        if value is None:
            continue
        if isinstance(value, list):
            if value:
                payload[field] = [str(item) for item in value]
        else:
            payload[field] = value
    if corrects_event_id:
        payload["corrects_event_id"] = corrects_event_id
    metrics_event = metrics.make_event(
        event=event,
        at=at,
        sprint=sprint,
        sprint_number=number,
        subject=subject,
        actor=actor,
        actor_role="manager",
        occurrence_key=key,
        payload=payload,
    )
    metrics.append_event(vault, metrics_event)
    return metrics_event["event_id"]


def _decision_defaults(proposal: Mapping[str, Any], config: Mapping[str, Any]) -> str:
    count = _int((proposal.get("evidence") or {}).get("consecutive_sprints"), 0)
    if not count:
        count = _int((proposal.get("evidence") or {}).get("occurrence_count"), 0)
    return _severity(count, config)


def decide(
    vault: Path,
    *,
    proposal_id: str,
    decision: str,
    actor: str,
    now: datetime,
    severity: str | None = None,
    reason_code: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    if decision not in DECISIONS:
        from .errors import UsageError

        raise UsageError(
            f"--decision must be one of {', '.join(DECISIONS)}",
            details={"decision": decision},
        )
    if severity is not None and severity not in SEVERITIES:
        raise FaultError(
            language.failure(
                f"مقدار `--severity` باید یکی از {', '.join(SEVERITIES)} باشد",
                "یکی از این مقادیر را بفرستید",
            ),
            code="FAULT_INVALID_SEVERITY",
            details={"severity": severity},
        )
    if decision == "dismiss" and reason_code is not None and reason_code not in REASON_CODES:
        raise FaultError(
            language.failure(
                f"مقدار `--reason-code` باید یکی از {', '.join(REASON_CODES)} باشد",
                "یکی از این کدها را بفرستید",
            ),
            code="FAULT_INVALID_REASON_CODE",
            details={"reason_code": reason_code},
        )
    config = load_config(vault)
    at = now.replace(microsecond=0).isoformat()
    outcome: dict[str, Any] = {}

    def change(document: dict[str, Any]) -> None:
        target = next(
            (
                item
                for item in document.get("proposals") or []
                if isinstance(item, dict)
                and str(item.get("proposal_id")) == str(proposal_id)
            ),
            None,
        )
        if target is None:
            raise FaultError(
                language.failure(
                    f"پیشنهاد ایراد `{proposal_id}` پیدا نشد",
                    "شناسه پیشنهاد را بررسی کنید یا فهرست `faults pending` را ببینید",
                ),
                code="FAULT_PROPOSAL_NOT_FOUND",
                details={"proposal_id": proposal_id},
            )
        state = str(target.get("current_state"))
        stale = _is_expired(target, now=now) or _sprint_is_closed(
            vault, str(proposal_id).split(":", 1)[0]
        )
        if state == "expired" or (state == "proposed" and stale):
            if state == "proposed":
                _expire(target, at=at, by=actor)
            raise FaultError(
                language.failure(
                    f"پیشنهاد ایراد `{proposal_id}` منقضی شده است",
                    "پیشنهاد تازه‌ای بسازید؛ این پیشنهاد دیگر قابل تصمیم نیست",
                ),
                code="FAULT_PROPOSAL_EXPIRED",
                details={"proposal_id": proposal_id},
            )
        if state != "proposed":
            raise FaultError(
                language.failure(
                    f"پیشنهاد ایراد `{proposal_id}` قبلاً `{state}` شده است",
                    "تصمیم نخست معتبر است؛ برای تغییر، رکورد را اصلاح کنید",
                ),
                code="FAULT_ALREADY_DECIDED",
                details={"proposal_id": proposal_id, "state": state},
            )
        if normalize_user(actor) == normalize_user(target.get("subject")):
            raise FaultError(
                language.failure(
                    "شما موضوع این پیشنهاد ایراد هستید",
                    "تصمیم درباره خودتان ممنوع است؛ از ادمین دیگری بخواهید تصمیم بگیرد",
                ),
                code="FAULT_SELF_DECISION",
                details={"proposal_id": proposal_id, "actor": actor},
            )

        if decision == "record":
            chosen = severity or _decision_defaults(target, config)
            target["current_state"] = "recorded"
            target["current_severity"] = chosen
            target.setdefault("history", []).append(
                {
                    "at": at,
                    "state": "recorded",
                    "by": actor,
                    "severity": chosen,
                    "reason_code": None,
                }
            )
            outcome.update({"state": "recorded", "severity": chosen})
            return

        cooldown = config_int(config, "reproposal_cooldown_sprints", default=2)
        until = _sprint_name_for_number(
            vault,
            _number(vault, str(proposal_id).split(":", 1)[0]) + cooldown,
            str(proposal_id).split(":", 1)[0],
        )
        target["current_state"] = "dismissed"
        target["current_severity"] = None
        target["cooldown_until_sprint"] = until
        target.setdefault("history", []).append(
            {
                "at": at,
                "state": "dismissed",
                "by": actor,
                "severity": None,
                "reason_code": reason_code or "manager_discretion",
            }
        )
        outcome.update({"state": "dismissed", "cooldown_until_sprint": until})

    if dry_run:
        proposal = find(vault, proposal_id)
        if proposal is None:
            raise FaultError(
                language.failure(
                    f"پیشنهاد ایراد `{proposal_id}` پیدا نشد",
                    "شناسه پیشنهاد را بررسی کنید یا فهرست `faults pending` را ببینید",
                ),
                code="FAULT_PROPOSAL_NOT_FOUND",
                details={"proposal_id": proposal_id},
            )
        state = str(proposal.get("current_state"))
        stale = _is_expired(proposal, now=now) or _sprint_is_closed(
            vault, str(proposal_id).split(":", 1)[0]
        )
        if state == "expired" or (state == "proposed" and stale):
            raise FaultError(
                language.failure(
                    f"پیشنهاد ایراد `{proposal_id}` منقضی شده است",
                    "در حالت `--dry-run` چیزی ثبت نمی‌شود؛ برای اقدام واقعی پیشنهاد تازه بسازید",
                ),
                code="FAULT_PROPOSAL_EXPIRED",
                details={"proposal_id": proposal_id},
            )
        if state != "proposed":
            raise FaultError(
                language.failure(
                    f"پیشنهاد ایراد `{proposal_id}` قبلاً `{state}` شده است",
                    "تصمیم نخست معتبر است؛ برای تغییر، رکورد را اصلاح کنید",
                ),
                code="FAULT_ALREADY_DECIDED",
                details={"proposal_id": proposal_id, "state": state},
            )
        if normalize_user(actor) == normalize_user(proposal.get("subject")):
            raise FaultError(
                language.failure(
                    "شما موضوع این پیشنهاد ایراد هستید",
                    "تصمیم درباره خودتان ممنوع است؛ از ادمین دیگری بخواهید تصمیم بگیرد",
                ),
                code="FAULT_SELF_DECISION",
                details={"proposal_id": proposal_id, "actor": actor},
            )
        chosen = severity or _decision_defaults(proposal, config)
        return {
            "proposal_id": proposal_id,
            "decision": decision,
            "state": state,
            "severity": chosen if decision == "record" else None,
            "dry_run": True,
        }

    _write_locked(vault, change)
    proposal = find(vault, proposal_id)
    assert proposal is not None
    warnings: list[str] = []
    if decision == "record":
        try:
            _emit_fault(
                vault,
                event="fault.recorded",
                proposal=proposal,
                at=at,
                actor=actor,
                severity=str(proposal.get("current_severity")),
            )
        except Exception as exc:  # noqa: BLE001 - the ledger stands; sync replays
            warnings.append(
                _operator(f"the fault log append failed and will retry on sync ({exc})")
            )
        try:
            mattermost.transport_for().send_dm(
                str(proposal["subject"]), recorded_dm(proposal)
            )
        except mattermost.MattermostUnavailable as exc:
            warnings.append(
                _operator(f"the recorded-fault DM failed and will retry ({exc})")
            )
    outcome.update(
        {
            "proposal_id": proposal_id,
            "decision": decision,
            "state": proposal.get("current_state"),
            "severity": proposal.get("current_severity"),
            "cooldown_until_sprint": proposal.get("cooldown_until_sprint"),
            "warnings": warnings,
            "dry_run": False,
        }
    )
    return outcome


def correct(
    vault: Path,
    *,
    proposal_id: str,
    actor: str,
    now: datetime,
    severity: str | None = None,
    retract: bool = False,
    reason_code: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    if retract and severity is not None:
        from .errors import UsageError

        raise UsageError(
            "--severity and --retract are mutually exclusive",
            details={"proposal_id": proposal_id},
        )
    if not retract and severity is None:
        from .errors import UsageError

        raise UsageError(
            "faults correct needs --severity <low|medium|high> or --retract",
            details={"proposal_id": proposal_id},
        )
    if severity is not None and severity not in SEVERITIES:
        raise FaultError(
            language.failure(
                f"مقدار `--severity` باید یکی از {', '.join(SEVERITIES)} باشد",
                "یکی از این مقادیر را بفرستید",
            ),
            code="FAULT_INVALID_SEVERITY",
            details={"severity": severity},
        )
    if reason_code is not None and reason_code not in REASON_CODES:
        raise FaultError(
            language.failure(
                f"مقدار `--reason-code` باید یکی از {', '.join(REASON_CODES)} باشد",
                "یکی از این کدها را بفرستید",
            ),
            code="FAULT_INVALID_REASON_CODE",
            details={"reason_code": reason_code},
        )
    at = now.replace(microsecond=0).isoformat()
    outcome: dict[str, Any] = {}

    def change(document: dict[str, Any]) -> None:
        target = next(
            (
                item
                for item in document.get("proposals") or []
                if isinstance(item, dict)
                and str(item.get("proposal_id")) == str(proposal_id)
            ),
            None,
        )
        if target is None:
            raise FaultError(
                language.failure(
                    f"پیشنهاد ایراد `{proposal_id}` پیدا نشد",
                    "شناسه پیشنهاد را بررسی کنید یا فهرست `faults pending` را ببینید",
                ),
                code="FAULT_PROPOSAL_NOT_FOUND",
                details={"proposal_id": proposal_id},
            )
        if normalize_user(actor) == normalize_user(target.get("subject")):
            raise FaultError(
                language.failure(
                    "شما موضوع این ایراد هستید",
                    "اصلاح یا پس گرفتن ایراد درباره خودتان ممنوع است؛ از ادمین دیگری بخواهید",
                ),
                code="FAULT_SELF_DECISION",
                details={"proposal_id": proposal_id, "actor": actor},
            )
        state = str(target.get("current_state"))
        if state not in ("recorded", "corrected"):
            raise FaultError(
                language.failure(
                    f"پیشنهاد ایراد `{proposal_id}` در وضعیت `{state}` است",
                    "فقط ایراد ثبت‌شده یا اصلاح‌شده را می‌توان اصلاح یا پس گرفت",
                ),
                code="FAULT_CORRECTION_INVALID",
                details={"proposal_id": proposal_id, "state": state},
            )
        latest = _fault_events(vault, proposal_id, str(target["subject"]))
        if not latest:
            raise FaultError(
                language.failure(
                    f"رویداد ایراد ثبت‌شده برای `{proposal_id}` در دفتر توسعه‌دهنده پیدا نشد",
                    "از ادمین بخواهید دفتر ایرادها و رویدادهای متریک را بررسی کند",
                ),
                code="FAULT_CORRECTION_INVALID",
                details={"proposal_id": proposal_id},
            )
        corrects = str(latest[-1].get("event_id"))
        if retract:
            target["current_state"] = "retracted"
            target["current_severity"] = None
            target.setdefault("history", []).append(
                {
                    "at": at,
                    "state": "retracted",
                    "by": actor,
                    "severity": None,
                    "reason_code": reason_code,
                    "corrects_event_id": corrects,
                }
            )
            outcome.update({"state": "retracted", "corrects_event_id": corrects})
            return
        target["current_state"] = "corrected"
        target["current_severity"] = severity
        target.setdefault("history", []).append(
            {
                "at": at,
                "state": "corrected",
                "by": actor,
                "severity": severity,
                "reason_code": reason_code,
                "corrects_event_id": corrects,
            }
        )
        outcome.update({"state": "corrected", "severity": severity, "corrects_event_id": corrects})

    if dry_run:
        proposal = find(vault, proposal_id)
        if proposal is None:
            raise FaultError(
                language.failure(
                    f"پیشنهاد ایراد `{proposal_id}` پیدا نشد",
                    "شناسه پیشنهاد را بررسی کنید یا فهرست `faults pending` را ببینید",
                ),
                code="FAULT_PROPOSAL_NOT_FOUND",
                details={"proposal_id": proposal_id},
            )
        if normalize_user(actor) == normalize_user(proposal.get("subject")):
            raise FaultError(
                language.failure(
                    "شما موضوع این ایراد هستید",
                    "اصلاح یا پس گرفتن ایراد درباره خودتان ممنوع است؛ از ادمین دیگری بخواهید",
                ),
                code="FAULT_SELF_DECISION",
                details={"proposal_id": proposal_id, "actor": actor},
            )
        state = str(proposal.get("current_state"))
        if state not in ("recorded", "corrected"):
            raise FaultError(
                language.failure(
                    f"پیشنهاد ایراد `{proposal_id}` در وضعیت `{state}` است",
                    "فقط ایراد ثبت‌شده یا اصلاح‌شده را می‌توان اصلاح یا پس گرفت",
                ),
                code="FAULT_CORRECTION_INVALID",
                details={"proposal_id": proposal_id, "state": state},
            )
        if not _fault_events(vault, proposal_id, str(proposal["subject"])):
            raise FaultError(
                language.failure(
                    f"رویداد ایراد ثبت‌شده برای `{proposal_id}` در دفتر توسعه‌دهنده پیدا نشد",
                    "از ادمین بخواهید دفتر ایرادها و رویدادهای متریک را بررسی کند",
                ),
                code="FAULT_CORRECTION_INVALID",
                details={"proposal_id": proposal_id},
            )
        return {
            "proposal_id": proposal_id,
            "state": "retracted" if retract else "corrected",
            "severity": None if retract else severity,
            "dry_run": True,
        }

    _write_locked(vault, change)
    proposal = find(vault, proposal_id)
    assert proposal is not None
    event = "fault.retracted" if retract else "fault.corrected"
    try:
        _emit_fault(
            vault,
            event=event,
            proposal=proposal,
            at=at,
            actor=actor,
            severity=severity if not retract else None,
            corrects_event_id=str(outcome.get("corrects_event_id")),
        )
    except Exception as exc:  # noqa: BLE001 - history stands; sync replays
        outcome["warning"] = _operator(f"the correction event failed to append ({exc})")
    outcome.update(
        {
            "proposal_id": proposal_id,
            "state": proposal.get("current_state"),
            "severity": proposal.get("current_severity"),
            "dry_run": False,
        }
    )
    return outcome


# ── Pending ─────────────────────────────────────────────────────────────────


def pending(vault: Path, *, now: datetime | None = None) -> dict[str, Any]:
    """Open, unexpired proposals with the evidence count and deadline."""
    moment = now or datetime.fromisoformat(_now())
    items: list[dict[str, Any]] = []
    for item in proposals(vault):
        if str(item.get("current_state")) != "proposed":
            continue
        if _is_expired(item, now=moment) or _sprint_is_closed(
            vault, str(item.get("proposal_id", "")).split(":", 1)[0]
        ):
            continue
        evidence = item.get("evidence") or {}
        items.append(
            {
                "proposal_id": item.get("proposal_id"),
                "subject": item.get("subject"),
                "type": item.get("type"),
                "severity": item.get("current_severity"),
                "evidence_count": _int(evidence.get("occurrence_count"), 0),
                "consecutive_sprints": evidence.get("consecutive_sprints"),
                "proposed_at": item.get("proposed_at"),
                "deadline_at": item.get("deadline_at"),
            }
        )
    items.sort(key=lambda item: str(item.get("proposal_id")))
    return {"items": items, "count": len(items)}
