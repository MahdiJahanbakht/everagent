"""Deterministic deduplication: corpus, scoring, resolution, and the log.

The helper owns every number here. The model never scores a candidate, never
chooses a label, and never decides whether a task is settled: it relays what
this module computed.

The rules are decision ticket #7:

* normalize with NFKC, lowercase, punctuation stripping, whitespace collapse,
  and a small English/Persian stopword list; no stemming;
* ``title_score`` is Jaccard, ``cause_score`` is the overlap coefficient, and
  ``score = 0.6*title + 0.3*cause + 0.1*assignee``;
* a candidate shows on an exact title, ``title_score >= 0.6``, at least three
  shared distinctive title+cause tokens with the same assignee, or a hard
  collision;
* labels are ``likely duplicate``, ``possible``, and ``same-key``;
* a hard collision always escalates and a developer never resolves it alone.

The dedup log is append-only and tamper-evident. It lives at
``01_Sprints/<Sprint>/planning/dedup-log.md`` and chains entries from
``GENESIS`` with ``prev_hash``/``entry_hash``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import frontmatter
import yaml

from . import atomic
from .errors import TaskError
from .transports.jira import JiraTransport, JiraUnavailable

LOG_RELATIVE = "01_Sprints/{sprint}/planning/dedup-log.md"
LOG_PREFIX = "D-"
GENESIS = "GENESIS"
LOG_SCHEMA_VERSION = 1
LOG_TEMPLATE_VERSION = 1

CONFIG_RELATIVE = "config.yaml"
CURRENT_SPRINT_DRAFTS = "01_Sprints/{sprint}/drafts"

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

_TITLE_WEIGHT = 0.6
_CAUSE_WEIGHT = 0.3
_ASSIGNEE_WEIGHT = 0.1
_TITLE_THRESHOLD = 0.6
_LIKELY_THRESHOLD = 0.8
_SHARED_TOKEN_MIN = 3
_JIRA_LOOKBACK_DAYS = 90
_JIRA_MAX_RESULTS = 50
_MAX_CANDIDATES = 3
_MAX_QUERY_TOKENS = 5

_DONE_STATUS_NAMES = {
    "done",
    "closed",
    "resolved",
    "cancelled",
    "canceled",
    "rejected",
    "won't do",
    "wont do",
    "won't fix",
    "wont fix",
}

_WORD = re.compile(r"[^\w]+", re.UNICODE)
_SPACE = re.compile(r"\s+")
_PUNCTUATION = re.compile(r"[^\w\s]+", re.UNICODE)


# ── Configuration ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class DedupConfig:
    """The ``dedup`` block of ``config.yaml``; absent keys use these defaults."""

    title_weight: float = _TITLE_WEIGHT
    cause_weight: float = _CAUSE_WEIGHT
    assignee_weight: float = _ASSIGNEE_WEIGHT
    title_threshold: float = _TITLE_THRESHOLD
    likely_threshold: float = _LIKELY_THRESHOLD
    shared_token_min: int = _SHARED_TOKEN_MIN
    stopwords: frozenset[str] = DEFAULT_STOPWORDS
    jira_lookback_days: int = _JIRA_LOOKBACK_DAYS
    jira_max_results: int = _JIRA_MAX_RESULTS
    max_candidates: int = _MAX_CANDIDATES
    max_query_tokens: int = _MAX_QUERY_TOKENS


DEFAULT_CONFIG = DedupConfig()


def config_from_mapping(block: Any) -> DedupConfig:
    """Read a ``dedup:`` block, keeping defaults for what is absent."""
    if block is None:
        return DEFAULT_CONFIG
    if not isinstance(block, Mapping):
        raise TaskError(
            "dedup config must be a mapping",
            code="INVALID_CONFIG",
            details={"field": "dedup", "value": block},
        )
    weights = block.get("weights")
    if weights is not None and not isinstance(weights, Mapping):
        raise TaskError(
            "dedup.weights must be a mapping",
            code="INVALID_CONFIG",
            details={"field": "dedup.weights", "value": weights},
        )
    weights = weights if isinstance(weights, Mapping) else {}
    stopwords = block.get("stopwords")
    if stopwords is None:
        stopwords_set = DEFAULT_STOPWORDS
    elif isinstance(stopwords, (list, tuple, set)):
        stopwords_set = frozenset(
            str(item).strip().lower() for item in stopwords if str(item).strip()
        ) | DEFAULT_STOPWORDS
    else:
        raise TaskError(
            "dedup.stopwords must be a list",
            code="INVALID_CONFIG",
            details={"field": "dedup.stopwords", "value": stopwords},
        )

    def number(source: Mapping[str, Any], key: str, default: float) -> float:
        value = source.get(key)
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TaskError(
                f"dedup value {key!r} must be a number",
                code="INVALID_CONFIG",
                details={"field": f"dedup.{key}", "value": value},
            )
        return float(value)

    def positive_int(key: str, default: int) -> int:
        value = block.get(key)
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise TaskError(
                f"dedup value {key!r} must be a positive integer",
                code="INVALID_CONFIG",
                details={"field": f"dedup.{key}", "value": value},
            )
        return value

    return DedupConfig(
        title_weight=number(weights, "title", _TITLE_WEIGHT),
        cause_weight=number(weights, "cause", _CAUSE_WEIGHT),
        assignee_weight=number(weights, "assignee", _ASSIGNEE_WEIGHT),
        title_threshold=number(block, "title_threshold", _TITLE_THRESHOLD),
        likely_threshold=number(block, "likely_threshold", _LIKELY_THRESHOLD),
        shared_token_min=positive_int("shared_token_min", _SHARED_TOKEN_MIN),
        stopwords=stopwords_set,
        jira_lookback_days=positive_int("jira_lookback_days", _JIRA_LOOKBACK_DAYS),
        jira_max_results=positive_int("jira_max_results", _JIRA_MAX_RESULTS),
        max_candidates=positive_int("max_candidates", _MAX_CANDIDATES),
        max_query_tokens=positive_int("max_query_tokens", _MAX_QUERY_TOKENS),
    )


def load_config(vault: Path, config_path: str | Path | None = None) -> DedupConfig:
    """Read ``dedup:`` from the same ``config.yaml`` the capacity helper uses."""
    from . import capacity as capacity_engine

    path = capacity_engine.resolve_config_path(vault, config_path)
    if path is None:
        return DEFAULT_CONFIG
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise TaskError(
            f"cannot read dedup config {path}: {exc}",
            code="INVALID_CONFIG",
            details={"path": str(path)},
        ) from exc
    if not isinstance(raw, Mapping):
        raise TaskError(
            f"dedup config {path} must be a mapping",
            code="INVALID_CONFIG",
            details={"path": str(path)},
        )
    return config_from_mapping(raw.get("dedup"))


# ── Normalization and scoring ───────────────────────────────────────────────


def normalize_text(value: Any, stopwords: Iterable[str] | None = None) -> str:
    """NFKC, lowercase, punctuation stripped, whitespace collapsed, no stemming."""
    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    words = stopwords if stopwords is not None else DEFAULT_STOPWORDS
    text = _PUNCTUATION.sub(" ", text)
    tokens = [token for token in _SPACE.split(text) if token]
    kept = [token for token in tokens if token not in words]
    return " ".join(kept)


def tokenize(value: Any, stopwords: Iterable[str] | None = None) -> tuple[str, ...]:
    normalized = normalize_text(value, stopwords)
    return tuple(token for token in normalized.split(" ") if token)


def _score_token_sets(title_tokens: set[str], cause_tokens: set[str], summary_tokens: set[str]) -> tuple[float, float, list[str], int]:
    shared_title = title_tokens & summary_tokens
    shared_cause = cause_tokens & summary_tokens
    union = title_tokens | summary_tokens
    title_score = len(shared_title) / len(union) if union else 0.0
    smaller = min(len(cause_tokens), len(summary_tokens))
    cause_score = len(shared_cause) / smaller if smaller else 0.0
    shared = sorted(shared_title | shared_cause)
    return title_score, cause_score, shared, len(shared)


def scores(
    title: Any,
    cause: Any,
    summary: Any,
    *,
    assignee_match: int,
    config: DedupConfig | None = None,
) -> dict[str, Any]:
    """The exact weighted score for one pair."""
    config = config or DEFAULT_CONFIG
    title_tokens = set(tokenize(title, config.stopwords))
    cause_tokens = set(tokenize(cause, config.stopwords))
    summary_tokens = set(tokenize(summary, config.stopwords))
    title_score, cause_score, shared, shared_count = _score_token_sets(
        title_tokens, cause_tokens, summary_tokens
    )
    score = (
        config.title_weight * title_score
        + config.cause_weight * cause_score
        + config.assignee_weight * (1 if assignee_match else 0)
    )
    return {
        "title_score": round(title_score, 6),
        "cause_score": round(cause_score, 6),
        "assignee_match": 1 if assignee_match else 0,
        "score": round(score, 6),
        "shared": shared,
        "shared_count": shared_count,
    }


def evaluate(
    title: Any,
    cause: Any,
    summary: Any,
    *,
    assignee_match: int,
    hard_collision: bool = False,
    config: DedupConfig | None = None,
) -> dict[str, Any]:
    """Whether a pair is shown, its label, and the human reason."""
    config = config or DEFAULT_CONFIG
    computed = scores(
        title, cause, summary, assignee_match=assignee_match, config=config
    )
    normalized_title = normalize_text(title, config.stopwords)
    normalized_summary = normalize_text(summary, config.stopwords)
    exact = bool(normalized_title) and normalized_title == normalized_summary
    same_assignee_rule = (
        assignee_match == 1 and computed["shared_count"] >= config.shared_token_min
    )
    shown = bool(
        exact
        or computed["title_score"] >= config.title_threshold
        or same_assignee_rule
        or hard_collision
    )
    if hard_collision:
        label = "same-key"
    elif exact or computed["score"] >= config.likely_threshold:
        label = "likely duplicate"
    elif shown:
        label = "possible"
    else:
        label = None

    reasons: list[str] = []
    if exact:
        reasons.append("exact title")
    if computed["shared"]:
        reasons.append("shares " + ", ".join(computed["shared"][:5]))
    if assignee_match:
        reasons.append("same assignee")
    if hard_collision:
        reasons.append("hard collision")
    return {
        **computed,
        "exact": exact,
        "shown": shown,
        "label": label,
        "why": " · ".join(reasons) or "similar summary",
    }


def _closed(candidate: Mapping[str, Any]) -> bool:
    return bool(candidate.get("closed") or candidate.get("_closed"))


def _updated_epoch(candidate: Mapping[str, Any]) -> float:
    value = candidate.get("updated") or candidate.get("_updated")
    if not value:
        return 0.0
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if parsed.tzinfo is None:
        return parsed.timestamp()
    return parsed.timestamp()


def rank_candidates(
    candidates: Iterable[Mapping[str, Any]], config: DedupConfig | None = None
) -> list[dict[str, Any]]:
    """Score desc, then open over closed, then newer; keep at most three."""
    config = config or DEFAULT_CONFIG
    values = [dict(item) for item in candidates if item.get("shown", True)]

    def sort_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
        return (
            -float(item.get("score") or 0.0),
            1 if _closed(item) else 0,
            -_updated_epoch(item),
            str(item.get("key") or ""),
        )

    values.sort(key=sort_key)
    hard = [item for item in values if item.get("hard_collision") or item.get("_hard")]
    hard_ids = {id(item) for item in hard}
    soft = [item for item in values if id(item) not in hard_ids]
    chosen = hard[: config.max_candidates]
    for item in soft:
        if len(chosen) >= config.max_candidates:
            break
        chosen.append(item)
    chosen.sort(key=sort_key)
    return chosen


def public_candidate(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """The ten fields the Draft schema stores for a candidate."""
    return {
        "key": candidate.get("key"),
        "summary": candidate.get("summary"),
        "source": candidate.get("source"),
        "task_id": candidate.get("task_id"),
        "status": candidate.get("status"),
        "assignee": candidate.get("assignee"),
        "sprint": candidate.get("sprint"),
        "score": candidate.get("score"),
        "why": candidate.get("why"),
        "label": candidate.get("label"),
    }


# ── Ready gate ──────────────────────────────────────────────────────────────


def blocking_reasons(task: Mapping[str, Any]) -> list[str]:
    """Why this task cannot become ``ready`` yet, in stable order."""
    reasons: list[str] = []
    status = task.get("dedup_status")
    if status == "needs_clarification":
        reasons.append("dedup_needs_clarification")
    elif status == "escalated":
        reasons.append("dedup_escalated")
    elif status != "clear":
        reasons.append("dedup_not_settled")
    candidates = task.get("dedup_candidates")
    if isinstance(candidates, list) and candidates:
        if task.get("dedup_resolution") is None:
            reasons.append("dedup_candidate_unresolved")
    return reasons


def settled(task: Mapping[str, Any]) -> bool:
    return not blocking_reasons(task)


# ── Dedup log: ids, hashing, loading, appending ─────────────────────────────


def log_path(vault: Path, sprint: str) -> Path:
    return Path(vault) / LOG_RELATIVE.format(sprint=sprint)


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def entry_digest(entry: Mapping[str, Any]) -> str:
    payload = {key: value for key, value in entry.items() if key != "entry_hash"}
    return "sha256:" + hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def verify_chain(entries: Sequence[Mapping[str, Any]]) -> bool:
    previous = GENESIS
    for entry in entries:
        if not isinstance(entry, Mapping):
            return False
        if entry.get("prev_hash") != previous:
            return False
        if entry.get("entry_hash") != entry_digest(entry):
            return False
        previous = str(entry.get("entry_hash"))
    return True


def _format_id(number: int) -> str:
    return f"{LOG_PREFIX}{number:04d}"


def _next_number(entries: Sequence[Mapping[str, Any]]) -> int:
    highest = 0
    for entry in entries:
        identifier = str(entry.get("log_id") or "")
        if identifier.startswith(LOG_PREFIX):
            tail = identifier[len(LOG_PREFIX) :]
            if tail.isdigit():
                highest = max(highest, int(tail))
    return highest + 1


def empty_log(sprint: str, sprint_number: int | None, *, at: str) -> dict[str, Any]:
    return {
        "schema_version": LOG_SCHEMA_VERSION,
        "template_version": LOG_TEMPLATE_VERSION,
        "sprint": sprint,
        "sprint_number": sprint_number,
        "next_log_id": _format_id(1),
        "entries": [],
        "created_at": at,
        "updated_at": at,
    }


def load_log(vault: Path, sprint: str, *, sprint_number: int | None = None) -> dict[str, Any]:
    """Read and verify the log; a broken chain is an integrity error."""
    path = log_path(vault, sprint)
    if not path.is_file():
        return empty_log(sprint, sprint_number, at=datetime.now().astimezone().replace(microsecond=0).isoformat())
    try:
        document = frontmatter.loads(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise TaskError(
            f"the dedup log at {path} is unreadable",
            code="DEDUP_LOG_CORRUPT",
            details={"path": str(path), "error": str(exc)},
        ) from exc
    metadata = document.metadata if isinstance(document.metadata, dict) else {}
    entries = metadata.get("entries")
    if not isinstance(entries, list):
        raise TaskError(
            f"the dedup log at {path} has no entries list",
            code="DEDUP_LOG_CORRUPT",
            details={"path": str(path)},
        )
    if not verify_chain(entries):
        raise TaskError(
            "the dedup log hash chain is broken; an entry was edited or removed",
            code="DEDUP_LOG_CORRUPT",
            details={"path": str(path), "reason": "hash_chain"},
        )
    metadata.setdefault("schema_version", LOG_SCHEMA_VERSION)
    metadata.setdefault("template_version", LOG_TEMPLATE_VERSION)
    metadata.setdefault("sprint", sprint)
    metadata.setdefault("sprint_number", sprint_number)
    metadata["entries"] = [dict(entry) for entry in entries]
    return metadata


def _compact_line(entry: Mapping[str, Any]) -> str:
    corpus = entry.get("corpus") or {}
    candidate_label = "no candidates" if not entry.get("candidates") else f"{len(entry['candidates'])} candidate(s)"
    return (
        f"{entry.get('log_id')} | {entry.get('task_id')} | {candidate_label} | "
        f"jira {corpus.get('jira_results', 0)} · drafts {corpus.get('draft_tasks', 0)} · "
        f"requests {corpus.get('requests', 0)} | {entry.get('status')} | "
        f"{entry.get('decided_by')} | {entry.get('at')}"
    )


def render_log(metadata: Mapping[str, Any]) -> str:
    """Render the generated body; frontmatter stays canonical."""
    entries = [entry for entry in metadata.get("entries") or [] if isinstance(entry, Mapping)]
    lines = [
        f"# Dedup Log — {metadata.get('sprint')}",
        "",
        "> Append-only. Corrections are new entries, never edits. Admin-only.",
        "> One entry per task search or decision. Generated from frontmatter by the dedup helper.",
        "",
        "## Entries",
        "",
    ]
    if not entries:
        lines.extend(["_No entries yet._", ""])
    for entry in entries:
        token = entry.get("decision") or entry.get("status")
        lines.append(f"### {entry.get('log_id')} · {entry.get('task_id')} · {token}")
        lines.append("")
        if entry.get("mode") == "compact":
            lines.append(_compact_line(entry))
        else:
            visible = {key: value for key, value in entry.items() if key != "entry_hash"}
            lines.append("```yaml")
            lines.append(
                yaml.safe_dump(
                    visible, sort_keys=False, allow_unicode=True, default_flow_style=False
                ).rstrip()
            )
            lines.append("```")
        lines.append("")
    lines.extend(
        [
            "## Metrics captured",
            "",
            "- This log is audit data, not a metrics store. It feeds `intake.dedup_clarified`",
            "  and `intake.dedup_escalated` on the task's metrics log.",
            "- No titles, candidate summaries, or rationale text enter the metrics log; only ids,",
            "  counts, decision enums, and timestamps.",
            "",
        ]
    )
    return "\n".join(lines)


def write_log(vault: Path, metadata: Mapping[str, Any]) -> Path:
    path = log_path(vault, str(metadata.get("sprint")))
    front = yaml.safe_dump(
        dict(metadata), sort_keys=False, allow_unicode=True, default_flow_style=False
    )
    atomic.atomic_write_text(path, f"---\n{front}---\n\n{render_log(metadata)}")
    return path


def append_entry(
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
    at: str | None = None,
    query: str | None = None,
    corpus: Mapping[str, Any] | None = None,
    candidates: Sequence[Mapping[str, Any]] | None = None,
    rationale: str | None = None,
    escalation: Mapping[str, Any] | None = None,
    resulting_jira_key: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Append one entry and return ``(entry, full log metadata)``.

    Compact when the search found nothing and no decision is needed; full when
    candidates or an escalation exist.
    """
    timestamp = at or datetime.now().astimezone().replace(microsecond=0).isoformat()
    metadata = load_log(vault, sprint, sprint_number=sprint_number)
    entries = metadata["entries"]
    public = [public_candidate(item) for item in candidates or []]
    compact = not public and status == "clear" and not (escalation or {}).get("triggered")
    entry: dict[str, Any] = {
        "log_id": _format_id(_next_number(entries)),
        "mode": "compact" if compact else "full",
        "action": action,
        "at": timestamp,
        "developer": developer,
        "task_id": task.get("id"),
        "task_title": task.get("title"),
        "query": None if compact else query,
        "corpus": {
            "jira_results": int((corpus or {}).get("jira_results") or 0),
            "draft_tasks": int((corpus or {}).get("draft_tasks") or 0),
            "requests": int((corpus or {}).get("requests") or 0),
        },
        "candidates": [] if compact else public,
        "status": status,
        "decision": decision,
        "decided_by": actor,
        "decided_at": timestamp,
        "rationale": None if compact else rationale,
        "escalation": {
            "triggered": bool((escalation or {}).get("triggered")),
            "reason": (escalation or {}).get("reason"),
            "manager": (escalation or {}).get("manager"),
            "manager_decision": (escalation or {}).get("manager_decision"),
        },
        "resulting_jira_key": None if compact else resulting_jira_key,
        "prev_hash": entries[-1]["entry_hash"] if entries else GENESIS,
    }
    entry["entry_hash"] = entry_digest(entry)
    entries.append(entry)
    metadata["next_log_id"] = _format_id(_next_number(entries))
    metadata["updated_at"] = timestamp
    write_log(vault, metadata)
    return entry, metadata


