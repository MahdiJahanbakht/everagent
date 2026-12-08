"""Validate and migrate the five vault artifact contracts (D15).

``templates verify`` is the offline checker behind ``verify.sh --section
tasks``. It validates the installed contracts in ``99_Templates`` and, with
``--all``, every live artifact the helper writes: Drafts, the manager review,
the carry-over review, the dedup log, the per-user metrics log, the sprint
snapshot, and the fault ledger.

Validation is read-only. ``templates migrate`` is the only writer here: it
bumps an older ``template_version`` to the installed one so a rejected file
has an explicit path forward. A file newer than the helper is never touched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import frontmatter
import yaml

from . import language, model

TEMPLATES_DIR = "99_Templates"
SPRINT_ROOT = "01_Sprints"
METRICS_ROOT = "02_Daily_Reports/team-metrics"


@dataclass(frozen=True)
class Heading:
    """One required heading: level plus a static prefix (placeholders vary)."""

    level: int
    prefix: str

    def matches(self, line: str) -> bool:
        stripped = line.strip()
        return stripped.startswith(self.prefix)


# The executable form of each contract's rendered body. A live body must carry
# these headings in this order; a contract must declare them in its skeleton.
DRAFT_HEADINGS = (
    Heading(1, language.HEADINGS["draft"]),
    Heading(2, language.HEADINGS["summary"]),
    Heading(2, language.HEADINGS["capacity"]),
    Heading(3, language.HEADINGS["declared_days_off"]),
    Heading(2, language.HEADINGS["tasks"]),
    Heading(2, language.HEADINGS["peer_requests"]),
    Heading(2, language.HEADINGS["deferred_changes"]),
    Heading(2, language.HEADINGS["audit"]),
    Heading(2, language.HEADINGS["metrics_captured"]),
)
REVIEW_HEADINGS = (
    Heading(1, language.HEADINGS["manager_review"]),
    Heading(2, language.HEADINGS["summary"]),
    Heading(2, language.HEADINGS["batches"]),
    Heading(2, language.HEADINGS["report_log"]),
    Heading(2, language.HEADINGS["metrics_captured"]),
)
CARRY_HEADINGS = (
    Heading(1, language.HEADINGS["carry_review"]),
    Heading(2, language.HEADINGS["summary"]),
    Heading(2, language.HEADINGS["candidates"]),
    Heading(2, language.HEADINGS["proposals"]),
    Heading(3, language.HEADINGS["progress_notes"]),
    Heading(2, language.HEADINGS["unmatched"]),
    Heading(2, language.HEADINGS["imports"]),
    Heading(2, language.HEADINGS["report_log"]),
    Heading(2, language.HEADINGS["audit"]),
    Heading(2, language.HEADINGS["metrics_captured"]),
)
DEDUP_HEADINGS = (
    Heading(1, language.HEADINGS["dedup_log"]),
    Heading(2, language.HEADINGS["entries"]),
    Heading(2, language.HEADINGS["metrics_captured"]),
)


@dataclass(frozen=True)
class Contract:
    name: str
    filename: str
    installed_version: int
    headings: tuple[Heading, ...] = ()
    body_less: bool = False


def contracts() -> tuple[Contract, ...]:
    """The installed contract versions; the helper modules are authoritative."""
    from . import carry, dedup, metrics, review

    return (
        Contract("task-draft", "task-draft-template.md", model.TEMPLATE_VERSION, DRAFT_HEADINGS),
        Contract(
            "manager-plan-review",
            "manager-plan-review-template.md",
            review.TEMPLATE_VERSION,
            REVIEW_HEADINGS,
        ),
        Contract(
            "carry-over-review",
            "carry-over-review-template.md",
            carry.TEMPLATE_VERSION,
            CARRY_HEADINGS,
        ),
        Contract(
            "dedup-log", "dedup-log-template.md", dedup.LOG_TEMPLATE_VERSION, DEDUP_HEADINGS
        ),
        Contract("team-metrics", "team-metrics-template.md", metrics.TEMPLATE_VERSION, (), True),
    )


def _issue(
    severity: str, code: str, field_name: str, message: str, *, artifact: str | None = None
) -> dict[str, Any]:
    issue: dict[str, Any] = {
        "severity": severity,
        "code": code,
        "field": field_name,
        "message": message,
    }
    if artifact is not None:
        issue["artifact"] = artifact
    return issue


def _headings(text: str) -> list[Heading]:
    found: list[Heading] = []
    for raw in str(text or "").splitlines():
        stripped = raw.strip()
        if not stripped.startswith("#"):
            continue
        level = len(stripped) - len(stripped.lstrip("#"))
        if level and stripped[level : level + 1] in (" ", ""):
            found.append(Heading(level, stripped))
    return found


def _skeleton_block(text: str) -> list[str] | None:
    """Lines inside the fenced block under ``## Rendered body skeleton``."""
    lines = str(text or "").splitlines()
    start = None
    for index, line in enumerate(lines):
        if line.strip().lower().startswith("## rendered body skeleton"):
            start = index + 1
            break
    if start is None:
        return None
    fence: str | None = None
    block: list[str] = []
    for line in lines[start:]:
        stripped = line.strip()
        if fence is None:
            match = re.match(r"^(`{3,})[\w-]*$", stripped)
            if match:
                fence = match.group(1)
                continue
            if stripped.startswith("## "):
                return None
            continue
        if stripped == fence:
            return block
        block.append(line)
    return block or None


