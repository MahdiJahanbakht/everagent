"""Validate every live artifact a helper writes (D15).

The live half of ``templates verify``. Each artifact is parsed, checked against
its contract's schema, enums, and invariants, then cross-checked against the
files it references: a Draft's dedup entry, a review batch's Draft tasks, an
applied carry proposal's import row and Jira block, and a metrics event's
source. A missing sprint directory is not a failure: the committed vault has no
sprints and must still validate its contracts.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import frontmatter
import yaml

from . import carry as carry_engine
from . import dedup as dedup_engine
from . import metrics as metrics_engine
from . import model, review as review_engine
from .template_verify import (
    CARRY_HEADINGS,
    DEDUP_HEADINGS,
    DRAFT_HEADINGS,
    REVIEW_HEADINGS,
    verify_body,
)


def _issue(
    severity: str,
    code: str,
    field_name: str,
    message: str,
    *,
    kind: str,
    path: Path,
) -> dict[str, Any]:
    return {
        "severity": severity,
        "code": code,
        "field": field_name,
        "message": message,
        "artifact": kind,
        "path": str(path),
    }


@dataclass
class Artifact:
    kind: str
    sprint: str | None
    path: Path
    metadata: dict[str, Any]
    body: str

    def summary(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "sprint": self.sprint,
            "path": str(self.path),
            "template_version": self.metadata.get("template_version"),
        }


def _load_markdown(path: Path) -> Artifact | None:
    try:
        document = frontmatter.loads(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    metadata = document.metadata if isinstance(document.metadata, dict) else {}
    return Artifact(kind="", sprint=None, path=path, metadata=dict(metadata), body=document.content)


def _load_yaml(path: Path) -> Artifact | None:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(raw, dict):
        return None
    return Artifact(kind="", sprint=None, path=path, metadata=dict(raw), body="")


def _relative(vault: Path, path: Path) -> str:
    try:
        return path.relative_to(vault).as_posix()
    except ValueError:
        return path.as_posix()


def _artifact_kind(relative: str) -> tuple[str, str | None] | None:
    parts = relative.split("/")
    if len(parts) < 2 or parts[0] != "01_Sprints":
        if relative.startswith("02_Daily_Reports/team-metrics/"):
            name = parts[-1]
            if name == "fault-proposals.yaml":
                return "fault-ledger", None
            if name.startswith("."):
                return None
            if name.endswith(".yaml"):
                return "metrics-log", None
        return None
    sprint = parts[1]
    tail = "/".join(parts[2:])
    if tail.startswith("drafts/") and tail.endswith(".md"):
        return "draft", sprint
    if tail == "planning/manager-review.md":
        return "manager-review", sprint
    if tail == "planning/carry-over-review.md":
        return "carry-review", sprint
    if tail == "planning/dedup-log.md":
        return "dedup-log", sprint
    if tail == "planning/metrics-snapshot.yaml":
        return "metrics-snapshot", sprint
    return None


def _live_paths(vault: Path) -> list[tuple[str, str | None, Path]]:
    paths: list[tuple[str, str | None, Path]] = []
    sprint_root = vault / "01_Sprints"
    if sprint_root.is_dir():
        for path in sorted(sprint_root.rglob("*.md")):
            kind = _artifact_kind(_relative(vault, path))
            if kind is not None:
                paths.append((kind[0], kind[1], path))
        for path in sorted(sprint_root.rglob("*.yaml")):
            kind = _artifact_kind(_relative(vault, path))
            if kind is not None:
                paths.append((kind[0], kind[1], path))
    metrics_root = vault / "02_Daily_Reports" / "team-metrics"
    if metrics_root.is_dir():
        for path in sorted(metrics_root.glob("*.yaml")):
            kind = _artifact_kind(_relative(vault, path))
            if kind is not None:
                paths.append((kind[0], kind[1], path))
    return paths


def _registry(vault: Path) -> tuple[dict[str, dict], set[str]]:
    path = vault / "01_Sprints" / "sprint-registry.yaml"
    names: set[str] = set()
    if not path.is_file():
        return {}, names
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}, names
    entries: dict[str, dict] = {}
    for item in raw.get("sprints") or []:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip()
        if name:
            entries[name] = dict(item)
            names.add(name)
    return entries, names


def _body_issues(
    text: str, headings: Sequence[Any], kind: str, path: Path
) -> list[dict[str, Any]]:
    issues = verify_body(text, headings, artifact=kind)
    for issue in issues:
        issue["kind"] = kind
        issue["path"] = str(path)
    return issues


def _parse_iso(value: Any) -> bool:
    from datetime import datetime

    if not isinstance(value, str) or not value.strip():
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _digest_ok(value: Any) -> bool:
    return (
        isinstance(value, str)
        and value.startswith("sha256:")
        and len(value) == len("sha256:") + 64
        and all(ch in "0123456789abcdef" for ch in value[len("sha256:") :])
    )


def _check_keys(
    issues: list[dict[str, Any]],
    metadata: Mapping[str, Any],
    required: Iterable[str],
    *,
    kind: str,
    path: Path,
    unknown: bool = False,
    optional: Iterable[str] = (),
) -> None:
    required = tuple(required)
    optional = tuple(optional)
    allowed = set(required) | set(optional)
    for key in required:
        if key in optional:
            continue
        if key not in metadata:
            issues.append(
                _issue(
                    "error",
                    "MISSING_FIELD",
                    key,
                    f"required field {key!r} is missing",
                    kind=kind,
                    path=path,
                )
            )
    if unknown:
        for key in metadata:
            if key not in allowed:
                issues.append(
                    _issue(
                        "error",
                        "UNKNOWN_FIELD",
                        str(key),
                        f"field {key!r} is not in the template",
                        kind=kind,
                        path=path,
                    )
                )


def _check_enum(
    issues: list[dict[str, Any]],
    value: Any,
    allowed: Iterable[Any],
    field_name: str,
    *,
    kind: str,
    path: Path,
) -> None:
    allowed = tuple(allowed)
    if value not in allowed:
        issues.append(
            _issue(
                "error",
                "INVALID_ENUM",
                field_name,
                f"{field_name} must be one of {list(allowed)}, got {value!r}",
                kind=kind,
                path=path,
            )
        )


def _check_version(
    issues: list[dict[str, Any]],
    artifact: Artifact,
    installed: int,
    *,
    kind: str,
) -> None:
    declared = artifact.metadata.get("template_version")
    if declared is None:
        issues.append(
            _issue(
                "error",
                "MISSING_FIELD",
                "template_version",
                "template_version is missing",
                kind=kind,
                path=artifact.path,
            )
        )
    elif not isinstance(declared, int) or isinstance(declared, bool):
        issues.append(
            _issue(
                "error",
                "INVALID_TYPE",
                "template_version",
                "template_version must be an integer",
                kind=kind,
                path=artifact.path,
            )
        )
    elif declared > installed:
        issues.append(
            _issue(
                "error",
                "TEMPLATE_TOO_NEW",
                "template_version",
                f"template_version {declared} is newer than the installed {installed}",
                kind=kind,
                path=artifact.path,
            )
        )
    elif declared < installed:
        severity = "warning" if kind == "metrics-snapshot" else "error"
        code = "SNAPSHOT_FROZEN" if kind == "metrics-snapshot" else "TEMPLATE_OUTDATED"
        issues.append(
            _issue(
                severity,
                code,
                "template_version",
                f"template_version {declared} is older than the installed {installed}; "
                "run `templates migrate`",
                kind=kind,
                path=artifact.path,
            )
        )
    schema = artifact.metadata.get("schema_version")
    if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1:
        issues.append(
            _issue(
                "error",
                "SCHEMA_UNSUPPORTED",
                "schema_version",
                "schema_version must be a positive integer",
                kind=kind,
                path=artifact.path,
            )
        )
    elif schema != model.SCHEMA_VERSION:
        issues.append(
            _issue(
                "error",
                "SCHEMA_UNSUPPORTED",
                "schema_version",
                f"schema_version {schema} is not supported; this helper installs "
                f"{model.SCHEMA_VERSION}",
                kind=kind,
                path=artifact.path,
            )
        )


# ── Draft ───────────────────────────────────────────────────────────────────


def _validate_draft(
    artifact: Artifact,
    drafts: Mapping[tuple[str, str], Artifact],
    dedup_logs: Mapping[str, Artifact],
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    report = model.validate_draft(artifact.metadata)
    for entry in report.errors:
        issues.append(
            _issue(
                "error",
                entry.code,
                entry.field,
                entry.message,
                kind="draft",
                path=artifact.path,
            )
        )
    for entry in report.warnings:
        issues.append(
            _issue(
                "warning",
                entry.code,
                entry.field,
                entry.message,
                kind="draft",
                path=artifact.path,
            )
        )
    issues.extend(_body_issues(artifact.body, DRAFT_HEADINGS, "draft", artifact.path))
    if not model.body_matches(artifact.metadata, artifact.body):
        issues.append(
            _issue(
                "warning",
                "BODY_OUTDATED",
                "body",
                "the generated body differs from a fresh render; the next write regenerates it",
                kind="draft",
                path=artifact.path,
            )
        )
    sprint = str(artifact.metadata.get("sprint") or "")
    log = dedup_logs.get(sprint)
    entries = (log.metadata.get("entries") if log else []) or []
    ids = {
        str(entry.get("log_id"))
        for entry in entries
        if isinstance(entry, Mapping)
    }
    for index, task in enumerate(artifact.metadata.get("tasks") or []):
        if not isinstance(task, Mapping):
            continue
        ref = task.get("dedup_log_ref")
        if ref and str(ref) not in ids:
            issues.append(
                _issue(
                    "error",
                    "CROSS_FILE_UNRESOLVED",
                    f"tasks[{index}].dedup_log_ref",
                    f"dedup_log_ref {ref!r} does not resolve in {sprint}'s dedup log",
                    kind="draft",
                    path=artifact.path,
                )
            )
    return issues


# ── Manager review ──────────────────────────────────────────────────────────

REVIEW_FIELDS = (
    "schema_version",
    "template_version",
    "sprint",
    "sprint_number",
    "timezone",
    "primary_report",
    "batches",
    "report_log",
    "created_at",
    "updated_at",
)
REPORT_KINDS = ("primary_report", "supplemental_report", "amendment", "decision_notice")


def _validate_review(
    artifact: Artifact,
    drafts: Mapping[tuple[str, str], Artifact],
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    record = artifact.metadata
    sprint = str(record.get("sprint") or "")
    path = artifact.path
    _check_keys(issues, record, REVIEW_FIELDS, kind="manager-review", path=path)
    _check_version(issues, artifact, review_engine.TEMPLATE_VERSION, kind="manager-review")
    issues.extend(_body_issues(artifact.body, REVIEW_HEADINGS, "manager-review", path))
    batches = record.get("batches")
    if not isinstance(batches, list):
        issues.append(
            _issue(
                "error",
                "INVALID_TYPE",
                "batches",
                "batches must be a list",
                kind="manager-review",
                path=path,
            )
        )
        batches = []
    report_log = record.get("report_log")
    if not isinstance(report_log, list):
        issues.append(
            _issue(
                "error",
                "INVALID_TYPE",
                "report_log",
                "report_log must be a list",
                kind="manager-review",
                path=path,
            )
        )
        report_log = []

    seen_ids: set[str] = set()
    rounds: dict[str, list[int]] = {}
    for index, batch in enumerate(batches):
        prefix = f"batches[{index}]"
        if not isinstance(batch, Mapping):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    prefix,
                    "each batch must be a mapping",
                    kind="manager-review",
                    path=path,
                )
            )
            continue
        review_id = str(batch.get("review_id") or "")
        if review_id in seen_ids:
            issues.append(
                _issue(
                    "error",
                    "DUPLICATE_ID",
                    f"{prefix}.review_id",
                    f"duplicate review_id {review_id!r}",
                    kind="manager-review",
                    path=path,
                )
            )
        seen_ids.add(review_id)
        developer = str(batch.get("developer") or "")
        round_number = batch.get("round")
        expected_id = review_engine.batch_review_id(sprint, developer, round_number) if isinstance(round_number, int) else None
        if expected_id is not None and review_id != expected_id:
            issues.append(
                _issue(
                    "error",
                    "APPEND_ONLY_BROKEN",
                    f"{prefix}.review_id",
                    f"review_id must be {expected_id!r} for round {round_number}",
                    kind="manager-review",
                    path=path,
                )
            )
        if not isinstance(round_number, int) or isinstance(round_number, bool) or round_number < 1:
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    f"{prefix}.round",
                    "round must be a positive integer",
                    kind="manager-review",
                    path=path,
                )
            )
        else:
            rounds.setdefault(developer, []).append(round_number)
        _check_enum(
            issues,
            batch.get("kind"),
            review_engine.BATCH_KINDS,
            f"{prefix}.kind",
            kind="manager-review",
            path=path,
        )
        _check_enum(
            issues,
            batch.get("decision"),
            review_engine.DECISIONS,
            f"{prefix}.decision",
            kind="manager-review",
            path=path,
        )
        _check_enum(
            issues,
            batch.get("state"),
            review_engine.BATCH_STATES,
            f"{prefix}.state",
            kind="manager-review",
            path=path,
        )
        if batch.get("decision") in ("accepted", "edited") and batch.get("state") != "closed":
            issues.append(
                _issue(
                    "error",
                    "STATE_MISMATCH",
                    f"{prefix}.state",
                    "a decided batch must be closed",
                    kind="manager-review",
                    path=path,
                )
            )
        if batch.get("decision") is None and batch.get("state") == "closed":
            issues.append(
                _issue(
                    "error",
                    "STATE_MISMATCH",
                    f"{prefix}.state",
                    "an undecided batch cannot be closed",
                    kind="manager-review",
                    path=path,
                )
            )
        if not _digest_ok(batch.get("plan_version")):
            issues.append(
                _issue(
                    "error",
                    "INVALID_HASH",
                    f"{prefix}.plan_version",
                    "plan_version must be a sha256 digest",
                    kind="manager-review",
                    path=path,
                )
            )
        if not _digest_ok(batch.get("capacity_snapshot_hash")):
            issues.append(
                _issue(
                    "error",
                    "INVALID_HASH",
                    f"{prefix}.capacity_snapshot_hash",
                    "capacity_snapshot_hash must be a sha256 digest",
                    kind="manager-review",
                    path=path,
                )
            )
        task_rows = batch.get("tasks")
        if not isinstance(task_rows, list):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    f"{prefix}.tasks",
                    "tasks must be a list",
                    kind="manager-review",
                    path=path,
                )
            )
            task_rows = []
        task_ids: set[str] = set()
        for row_index, row in enumerate(task_rows):
            row_prefix = f"{prefix}.tasks[{row_index}]"
            if not isinstance(row, Mapping):
                issues.append(
                    _issue(
                        "error",
                        "INVALID_TYPE",
                        row_prefix,
                        "each task row must be a mapping",
                        kind="manager-review",
                        path=path,
                    )
                )
                continue
            task_id = str(row.get("id") or "")
            task_ids.add(task_id)
            _check_enum(
                issues,
                row.get("decision"),
                review_engine.TASK_DECISIONS,
                f"{row_prefix}.decision",
                kind="manager-review",
                path=path,
            )
            if not _digest_ok(row.get("task_hash")):
                issues.append(
                    _issue(
                        "error",
                        "INVALID_HASH",
                        f"{row_prefix}.task_hash",
                        "task_hash must be a sha256 digest",
                        kind="manager-review",
                        path=path,
                    )
                )
            draft = drafts.get((sprint, developer))
            if draft is None:
                issues.append(
                    _issue(
                        "error",
                        "CROSS_FILE_UNRESOLVED",
                        f"{row_prefix}.id",
                        f"{developer} has no Draft in {sprint}",
                        kind="manager-review",
                        path=path,
                    )
                )
            elif task_id not in {
                str(task.get("id"))
                for task in draft.metadata.get("tasks") or []
                if isinstance(task, Mapping)
            }:
                issues.append(
                    _issue(
                        "error",
                        "CROSS_FILE_UNRESOLVED",
                        f"{row_prefix}.id",
                        f"batch task {task_id!r} does not exist in {developer}'s Draft",
                        kind="manager-review",
                        path=path,
                    )
                )
        consent = batch.get("consent")
        if consent is not None:
            if not isinstance(consent, Mapping):
                issues.append(
                    _issue(
                        "error",
                        "INVALID_TYPE",
                        f"{prefix}.consent",
                        "consent must be a mapping or null",
                        kind="manager-review",
                        path=path,
                    )
                )
            else:
                if consent.get("plan_version") != batch.get("plan_version"):
                    issues.append(
                        _issue(
                            "error",
                            "CONSENT_STALE",
                            f"{prefix}.consent.plan_version",
                            "consent plan_version does not match the batch",
                            kind="manager-review",
                            path=path,
                        )
                    )
                if consent.get("capacity_snapshot_hash") != batch.get(
                    "capacity_snapshot_hash"
                ):
                    issues.append(
                        _issue(
                            "error",
                            "CONSENT_STALE",
                            f"{prefix}.consent.capacity_snapshot_hash",
                            "consent capacity hash does not match the batch",
                            kind="manager-review",
                            path=path,
                        )
                    )
                hashes = consent.get("task_hashes")
                if not isinstance(hashes, Mapping):
                    issues.append(
                        _issue(
                            "error",
                            "INVALID_TYPE",
                            f"{prefix}.consent.task_hashes",
                            "task_hashes must be a mapping",
                            kind="manager-review",
                            path=path,
                        )
                    )
                else:
                    expected = {
                        str(row.get("id"))
                        for row in task_rows
                        if isinstance(row, Mapping)
                        and row.get("decision") not in ("cancelled", "expired")
                    }
                    if set(hashes) != expected:
                        issues.append(
                            _issue(
                                "error",
                                "CONSENT_STALE",
                                f"{prefix}.consent.task_hashes",
                                "task_hashes must cover exactly the live batch tasks",
                                kind="manager-review",
                                path=path,
                            )
                        )

    for developer, numbers in rounds.items():
        if numbers != sorted(numbers) or len(numbers) != len(set(numbers)):
            issues.append(
                _issue(
                    "error",
                    "APPEND_ONLY_BROKEN",
                    "batches",
                    f"{developer}'s review rounds are not strictly increasing",
                    kind="manager-review",
                    path=path,
                )
            )

    previous_at = None
    for index, entry in enumerate(report_log):
        prefix = f"report_log[{index}]"
        if not isinstance(entry, Mapping):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    prefix,
                    "each report_log entry must be a mapping",
                    kind="manager-review",
                    path=path,
                )
            )
            continue
        _check_enum(
            issues,
            entry.get("kind"),
            REPORT_KINDS,
            f"{prefix}.kind",
            kind="manager-review",
            path=path,
        )
        text = entry.get("text")
        if not isinstance(text, str):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    f"{prefix}.text",
                    "text must be the exact string that was sent",
                    kind="manager-review",
                    path=path,
                )
            )
        elif entry.get("sha256") != review_engine.digest_text(text):
            issues.append(
                _issue(
                    "error",
                    "REPORT_HASH_MISMATCH",
                    f"{prefix}.sha256",
                    "sha256 does not match the stored report text",
                    kind="manager-review",
                    path=path,
                )
            )
        if not _parse_iso(entry.get("at")):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TIMESTAMP",
                    f"{prefix}.at",
                    "at must be an ISO timestamp",
                    kind="manager-review",
                    path=path,
                )
            )
        elif previous_at is not None and str(entry.get("at")) < previous_at:
            issues.append(
                _issue(
                    "error",
                    "APPEND_ONLY_BROKEN",
                    f"{prefix}.at",
                    "report_log entries are out of order",
                    kind="manager-review",
                    path=path,
                )
            )
        if _parse_iso(entry.get("at")):
            previous_at = str(entry.get("at"))

    primary_entries = [entry for entry in report_log if entry.get("kind") == "primary_report"]
    if len(primary_entries) > 1:
        issues.append(
            _issue(
                "error",
                "DUPLICATE_REPORT",
                "report_log",
                "a sprint has exactly one primary report",
                kind="manager-review",
                path=path,
            )
        )
    primary = record.get("primary_report")
    if primary_entries:
        if not isinstance(primary, Mapping):
            issues.append(
                _issue(
                    "error",
                    "MISSING_FIELD",
                    "primary_report",
                    "a primary_report entry in report_log needs its metadata",
                    kind="manager-review",
                    path=path,
                )
            )
        elif primary.get("body_sha256") != primary_entries[0].get("sha256"):
            issues.append(
                _issue(
                    "error",
                    "REPORT_HASH_MISMATCH",
                    "primary_report.body_sha256",
                    "primary_report.body_sha256 does not match its report_log entry",
                    kind="manager-review",
                    path=path,
                )
            )
    return issues


# ── Carry-over review ───────────────────────────────────────────────────────


def _validate_carry(
    artifact: Artifact,
    drafts: Mapping[tuple[str, str], Artifact],
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    record = artifact.metadata
    path = artifact.path
    sprint = str(record.get("sprint") or "")
    _check_keys(
        issues,
        record,
        (
            "schema_version",
            "template_version",
            "sprint",
            "sprint_number",
            "timezone",
            "opened_at",
            "closed_at",
            "close_tick",
            "report",
            "candidates",
            "proposals",
            "unmatched",
            "imports",
            "report_log",
            "audit",
            "created_at",
            "updated_at",
        ),
        kind="carry-review",
        path=path,
    )
    _check_version(issues, artifact, carry_engine.TEMPLATE_VERSION, kind="carry-review")
    issues.extend(_body_issues(artifact.body, CARRY_HEADINGS, "carry-review", path))

    candidates = record.get("candidates")
    proposals = record.get("proposals")
    imports = record.get("imports")
    audit = record.get("audit")
    report_log = record.get("report_log")
    for field_name, value in (
        ("candidates", candidates),
        ("proposals", proposals),
        ("imports", imports),
        ("audit", audit),
        ("report_log", report_log),
    ):
        if not isinstance(value, list):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    field_name,
                    f"{field_name} must be a list",
                    kind="carry-review",
                    path=path,
                )
            )
    candidates = candidates if isinstance(candidates, list) else []
    proposals = proposals if isinstance(proposals, list) else []
    imports = imports if isinstance(imports, list) else []
    audit = audit if isinstance(audit, list) else []
    report_log = report_log if isinstance(report_log, list) else []

    task_ids = {
        str(item.get("task_id")) for item in candidates if isinstance(item, Mapping)
    }
    for index, candidate in enumerate(candidates):
        if not isinstance(candidate, Mapping):
            continue
        task_id = str(candidate.get("task_id") or "")
        draft = drafts.get((sprint, str(candidate.get("assignee") or "")))
        if draft is None:
            issues.append(
                _issue(
                    "error",
                    "CROSS_FILE_UNRESOLVED",
                    f"candidates[{index}].assignee",
                    f"{candidate.get('assignee')} has no Draft in {sprint}",
                    kind="carry-review",
                    path=path,
                )
            )
        elif task_id not in {
            str(task.get("id"))
            for task in draft.metadata.get("tasks") or []
            if isinstance(task, Mapping)
        }:
            issues.append(
                _issue(
                    "error",
                    "CROSS_FILE_UNRESOLVED",
                    f"candidates[{index}].task_id",
                    f"candidate {task_id!r} does not exist in the closing Draft",
                    kind="carry-review",
                    path=path,
                )
            )

    proposal_ids: set[str] = set()
    applied: list[Mapping[str, Any]] = []
    previous_reply = None
    for index, proposal in enumerate(proposals):
        prefix = f"proposals[{index}]"
        if not isinstance(proposal, Mapping):
            continue
        task_id = str(proposal.get("task_id") or "")
        if task_id in proposal_ids:
            issues.append(
                _issue(
                    "error",
                    "DUPLICATE_ID",
                    f"{prefix}.task_id",
                    f"duplicate proposal for {task_id!r}",
                    kind="carry-review",
                    path=path,
                )
            )
        proposal_ids.add(task_id)
        if task_id not in task_ids:
            issues.append(
                _issue(
                    "error",
                    "CROSS_FILE_UNRESOLVED",
                    f"{prefix}.task_id",
                    f"proposal {task_id!r} has no candidate",
                    kind="carry-review",
                    path=path,
                )
            )
        _check_enum(
            issues,
            proposal.get("kind"),
            carry_engine.KINDS,
            f"{prefix}.kind",
            kind="carry-review",
            path=path,
        )
        _check_enum(
            issues,
            proposal.get("source"),
            carry_engine.SOURCES,
            f"{prefix}.source",
            kind="carry-review",
            path=path,
        )
        _check_enum(
            issues,
            proposal.get("decision"),
            carry_engine.DECISIONS,
            f"{prefix}.decision",
            kind="carry-review",
            path=path,
        )
        _check_enum(
            issues,
            proposal.get("apply_status"),
            carry_engine.APPLY_STATUSES,
            f"{prefix}.apply_status",
            kind="carry-review",
            path=path,
        )
        if not _digest_ok(proposal.get("proposal_version")):
            issues.append(
                _issue(
                    "error",
                    "INVALID_HASH",
                    f"{prefix}.proposal_version",
                    "proposal_version must be a sha256 digest",
                    kind="carry-review",
                    path=path,
                )
            )
        if _parse_iso(proposal.get("replied_at")):
            if previous_reply is not None and str(proposal.get("replied_at")) < previous_reply:
                issues.append(
                    _issue(
                        "error",
                        "APPEND_ONLY_BROKEN",
                        f"{prefix}.replied_at",
                        "proposals are appended in reply order",
                        kind="carry-review",
                        path=path,
                    )
                )
            previous_reply = str(proposal.get("replied_at"))
        if str(proposal.get("decision")) in ("approved", "modified"):
            for field_name in ("decided_by", "decided_at"):
                if not _text(proposal.get(field_name)):
                    issues.append(
                        _issue(
                            "error",
                            "MISSING_FIELD",
                            f"{prefix}.{field_name}",
                            f"a decided proposal needs {field_name}",
                            kind="carry-review",
                            path=path,
                        )
                    )
        if proposal.get("apply_status") == "applied":
            applied.append(proposal)

    import_rows: dict[str, Mapping[str, Any]] = {}
    previous_import = None
    for index, entry in enumerate(imports):
        prefix = f"imports[{index}]"
        if not isinstance(entry, Mapping):
            continue
        _check_enum(
            issues,
            entry.get("status"),
            ("imported", "deferred", "skipped", "failed"),
            f"{prefix}.status",
            kind="carry-review",
            path=path,
        )
        if _parse_iso(entry.get("imported_at")):
            if previous_import is not None and str(entry.get("imported_at")) < previous_import:
                issues.append(
                    _issue(
                        "error",
                        "APPEND_ONLY_BROKEN",
                        f"{prefix}.imported_at",
                        "import passes are appended in time order",
                        kind="carry-review",
                        path=path,
                    )
                )
            previous_import = str(entry.get("imported_at"))
        elif entry.get("status") in ("imported", "skipped", "failed"):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TIMESTAMP",
                    f"{prefix}.imported_at",
                    "an import pass needs an ISO imported_at",
                    kind="carry-review",
                    path=path,
                )
            )
        for row_index, row in enumerate(entry.get("tasks") or []):
            if not isinstance(row, Mapping):
                continue
            new_id = str(row.get("task_id") or "")
            import_rows[new_id] = row
            successor = str(entry.get("sprint") or "")
            if row.get("status") == "imported":
                found = any(
                    isinstance(draft, Artifact)
                    and draft.sprint == successor
                    and new_id
                    in {
                        str(task.get("id"))
                        for task in draft.metadata.get("tasks") or []
                        if isinstance(task, Mapping)
                    }
                    for draft in drafts.values()
                )
                if not found:
                    issues.append(
                        _issue(
                            "error",
                            "CROSS_FILE_UNRESOLVED",
                            f"{prefix}.tasks[{row_index}].task_id",
                            f"imported task {new_id!r} does not exist in {successor}",
                            kind="carry-review",
                            path=path,
                        )
                    )

    for proposal in applied:
        task_id = str(proposal.get("task_id"))
        imported = any(
            str(row.get("old_task_id")) == task_id for row in import_rows.values()
        )
        if not imported:
            issues.append(
                _issue(
                    "error",
                    "CARRY_IMPORT_MISSING",
                    "proposals",
                    f"applied proposal {task_id!r} has no import row",
                    kind="carry-review",
                    path=path,
                )
            )
        successor_blocks = [
            task
            for draft in drafts.values()
            if draft.sprint != sprint
            for task in draft.metadata.get("tasks") or []
            if isinstance(task, Mapping)
            and str((task.get("jira") or {}).get("key") or "")
            == str(proposal.get("jira_key") or "")
        ]
        if not successor_blocks:
            issues.append(
                _issue(
                    "error",
                    "CARRY_JIRA_BLOCK_MISSING",
                    "proposals",
                    f"applied proposal {task_id!r} has no carried task with its Jira key",
                    kind="carry-review",
                    path=path,
                )
            )

    for field_name in ("report",):
        if not isinstance(record.get(field_name), Mapping):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    field_name,
                    f"{field_name} must be a mapping",
                    kind="carry-review",
                    path=path,
                )
            )
    previous_at = None
    for index, entry in enumerate(report_log):
        prefix = f"report_log[{index}]"
        if not isinstance(entry, Mapping):
            continue
        text = entry.get("text")
        if isinstance(text, str) and entry.get("sha256") != carry_engine.digest_text(text):
            issues.append(
                _issue(
                    "error",
                    "REPORT_HASH_MISMATCH",
                    f"{prefix}.sha256",
                    "sha256 does not match the stored report text",
                    kind="carry-review",
                    path=path,
                )
            )
        if not _parse_iso(entry.get("at")):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TIMESTAMP",
                    f"{prefix}.at",
                    "at must be an ISO timestamp",
                    kind="carry-review",
                    path=path,
                )
            )
        elif previous_at is not None and str(entry.get("at")) < previous_at:
            issues.append(
                _issue(
                    "error",
                    "APPEND_ONLY_BROKEN",
                    f"{prefix}.at",
                    "report_log entries are out of order",
                    kind="carry-review",
                    path=path,
                )
            )
        if _parse_iso(entry.get("at")):
            previous_at = str(entry.get("at"))

    previous_seq = 0
    for index, entry in enumerate(audit):
        prefix = f"audit[{index}]"
        if not isinstance(entry, Mapping):
            continue
        seq = entry.get("seq")
        if seq != previous_seq + 1:
            issues.append(
                _issue(
                    "error",
                    "APPEND_ONLY_BROKEN",
                    f"{prefix}.seq",
                    "audit seq starts at 1 and increments by one",
                    kind="carry-review",
                    path=path,
                )
            )
        if isinstance(seq, int) and not isinstance(seq, bool):
            previous_seq = seq
    return issues


# ── Dedup log ───────────────────────────────────────────────────────────────


def _validate_dedup(artifact: Artifact) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    record = artifact.metadata
    path = artifact.path
    _check_keys(
        issues,
        record,
        (
            "schema_version",
            "template_version",
            "sprint",
            "sprint_number",
            "next_log_id",
            "entries",
            "created_at",
            "updated_at",
        ),
        kind="dedup-log",
        path=path,
    )
    _check_version(issues, artifact, dedup_engine.LOG_TEMPLATE_VERSION, kind="dedup-log")
    issues.extend(_body_issues(artifact.body, DEDUP_HEADINGS, "dedup-log", path))
    entries = record.get("entries")
    if not isinstance(entries, list):
        issues.append(
            _issue(
                "error",
                "INVALID_TYPE",
                "entries",
                "entries must be a list",
                kind="dedup-log",
                path=path,
            )
        )
        return issues
    if not dedup_engine.verify_chain(entries):
        issues.append(
            _issue(
                "error",
                "DEDUP_LOG_CORRUPT",
                "entries",
                "the prev_hash/entry_hash chain is broken",
                kind="dedup-log",
                path=path,
            )
        )
    previous_at = None
    last_number = 0
    for index, entry in enumerate(entries):
        prefix = f"entries[{index}]"
        if not isinstance(entry, Mapping):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    prefix,
                    "each entry must be a mapping",
                    kind="dedup-log",
                    path=path,
                )
            )
            continue
        _check_enum(
            issues,
            entry.get("mode"),
            ("compact", "full"),
            f"{prefix}.mode",
            kind="dedup-log",
            path=path,
        )
        _check_enum(
            issues,
            entry.get("decision"),
            (None, "new", "update_existing", "cancel", "escalated"),
            f"{prefix}.decision",
            kind="dedup-log",
            path=path,
        )
        log_id = str(entry.get("log_id") or "")
        if not log_id.startswith(dedup_engine.LOG_PREFIX) or not log_id[
            len(dedup_engine.LOG_PREFIX) :
        ].isdigit():
            issues.append(
                _issue(
                    "error",
                    "INVALID_ID",
                    f"{prefix}.log_id",
                    f"log_id must look like {dedup_engine.LOG_PREFIX}0001",
                    kind="dedup-log",
                    path=path,
                )
            )
        else:
            number = int(log_id[len(dedup_engine.LOG_PREFIX) :])
            if number <= last_number:
                issues.append(
                    _issue(
                        "error",
                        "APPEND_ONLY_BROKEN",
                        f"{prefix}.log_id",
                        "log_id must increase monotonically",
                        kind="dedup-log",
                        path=path,
                    )
                )
            last_number = max(last_number, number)
        if not _parse_iso(entry.get("at")):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TIMESTAMP",
                    f"{prefix}.at",
                    "at must be an ISO timestamp",
                    kind="dedup-log",
                    path=path,
                )
            )
        elif previous_at is not None and str(entry.get("at")) < previous_at:
            issues.append(
                _issue(
                    "error",
                    "APPEND_ONLY_BROKEN",
                    f"{prefix}.at",
                    "entries are out of order",
                    kind="dedup-log",
                    path=path,
                )
            )
        if _parse_iso(entry.get("at")):
            previous_at = str(entry.get("at"))
        if entry.get("mode") == "compact" and (
            entry.get("query") is not None
            or entry.get("candidates")
            or entry.get("rationale") is not None
        ):
            issues.append(
                _issue(
                    "error",
                    "COMPACT_ENTRY_DIRTY",
                    prefix,
                    "a compact entry stores no query, candidates, or rationale",
                    kind="dedup-log",
                    path=path,
                )
            )
    return issues


# ── Metrics ─────────────────────────────────────────────────────────────────


def _validate_metrics_log(
    artifact: Artifact,
    drafts: Mapping[tuple[str, str], Artifact],
    reviews: Mapping[str, Artifact],
    carries: Mapping[str, Artifact],
    sprints: set[str],
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    record = artifact.metadata
    path = artifact.path
    _check_keys(
        issues,
        record,
        metrics_engine.LOG_FIELDS,
        kind="metrics-log",
        path=path,
        unknown=True,
        optional=metrics_engine.OPTIONAL_LOG_FIELDS,
    )
    _check_version(issues, artifact, metrics_engine.TEMPLATE_VERSION, kind="metrics-log")
    events = record.get("events")
    if not isinstance(events, list):
        issues.append(
            _issue(
                "error",
                "INVALID_TYPE",
                "events",
                "events must be a list",
                kind="metrics-log",
                path=path,
            )
        )
        return issues
    seen: set[str] = set()
    series = record.get("series")
    if series is not None:
        if not isinstance(series, list):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    "series",
                    "series must be a list",
                    kind="metrics-log",
                    path=path,
                )
            )
        else:
            point_ids: set[str] = set()
            for index, point in enumerate(series):
                prefix = f"series[{index}]"
                try:
                    validated = metrics_engine.validate_series_point(point)
                except Exception as exc:  # noqa: BLE001 - every failure is an issue
                    issues.append(
                        _issue(
                            "error",
                            getattr(exc, "code", "METRICS_INVALID"),
                            prefix,
                            str(exc),
                            kind="metrics-log",
                            path=path,
                        )
                    )
                    continue
                point_id = str(validated.get("point_id"))
                if point_id in point_ids:
                    issues.append(
                        _issue(
                            "error",
                            "DUPLICATE_EVENT",
                            f"{prefix}.point_id",
                            f"duplicate series point id {point_id!r}",
                            kind="metrics-log",
                            path=path,
                        )
                    )
                point_ids.add(point_id)
                if str(validated.get("sprint")) and str(
                    validated.get("sprint")
                ) not in sprints and not any(
                    draft.sprint == str(validated.get("sprint"))
                    for draft in drafts.values()
                ):
                    issues.append(
                        _issue(
                            "error",
                            "CROSS_FILE_UNRESOLVED",
                            f"{prefix}.sprint",
                            f"sprint {validated.get('sprint')!r} does not exist",
                            kind="metrics-log",
                            path=path,
                        )
                    )
    task_index = {
        str(task.get("id"))
        for draft in drafts.values()
        for task in draft.metadata.get("tasks") or []
        if isinstance(task, Mapping)
    }
    for index, event in enumerate(events):
        prefix = f"events[{index}]"
        if not isinstance(event, Mapping):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    prefix,
                    "each event must be a mapping",
                    kind="metrics-log",
                    path=path,
                )
            )
            continue
        try:
            metrics_engine.validate_event(event)
        except Exception as exc:  # noqa: BLE001 - every failure is a validation issue
            issues.append(
                _issue(
                    "error",
                    getattr(exc, "code", "METRICS_INVALID"),
                    prefix,
                    str(exc),
                    kind="metrics-log",
                    path=path,
                )
            )
            continue
        event_id = str(event.get("event_id") or "")
        if event_id in seen:
            issues.append(
                _issue(
                    "error",
                    "DUPLICATE_EVENT",
                    f"{prefix}.event_id",
                    f"duplicate event_id {event_id!r}",
                    kind="metrics-log",
                    path=path,
                )
            )
        seen.add(event_id)
        sprint = str(event.get("sprint") or "")
        if sprint and sprint not in sprints and not any(
            draft.sprint == sprint for draft in drafts.values()
        ):
            issues.append(
                _issue(
                    "error",
                    "CROSS_FILE_UNRESOLVED",
                    f"{prefix}.sprint",
                    f"sprint {sprint!r} does not exist",
                    kind="metrics-log",
                    path=path,
                )
            )
        task_id = event.get("task_id")
        if task_id and str(task_id) not in task_index:
            issues.append(
                _issue(
                    "error",
                    "CROSS_FILE_UNRESOLVED",
                    f"{prefix}.task_id",
                    f"task {task_id!r} resolves to no Draft",
                    kind="metrics-log",
                    path=path,
                )
            )
        payload = event.get("payload") or {}
        review_id = payload.get("review_id") if isinstance(payload, Mapping) else None
        if review_id:
            review = reviews.get(sprint)
            known = {
                str(batch.get("review_id"))
                for batch in (review.metadata.get("batches") if review else []) or []
                if isinstance(batch, Mapping)
            }
            if str(review_id) not in known:
                issues.append(
                    _issue(
                        "error",
                        "CROSS_FILE_UNRESOLVED",
                        f"{prefix}.payload.review_id",
                        f"review {review_id!r} resolves to no batch",
                        kind="metrics-log",
                        path=path,
                    )
                )
        if str(event.get("event")).startswith("carry.") and task_id:
            record_carry = carries.get(sprint)
            known_tasks = {
                str(item.get("task_id"))
                for item in (record_carry.metadata.get("proposals") if record_carry else [])
                or []
                if isinstance(item, Mapping)
            }
            if known_tasks and str(task_id) not in known_tasks:
                issues.append(
                    _issue(
                        "error",
                        "CROSS_FILE_UNRESOLVED",
                        f"{prefix}.task_id",
                        f"carry event {task_id!r} resolves to no proposal",
                        kind="metrics-log",
                        path=path,
                    )
                )
    return issues


def _validate_snapshot(artifact: Artifact) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    record = artifact.metadata
    path = artifact.path
    _check_keys(
        issues,
        record,
        (
            "schema_version",
            "template_version",
            "sprint",
            "sprint_number",
            "start_date",
            "end_date",
            "method",
            "timezone",
            "generated_at",
            "generated_by",
            "event_count",
            "jira_read",
            "team",
            "developers",
        ),
        kind="metrics-snapshot",
        path=path,
    )
    _check_version(issues, artifact, metrics_engine.TEMPLATE_VERSION, kind="metrics-snapshot")
    _check_enum(
        issues,
        record.get("jira_read"),
        ("ok", "failed"),
        "jira_read",
        kind="metrics-snapshot",
        path=path,
    )
    event_count = record.get("event_count")
    if not isinstance(event_count, int) or isinstance(event_count, bool) or event_count < 0:
        issues.append(
            _issue(
                "error",
                "INVALID_TYPE",
                "event_count",
                "event_count must be a non-negative integer",
                kind="metrics-snapshot",
                path=path,
            )
        )
    rows = record.get("developers")
    if not isinstance(rows, list):
        issues.append(
            _issue(
                "error",
                "INVALID_TYPE",
                "developers",
                "developers must be a list",
                kind="metrics-snapshot",
                path=path,
            )
        )
        rows = []
    for index, row in enumerate(rows):
        prefix = f"developers[{index}]"
        if not isinstance(row, Mapping):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    prefix,
                    "each developer row must be a mapping",
                    kind="metrics-snapshot",
                    path=path,
                )
            )
            continue
        if not _text(row.get("developer")):
            issues.append(
                _issue(
                    "error",
                    "MISSING_FIELD",
                    f"{prefix}.developer",
                    "a row needs a developer",
                    kind="metrics-snapshot",
                    path=path,
                )
            )
        if record.get("jira_read") == "failed" and row.get("tasks_done_from_jira") is not None:
            issues.append(
                _issue(
                    "error",
                    "SNAPSHOT_JIRA_READ",
                    f"{prefix}.tasks_done_from_jira",
                    "a failed Jira read leaves tasks_done_from_jira null",
                    kind="metrics-snapshot",
                    path=path,
                )
            )
    team = record.get("team")
    if not isinstance(team, Mapping):
        issues.append(
            _issue(
                "error",
                "INVALID_TYPE",
                "team",
                "team must be a mapping",
                kind="metrics-snapshot",
                path=path,
            )
        )
    return issues


def _validate_ledger(artifact: Artifact) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    record = artifact.metadata
    path = artifact.path
    _check_keys(
        issues,
        record,
        ("schema_version", "template_version", "proposals"),
        kind="fault-ledger",
        path=path,
    )
    from . import faults

    _check_version(issues, artifact, faults.TEMPLATE_VERSION, kind="fault-ledger")
    proposals = record.get("proposals")
    if not isinstance(proposals, list):
        issues.append(
            _issue(
                "error",
                "INVALID_TYPE",
                "proposals",
                "proposals must be a list",
                kind="fault-ledger",
                path=path,
            )
        )
        return issues
    seen: set[str] = set()
    for index, proposal in enumerate(proposals):
        prefix = f"proposals[{index}]"
        if not isinstance(proposal, Mapping):
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    prefix,
                    "each proposal must be a mapping",
                    kind="fault-ledger",
                    path=path,
                )
            )
            continue
        proposal_id = str(proposal.get("proposal_id") or "")
        if proposal_id in seen:
            issues.append(
                _issue(
                    "error",
                    "DUPLICATE_ID",
                    f"{prefix}.proposal_id",
                    f"duplicate proposal_id {proposal_id!r}",
                    kind="fault-ledger",
                    path=path,
                )
            )
        seen.add(proposal_id)
        _check_enum(
            issues,
            proposal.get("type"),
            faults.FAULT_TYPES,
            f"{prefix}.type",
            kind="fault-ledger",
            path=path,
        )
        _check_enum(
            issues,
            proposal.get("current_state"),
            faults.STATES,
            f"{prefix}.current_state",
            kind="fault-ledger",
            path=path,
        )
        _check_enum(
            issues,
            proposal.get("current_severity"),
            faults.SEVERITIES,
            f"{prefix}.current_severity",
            kind="fault-ledger",
            path=path,
        )
        history = proposal.get("history")
        if not isinstance(history, list) or not history:
            issues.append(
                _issue(
                    "error",
                    "INVALID_TYPE",
                    f"{prefix}.history",
                    "history must be a non-empty list",
                    kind="fault-ledger",
                    path=path,
                )
            )
            continue
        last = history[-1] if isinstance(history[-1], Mapping) else {}
        if last.get("state") != proposal.get("current_state"):
            issues.append(
                _issue(
                    "error",
                    "LEDGER_STATE_MISMATCH",
                    f"{prefix}.current_state",
                    "current_state must equal the latest history state",
                    kind="fault-ledger",
                    path=path,
                )
            )
    return issues


# ── Entry point ─────────────────────────────────────────────────────────────


def verify_live(vault: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate every live artifact; returns ``(summaries, issues)``."""
    vault = Path(vault)
    registry, sprint_names = _registry(vault)
    artifacts: list[Artifact] = []
    for kind, sprint, path in _live_paths(vault):
        loaded = _load_yaml(path) if path.suffix == ".yaml" else _load_markdown(path)
        if loaded is None:
            artifacts.append(
                Artifact(kind=kind, sprint=sprint, path=path, metadata={}, body="")
            )
            continue
        loaded.kind = kind
        loaded.sprint = sprint
        artifacts.append(loaded)

    drafts = {
        (str(item.sprint), str(item.metadata.get("developer") or "")): item
        for item in artifacts
        if item.kind == "draft"
    }
    reviews = {
        str(item.metadata.get("sprint") or item.sprint): item
        for item in artifacts
        if item.kind == "manager-review"
    }
    carries = {
        str(item.metadata.get("sprint") or item.sprint): item
        for item in artifacts
        if item.kind == "carry-review"
    }
    dedup_logs = {
        str(item.metadata.get("sprint") or item.sprint): item
        for item in artifacts
        if item.kind == "dedup-log"
    }
    sprints = set(sprint_names)
    for item in artifacts:
        if item.sprint:
            sprints.add(str(item.sprint))

    summaries: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    for item in artifacts:
        if not item.metadata:
            issues.append(
                _issue(
                    "error",
                    "ARTIFACT_UNREADABLE",
                    "$",
                    f"the {item.kind} artifact is not readable YAML or frontmatter",
                    kind=item.kind,
                    path=item.path,
                )
            )
            summaries.append(item.summary())
            continue
        if item.kind == "draft":
            issues.extend(_validate_draft(item, drafts, dedup_logs))
        elif item.kind == "manager-review":
            issues.extend(_validate_review(item, drafts))
        elif item.kind == "carry-review":
            issues.extend(_validate_carry(item, drafts))
        elif item.kind == "dedup-log":
            issues.extend(_validate_dedup(item))
        elif item.kind == "metrics-log":
            issues.extend(
                _validate_metrics_log(item, drafts, reviews, carries, sprints)
            )
        elif item.kind == "metrics-snapshot":
            issues.extend(_validate_snapshot(item))
        elif item.kind == "fault-ledger":
            issues.extend(_validate_ledger(item))
        summaries.append(item.summary())
    return summaries, issues


__all__ = ("verify_live",)