def find_entries(metadata: Mapping[str, Any], task_id: str) -> list[dict[str, Any]]:
    return [
        dict(entry)
        for entry in metadata.get("entries") or []
        if isinstance(entry, Mapping) and str(entry.get("task_id")) == str(task_id)
    ]


def last_entry(metadata: Mapping[str, Any], task_id: str) -> dict[str, Any] | None:
    found = find_entries(metadata, task_id)
    return found[-1] if found else None


def _candidate_signature(candidates: Sequence[Mapping[str, Any]]) -> list[tuple[Any, Any, Any]]:
    return [
        (item.get("key"), item.get("source"), item.get("score"))
        for item in candidates
    ]


def matching_search_entry(
    metadata: Mapping[str, Any],
    *,
    task_id: str,
    status: str,
    candidates: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Reuse the last identical search entry so a retry is idempotent."""
    entry = last_entry(metadata, task_id)
    if entry is None or entry.get("action") != "search" or entry.get("status") != status:
        return None
    if _candidate_signature(entry.get("candidates") or []) != _candidate_signature(candidates):
        return None
    return entry


# ── Corpus ──────────────────────────────────────────────────────────────────


@dataclass
class CorpusResult:
    status: str
    reason: str | None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    hard_collision: bool = False
    hard_keys: list[str] = field(default_factory=list)
    query: str | None = None
    counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    jira_error: str | None = None

    def to_data(self) -> dict[str, Any]:
        return {
            "dedup_status": self.status,
            "dedup_reason": self.reason,
            "candidates": self.candidates,
            "hard_collision": self.hard_collision,
            "hard_keys": self.hard_keys,
            "query": self.query,
            "corpus": self.counts,
            "jira_error": self.jira_error,
        }


class FixtureTransport:
    """Offline transport for tests: the same search/get surface as Jira."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.document = json.loads(self.path.read_text(encoding="utf-8"))

    def search(self, jql: str, limit: int = 10) -> dict[str, Any]:
        if self.document.get("unavailable"):
            raise JiraUnavailable("fixture: Jira is unavailable")
        issues = list(self.document.get("issues") or [])[: max(1, int(limit))]
        return {
            "total": int(self.document.get("total", len(self.document.get("issues") or []))),
            "start_at": 0,
            "max_results": limit,
            "issues": issues,
        }

    def get_issue(self, key: str) -> dict[str, Any]:
        if self.document.get("unavailable"):
            raise JiraUnavailable("fixture: Jira is unavailable")
        for issue in self.document.get("issues") or []:
            if str(issue.get("key")) == str(key):
                return issue
        raise JiraUnavailable(f"fixture: {key} is not found")


def transport_for(env: Mapping[str, str] | None = None) -> Any:
    source = env if env is not None else os.environ
    fixture = source.get("TASK_JIRA_FIXTURE")
    if fixture:
        return FixtureTransport(fixture)
    return JiraTransport()


def _load_raw_config(vault: Path, config_path: str | Path | None = None) -> dict[str, Any]:
    from . import capacity as capacity_engine

    path = capacity_engine.resolve_config_path(vault, config_path)
    if path is None:
        return {}
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return dict(raw) if isinstance(raw, Mapping) else {}


def project_key(vault: Path, config_path: str | Path | None = None) -> str | None:
    raw = _load_raw_config(vault, config_path)
    jira = raw.get("jira")
    if not isinstance(jira, Mapping):
        return None
    keys = jira.get("project_keys")
    if isinstance(keys, str):
        values = [part.strip() for part in keys.split(",") if part.strip()]
    elif isinstance(keys, (list, tuple)):
        values = [str(part).strip() for part in keys if str(part).strip()]
    else:
        values = []
    return values[0] if len(values) == 1 else None


def _aliases(vault: Path) -> dict[str, str]:
    """Map Jira handles, display names, and email locals to the MM username."""
    path = Path(vault) / "00_Agent_System/team-mapping.yaml"
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    aliases: dict[str, str] = {}
    for entry in raw.get("developers") or []:
        if not isinstance(entry, Mapping):
            continue
        username = str(entry.get("mattermost_username") or "").strip().lower()
        if not username:
            continue
        aliases[username] = username
        for key in ("jira_username", "gitlab_username"):
            value = str(entry.get(key) or "").strip().lower()
            if value:
                aliases.setdefault(value, username)
        name = str(entry.get("name") or "").strip().lower()
        if name:
            aliases.setdefault(name, username)
    return aliases


def _text(value: Any) -> str | None:
    return str(value) if value is not None and str(value).strip() else None


def _status_fields(fields: Mapping[str, Any]) -> tuple[str | None, str | None]:
    status = fields.get("status")
    name = None
    category = None
    if isinstance(status, Mapping):
        name = _text(status.get("name"))
        status_category = status.get("statusCategory")
        if isinstance(status_category, Mapping):
            category = _text(status_category.get("key") or status_category.get("name"))
        category = category or _text(status.get("category"))
    else:
        name = _text(status)
    explicit_category = _text(fields.get("statusCategory"))
    if isinstance(fields.get("status_category"), Mapping):
        explicit_category = _text(
            fields["status_category"].get("key") or fields["status_category"].get("name")
        )
    return name, (category or explicit_category)


def _assignee_fields(fields: Mapping[str, Any], aliases: Mapping[str, str]) -> tuple[str | None, str | None]:
    raw = fields.get("assignee") or fields.get("assignee_name")
    display = None
    username = None
    if isinstance(raw, Mapping):
        display = _text(raw.get("displayName") or raw.get("name") or raw.get("emailAddress"))
        for key in ("name", "key", "emailAddress", "accountId"):
            value = _text(raw.get(key))
            if value and value.lower() in aliases:
                username = aliases[value.lower()]
                break
        if username is None:
            for key in ("name", "displayName", "emailAddress"):
                value = _text(raw.get(key))
                if value and value.lower() in aliases:
                    username = aliases[value.lower()]
                    break
    else:
        display = _text(raw)
        if display and display.lower() in aliases:
            username = aliases[display.lower()]
    return username, display or username


def _sprint_fields(fields: Mapping[str, Any]) -> str | None:
    raw = fields.get("sprint")
    if isinstance(raw, Mapping):
        return _text(raw.get("name"))
    if isinstance(raw, list):
        for item in reversed(raw):
            if isinstance(item, Mapping) and _text(item.get("name")):
                return _text(item.get("name"))
            if isinstance(item, str) and item.strip():
                return item.strip()
        return None
    return _text(raw)


def _parse_issue(issue: Mapping[str, Any], aliases: Mapping[str, str]) -> dict[str, Any] | None:
    key = _text(issue.get("key") or issue.get("issue_key") or issue.get("id"))
    if not key:
        return None
    fields = issue.get("fields")
    fields = fields if isinstance(fields, Mapping) else issue
    status_name, status_category = _status_fields(fields)
    closed = (status_category or "").lower() == "done" or (
        status_name or ""
    ).strip().lower() in _DONE_STATUS_NAMES
    assignee_user, assignee_display = _assignee_fields(fields, aliases)
    project = fields.get("project")
    project_key_value = (
        _text(project.get("key")) if isinstance(project, Mapping) else _text(project)
    )
    return {
        "key": key,
        "summary": _text(fields.get("summary")) or "",
        "status": status_name or ("Done" if closed else None),
        "closed": closed,
        "assignee": assignee_user,
        "assignee_display": assignee_display,
        "sprint": _sprint_fields(fields),
        "updated": _text(fields.get("updated") or fields.get("updated_at")),
        "issue_type": _text(
            fields.get("issuetype", {}).get("name")
            if isinstance(fields.get("issuetype"), Mapping)
            else fields.get("issuetype")
        ),
        "project": project_key_value,
    }


def _build_query(project: str, title: str, cause: str, config: DedupConfig) -> str:
    tokens: list[str] = []
    for token in tokenize(title, config.stopwords) + tokenize(cause, config.stopwords):
        if token not in tokens:
            tokens.append(token)
        if len(tokens) >= config.max_query_tokens:
            break
    clauses = [f'project = {project}', "issuetype not in (Sub-task, Epic)"]
    clauses.append(f'(statusCategory != Done OR updated >= "-{config.jira_lookback_days}d")')
    if tokens:
        quoted = " OR ".join('summary ~ "' + token.replace('"', '\\"') + '"' for token in tokens)
        clauses.append(f"({quoted})")
    return " AND ".join(clauses)


def _read_drafts(vault: Path, sprint: str) -> list[dict[str, Any]]:
    directory = Path(vault) / CURRENT_SPRINT_DRAFTS.format(sprint=sprint)
    if not directory.is_dir():
        return []
    drafts: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.md")):
        try:
            document = frontmatter.loads(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(document.metadata, dict):
            continue
        metadata = dict(document.metadata)
        metadata.setdefault("developer", path.stem)
        metadata["_path"] = str(path)
        drafts.append(metadata)
    return drafts


def _task_is_active(task: Mapping[str, Any]) -> bool:
    return task.get("state") != "cancelled"


def _candidate_base(
    *,
    key: str,
    summary: str,
    source: str,
    task_id: str | None,
    status: str | None,
    assignee: str | None,
    sprint: str | None,
    closed: bool,
    updated: str | None,
    assignee_match: int,
    title: str,
    cause: str,
    config: DedupConfig,
    hard_reason: str | None = None,
) -> dict[str, Any] | None:
    evaluated = evaluate(
        title,
        cause,
        summary,
        assignee_match=assignee_match,
        hard_collision=bool(hard_reason),
        config=config,
    )
    if not evaluated["shown"]:
        return None
    return {
        "key": key,
        "summary": summary,
        "source": source,
        "task_id": task_id,
        "status": status,
        "assignee": assignee,
        "sprint": sprint,
        "score": evaluated["score"],
        "why": hard_reason or evaluated["why"],
        "label": evaluated["label"],
        "closed": closed,
        "updated": updated,
        "hard_collision": bool(hard_reason),
        "show": True,
    }


def _assignee_match(candidate_assignee: str | None, task_assignee: str | None) -> int:
    if not candidate_assignee or not task_assignee:
        return 0
    return 1 if str(candidate_assignee).strip().lower() == str(task_assignee).strip().lower() else 0


def search_corpus(
    vault: Path,
    *,
    sprint: str,
    sprint_number: int | None,
    developer: str,
    task: Mapping[str, Any],
    config: DedupConfig | None = None,
    env: Mapping[str, str] | None = None,
    config_path: str | Path | None = None,
    transport: Any | None = None,
) -> CorpusResult:
    """Search Jira, current-sprint Drafts, and peer requests for one task."""
    config = config or load_config(vault, config_path)
    title = str(task.get("title") or "")
    cause = str(task.get("cause") or "")
    task_assignee = str(task.get("assignee") or developer)
    warnings: list[str] = []
    aliases = _aliases(vault)

    drafts = _read_drafts(vault, sprint)
    draft_tasks = sum(
        1
        for draft in drafts
        for item in draft.get("tasks") or []
        if isinstance(item, Mapping) and _task_is_active(item)
    )
    request_count = sum(
        1
        for draft in drafts
        for item in draft.get("requests") or []
        if isinstance(item, Mapping) and item.get("state") != "cancelled"
    )

    key_references: dict[str, list[dict[str, str]]] = {}
    for draft in drafts:
        owner = str(draft.get("developer") or "")
        for item in draft.get("tasks") or []:
            if not isinstance(item, Mapping) or not _task_is_active(item):
                continue
            jira = item.get("jira")
            key = None
            if isinstance(jira, Mapping):
                key = _text(jira.get("key"))
            if key:
                key_references.setdefault(key, []).append(
                    {"developer": owner, "task_id": str(item.get("id") or "")}
                )

    task_jira = task.get("jira") if isinstance(task.get("jira"), Mapping) else {}
    task_key = _text(task_jira.get("key"))
    self_hard: str | None = None
    if task_key:
        own_refs = [
            ref
            for ref in key_references.get(task_key, [])
            if str(ref["task_id"]) != str(task.get("id"))
        ]
        if own_refs:
            ref = own_refs[0]
            self_hard = (
                f"same-key: {task_key} is already referenced by "
                f"{ref['developer']}/{ref['task_id']}"
            )

    jira_issues: list[dict[str, Any]] = []
    jira_error: str | None = None
    query: str | None = None
    jira_total = 0
    project = project_key(vault, config_path)
    if project is None:
        jira_error = "no_project"
        warnings.append(
            "dedup cannot clear: exactly one Jira project key must be configured"
        )
    else:
        query = _build_query(project, title, cause, config)
        client = transport if transport is not None else transport_for(env)
        try:
            result = client.search(query, limit=config.jira_max_results)
            raw_issues = result.get("issues") or []
            jira_total = int(result.get("total") or len(raw_issues))
            if jira_total > len(raw_issues):
                warnings.append(
                    "Jira returned a capped result; the candidate list is a ranked sample, "
                    "not proof that no duplicate exists"
                )
            for issue in raw_issues:
                if isinstance(issue, Mapping):
                    parsed = _parse_issue(issue, aliases)
                    if parsed:
                        jira_issues.append(parsed)
        except JiraUnavailable as exc:
            jira_error = str(exc)
            warnings.append(
                "Jira is unavailable, so dedup cannot be completed; the task is held "
                "as needs_clarification and never marked clear"
            )
        except Exception as exc:  # an unstructured transport failure is not "no matches"
            jira_error = f"{type(exc).__name__}: {exc}"
            warnings.append(
                "Jira returned an unusable result, so dedup cannot be completed; the task "
                "is held as needs_clarification"
            )

    candidates: list[dict[str, Any]] = []
    for issue in jira_issues:
        references = key_references.get(issue["key"]) or []
        cross = [ref for ref in references if ref["developer"] != developer]
        hard_reason = None
        if cross:
            ref = cross[0]
            hard_reason = (
                f"same-key: {issue['key']} is already referenced by "
                f"{ref['developer']}/{ref['task_id']}"
            )
        candidate = _candidate_base(
            key=issue["key"],
            summary=issue["summary"],
            source="jira",
            task_id=None,
            status=issue["status"],
            assignee=issue["assignee"] or issue["assignee_display"],
            sprint=issue["sprint"],
            closed=issue["closed"],
            updated=issue["updated"],
            assignee_match=_assignee_match(issue["assignee"] or issue["assignee_display"], task_assignee),
            title=title,
            cause=cause,
            config=config,
            hard_reason=hard_reason,
        )
        if candidate is not None:
            candidates.append(candidate)

    for draft in drafts:
        owner = str(draft.get("developer") or "")
        draft_sprint = _text(draft.get("sprint")) or sprint
        for item in draft.get("tasks") or []:
            if not isinstance(item, Mapping) or not _task_is_active(item):
                continue
            if owner == developer and str(item.get("id")) == str(task.get("id")):
                continue
            assignee = _text(item.get("assignee"))
            evaluated = evaluate(
                title,
                cause,
                item.get("title"),
                assignee_match=_assignee_match(assignee, task_assignee),
                config=config,
            )
            hard_reason = None
            if owner != developer and (
                evaluated["exact"] or evaluated["score"] >= config.likely_threshold
            ):
                hard_reason = (
                    f"same-key: strong cross-developer Draft match "
                    f"({owner}/{item.get('id')})"
                )
            candidate = _candidate_base(
                key=str(item.get("id") or ""),
                summary=str(item.get("title") or ""),
                source="draft",
                task_id=str(item.get("id") or "") or None,
                status=_text(item.get("state")),
                assignee=assignee,
                sprint=draft_sprint,
                closed=False,
                updated=_text(item.get("updated_at")),
                assignee_match=_assignee_match(assignee, task_assignee),
                title=title,
                cause=cause,
                config=config,
                hard_reason=hard_reason,
            )
            if candidate is not None:
                candidates.append(candidate)
        for request in draft.get("requests") or []:
            if not isinstance(request, Mapping) or request.get("state") == "cancelled":
                continue
            assignee = _text(request.get("target"))
            evaluated = evaluate(
                title,
                cause,
                request.get("title"),
                assignee_match=_assignee_match(assignee, task_assignee),
                config=config,
            )
            hard_reason = None
            if owner != developer and (
                evaluated["exact"] or evaluated["score"] >= config.likely_threshold
            ):
                hard_reason = (
                    f"same-key: strong cross-developer request match "
                    f"({owner}/{request.get('id')})"
                )
            candidate = _candidate_base(
                key=str(request.get("id") or ""),
                summary=str(request.get("title") or ""),
                source="request",
                task_id=str(request.get("id") or "") or None,
                status=_text(request.get("state")),
                assignee=assignee,
                sprint=draft_sprint,
                closed=False,
                updated=_text(request.get("updated_at")),
                assignee_match=_assignee_match(assignee, task_assignee),
                title=title,
                cause=cause,
                config=config,
                hard_reason=hard_reason,
            )
            if candidate is not None:
                candidates.append(candidate)

    ranked = rank_candidates(candidates, config)
    public = [public_candidate(item) for item in ranked]
    hard = [item for item in ranked if item.get("hard_collision")]
    hard_keys = [str(item.get("key")) for item in hard]

    if jira_error is not None:
        status, reason = "needs_clarification", "jira_unavailable"
    elif hard or self_hard:
        status, reason = "escalated", "hard_collision"
    elif public:
        status, reason = "needs_clarification", None
    else:
        status, reason = "clear", None

    return CorpusResult(
        status=status,
        reason=reason,
        candidates=public,
        hard_collision=bool(hard or self_hard),
        hard_keys=([task_key] if self_hard and task_key else []) + hard_keys,
        query=query,
        counts={
            "jira_results": jira_total,
            "draft_tasks": draft_tasks,
            "requests": request_count,
        },
        warnings=warnings,
        jira_error=jira_error,
    )


# ── Issue lookup for update validation ──────────────────────────────────────


def issue_for_key(
    vault: Path,
    key: str,
    *,
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    transport: Any | None = None,
) -> dict[str, Any] | None:
    """Read one issue for update validation; ``None`` when it is not structured."""
    client = transport if transport is not None else transport_for(env)
    try:
        issue = client.get_issue(key)
    except JiraUnavailable:
        return None
    if not isinstance(issue, Mapping):
        return None
    return _parse_issue(issue, _aliases(vault))


def key_references(vault: Path, sprint: str) -> dict[str, list[dict[str, str]]]:
    """Every Jira key referenced by a current-sprint Draft task."""
    references: dict[str, list[dict[str, str]]] = {}
    for draft in _read_drafts(vault, sprint):
        owner = str(draft.get("developer") or "")
        for item in draft.get("tasks") or []:
            if not isinstance(item, Mapping) or not _task_is_active(item):
                continue
            jira = item.get("jira")
            key = _text(jira.get("key")) if isinstance(jira, Mapping) else None
            if key:
                references.setdefault(key, []).append(
                    {"developer": owner, "task_id": str(item.get("id") or "")}
                )
    return references


def candidate_hard(candidates: Sequence[Mapping[str, Any]]) -> bool:
    return any(bool(item.get("hard_collision")) for item in candidates)


__all__ = (
    "DEFAULT_CONFIG",
    "DEFAULT_STOPWORDS",
    "DedupConfig",
    "CorpusResult",
    "FixtureTransport",
    "GENESIS",
    "LOG_RELATIVE",
    "append_entry",
    "blocking_reasons",
    "candidate_hard",
    "config_from_mapping",
    "entry_digest",
    "evaluate",
    "find_entries",
    "issue_for_key",
    "key_references",
    "last_entry",
    "load_config",
    "load_log",
    "log_path",
    "matching_search_entry",
    "normalize_text",
    "project_key",
    "public_candidate",
    "rank_candidates",
    "render_log",
    "scores",
    "search_corpus",
    "settled",
    "tokenize",
    "transport_for",
    "verify_chain",
    "write_log",
)