def _ordered_subsequence(
    required: Sequence[Heading], found: Sequence[Heading]
) -> list[Heading]:
    """The required headings not found in order; empty means the shape holds."""
    missing: list[Heading] = []
    cursor = 0
    for expected in required:
        matched = False
        while cursor < len(found):
            candidate = found[cursor]
            cursor += 1
            if candidate.level != expected.level:
                continue
            if candidate.prefix.startswith(expected.prefix):
                matched = True
                break
        if not matched:
            missing.append(expected)
    return missing


def verify_contract(
    path: Path, contract: Contract, installed_version: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Validate one contract file; returns ``(issues, summary)``."""
    issues: list[dict[str, Any]] = []
    artifact = contract.filename
    if not path.is_file():
        issues.append(
            _issue(
                "error",
                "TEMPLATE_INVALID",
                "contract",
                f"the {contract.name} contract is missing at {path}",
                artifact=artifact,
            )
        )
        return issues, {"name": contract.name, "path": str(path), "present": False}

    try:
        document = frontmatter.loads(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        issues.append(
            _issue(
                "error",
                "TEMPLATE_INVALID",
                "frontmatter",
                f"the {contract.name} contract is unreadable: {exc}",
                artifact=artifact,
            )
        )
        return issues, {"name": contract.name, "path": str(path), "present": True}
    metadata = document.metadata if isinstance(document.metadata, dict) else {}

    if str(metadata.get("template") or "") != contract.name:
        issues.append(
            _issue(
                "error",
                "TEMPLATE_INVALID",
                "template",
                f"the contract declares template {metadata.get('template')!r}, "
                f"expected {contract.name!r}",
                artifact=artifact,
            )
        )

    declared = metadata.get("template_version")
    if not isinstance(declared, int) or isinstance(declared, bool) or declared < 1:
        issues.append(
            _issue(
                "error",
                "TEMPLATE_INVALID",
                "template_version",
                "template_version must be a positive integer",
                artifact=artifact,
            )
        )
    elif declared > installed_version:
        issues.append(
            _issue(
                "error",
                "TEMPLATE_TOO_NEW",
                "template_version",
                f"the contract is template_version {declared} but this helper installs "
                f"{installed_version}",
                artifact=artifact,
            )
        )
    elif declared < installed_version:
        issues.append(
            _issue(
                "error",
                "TEMPLATE_MIGRATION_REQUIRED",
                "template_version",
                f"the contract is template_version {declared}; run `templates migrate` "
                f"for the installed {installed_version}",
                artifact=artifact,
            )
        )

    schema = metadata.get("schema_version")
    if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1:
        issues.append(
            _issue(
                "error",
                "TEMPLATE_INVALID",
                "schema_version",
                "schema_version must be a positive integer",
                artifact=artifact,
            )
        )
    if not str(metadata.get("applies_to") or "").strip():
        issues.append(
            _issue(
                "error",
                "TEMPLATE_INVALID",
                "applies_to",
                "the contract must name the live path it applies to",
                artifact=artifact,
            )
        )

    if contract.headings:
        block = _skeleton_block(document.content)
        if block is None:
            issues.append(
                _issue(
                    "error",
                    "TEMPLATE_INVALID",
                    "rendered_body_skeleton",
                    "the contract has no `## Rendered body skeleton` fenced block",
                    artifact=artifact,
                )
            )
        else:
            declared_headings = _headings("\n".join(block))
            for heading in _ordered_subsequence(contract.headings, declared_headings):
                issues.append(
                    _issue(
                        "error",
                        "CONTRACT_HEADING_MISSING",
                        "rendered_body_skeleton",
                        f"the skeleton is missing the heading {heading.prefix!r} in order",
                        artifact=artifact,
                    )
                )

    return issues, {
        "name": contract.name,
        "path": str(path),
        "present": True,
        "template_version": declared,
        "schema_version": schema,
    }


def verify_body(
    text: str, headings: Sequence[Heading], *, artifact: str
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    found = _headings(text)
    for heading in _ordered_subsequence(headings, found):
        issues.append(
            _issue(
                "error",
                "HEADING_MISSING",
                "body",
                f"the rendered body is missing {heading.prefix!r} or has it out of order",
                artifact=artifact,
            )
        )
    return issues


def _collect_issues(issues: Iterable[dict[str, Any]]) -> tuple[list[dict], list[dict]]:
    errors = [issue for issue in issues if issue.get("severity") == "error"]
    warnings = [issue for issue in issues if issue.get("severity") != "error"]
    return errors, warnings


def verify(
    vault: Path,
    *,
    check_live: bool = False,
    strict: bool = False,
    template_dir: Path | None = None,
) -> dict[str, Any]:
    """Run the full verify and return the raw report.

    The command layer turns the report into an envelope; keeping this pure makes
    the checker itself testable through the CLI and the manifest meta-test.
    """
    vault = Path(vault)
    root = Path(template_dir) if template_dir is not None else vault / TEMPLATES_DIR
    issues: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for contract in contracts():
        path = root / contract.filename
        found, summary = verify_contract(path, contract, contract.installed_version)
        issues.extend(found)
        summaries.append(summary)

    live: list[dict[str, Any]] = []
    live_issues: list[dict[str, Any]] = []
    if check_live:
        from . import live as live_module

        live, live_issues = live_module.verify_live(vault)
        issues.extend(live_issues)

    errors, warnings = _collect_issues(issues)
    if strict:
        errors = errors + [
            {**warning, "severity": "error", "code": "STRICT_" + str(warning.get("code"))}
            for warning in warnings
        ]
        warnings = []
    return {
        "vault": str(vault),
        "template_dir": str(root),
        "contracts_checked": len([item for item in summaries if item.get("present")]),
        "contracts": [item["name"] + "-template.md" for item in summaries],
        "live_checked": len(live),
        "live": live,
        "errors": errors,
        "warnings": warnings,
        "strict": bool(strict),
    }


__all__ = (
    "Contract",
    "Heading",
    "contracts",
    "migrate_live",
    "verify",
    "verify_body",
    "verify_contract",
)


_VERSION_LINE = re.compile(r"(?m)^template_version:\s*[^\n]*$")
_SCHEMA_LINE = re.compile(r"(?m)^schema_version:\s*[^\n]*$")


def _bump_version(text: str, version: int) -> str:
    """Replace or insert a top-level ``template_version`` without reformatting."""
    if _VERSION_LINE.search(text):
        return _VERSION_LINE.sub(f"template_version: {version}", text, count=1)
    if _SCHEMA_LINE.search(text):
        return _SCHEMA_LINE.sub(
            lambda match: f"{match.group(0)}\ntemplate_version: {version}", text, count=1
        )
    return text


def migrate_live(vault: Path, *, dry_run: bool = False) -> dict[str, Any]:
    """Bump every live artifact older than the installed version.

    Only ``template_version`` changes. A newer artifact is reported and left
    alone; a closed snapshot is frozen and reported, never rewritten.
    """
    from . import atomic, carry, dedup, faults, metrics, review
    from . import live as live_module

    installed = {
        "draft": model.TEMPLATE_VERSION,
        "manager-review": review.TEMPLATE_VERSION,
        "carry-review": carry.TEMPLATE_VERSION,
        "dedup-log": dedup.LOG_TEMPLATE_VERSION,
        "metrics-log": metrics.TEMPLATE_VERSION,
        "metrics-snapshot": metrics.TEMPLATE_VERSION,
        "fault-ledger": faults.TEMPLATE_VERSION,
    }
    migrated: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for kind, sprint, path in live_module._live_paths(Path(vault)):
        version = installed.get(kind)
        if version is None:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            skipped.append({"path": str(path), "reason": f"unreadable: {exc}"})
            continue
        match = _VERSION_LINE.search(text)
        current = None
        if match:
            tail = match.group(0).split(":", 1)[1].strip()
            try:
                current = int(tail)
            except ValueError:
                current = None
        if current == version:
            continue
        if current is not None and current > version:
            skipped.append(
                {
                    "path": str(path),
                    "kind": kind,
                    "from": current,
                    "reason": "newer_than_installed",
                }
            )
            continue
        if kind == "metrics-snapshot":
            skipped.append(
                {
                    "path": str(path),
                    "kind": kind,
                    "from": current,
                    "reason": "immutable_snapshot",
                }
            )
            continue
        row = {"path": str(path), "kind": kind, "from": current, "to": version}
        if not dry_run:
            atomic.atomic_write_text(path, _bump_version(text, version))
        migrated.append(row)
    return {
        "vault": str(vault),
        "migrated": migrated,
        "skipped": skipped,
        "dry_run": bool(dry_run),
    }
