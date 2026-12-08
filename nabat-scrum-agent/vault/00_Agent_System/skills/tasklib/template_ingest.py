"""Parse the pasted sprint template into per-block facts.

The admin pastes chunks of ``sprint-input-template.md``; this module is the pure
half of ingestion. It knows when a paste is complete, how to split ``### Task:``
blocks, how to read the fenced fields, and how to normalize a title for the
title+assignee idempotency check. It performs no I/O, allocates no ids, and
writes no Draft: the command layer owns identity, locks, files, and audit.

A block is only a *candidate*. The command resolves the assignee against
``team-mapping.yaml`` and validates each value through :mod:`tasklib.intake`; a
block that fails is reported, never guessed at.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from . import intake

SCHEMA_VERSION = 1

_BLOCK_START = re.compile(r"^\s{0,3}#{3,}\s*Task\s*:\s*(?P<title>.*)$", re.IGNORECASE)
_SECTION_HEADING = re.compile(r"^\s{0,3}#{1,2}\s+\S")
_FIELD = re.compile(
    r"^\s*[-*]\s+\*\*(?P<name>[^*]+?)\*\*\s*:?\s*(?P<value>.*)$"
)
_CRITERION = re.compile(r"^\s*[-*]\s*\[[ xX]\]\s*(?P<value>.*)$")
_NOTES_HEADING = re.compile(r"^\s*#{2,6}\s+Notes\s*$", re.IGNORECASE)

_FIELD_ALIASES = {
    "assignee": "assignee",
    "owner": "assignee",
    "cause": "cause",
    "reason": "cause",
    "why": "cause",
    "proposedsolution": "proposed_solution",
    "solution": "proposed_solution",
    "how": "proposed_solution",
    "acceptancecriteria": "acceptance_criteria",
    "criteria": "acceptance_criteria",
    "acceptance": "acceptance_criteria",
    "hoursneeded": "hours_needed",
    "hours": "hours_needed",
    "estimate": "hours_needed",
    "title": "title",
}

_CONTINUATION_FIELDS = ("cause", "proposed_solution")


@dataclass
class ParsedBlock:
    """One ``### Task:`` block, parsed but not yet mapped or validated."""

    index: int
    title: str | None = None
    assignee: str | None = None
    cause: str | None = None
    proposed_solution: str | None = None
    acceptance_criteria: list[str] = field(default_factory=list)
    hours_needed: int | float | None = None
    errors: list[dict[str, Any]] = field(default_factory=list)
    invalid_fields: list[dict[str, Any]] = field(default_factory=list)

    def error(self, code: str, reason: str) -> None:
        self.errors.append({"block": self.index, "code": code, "reason": reason})

    def missing(self) -> list[str]:
        """The required fields the block still lacks, in intake order."""
        missing: list[str] = []
        if not _text(self.title):
            missing.append("title")
        if not _text(self.cause):
            missing.append("cause")
        if not _text(self.proposed_solution):
            missing.append("proposed_solution")
        if not self.acceptance_criteria:
            missing.append("acceptance_criteria")
        if not intake.hours_accepted(self.hours_needed):
            missing.append("hours_needed")
        return missing

    def to_summary(self) -> dict[str, Any]:
        return {
            "block": self.index,
            "title": self.title,
            "assignee": self.assignee,
            "missing_fields": self.missing(),
            "errors": list(self.errors),
        }


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _clean(value: str | None) -> str | None:
    """Trim a value; an untouched bracketed placeholder is treated as empty."""
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("[") and text.endswith("]"):
        return None
    return text


def completion_signal(text: str) -> str | None:
    """The explicit end of a paste: ``END OF PLAN``, ``DONE``, or ``## Notes``."""
    for raw in str(text or "").splitlines():
        if _NOTES_HEADING.match(raw):
            return "## Notes"
        stripped = raw.strip().strip("*`_ ").strip()
        upper = stripped.upper().rstrip(".!").strip()
        if upper == "END OF PLAN":
            return "END OF PLAN"
        if upper == "DONE":
            return "DONE"
    return None


def normalize_title(title: Any) -> str:
    """Comparison key for title+assignee idempotency (not dedup scoring)."""
    text = unicodedata.normalize("NFKC", str(title or "")).casefold().strip()
    return re.sub(r"\s+", " ", text)


def _field_name(raw: str) -> str | None:
    key = re.sub(r"[^a-z]", "", str(raw or "").lower())
    if key in _FIELD_ALIASES:
        return _FIELD_ALIASES[key]
    if key.startswith("acceptance") or key.startswith("criteri"):
        return "acceptance_criteria"
    if key.startswith("proposedsolution"):
        return "proposed_solution"
    if key.startswith("hour"):
        return "hours_needed"
    return None


def _split_blocks(text: str) -> list[tuple[str, list[str]]]:
    blocks: list[tuple[str, list[str]]] = []
    current_title: str | None = None
    current_lines: list[str] = []

    def finish() -> None:
        nonlocal current_title, current_lines
        if current_title is not None:
            blocks.append((current_title, current_lines))
        current_title, current_lines = None, []

    for line in str(text or "").splitlines():
        start = _BLOCK_START.match(line)
        if start:
            finish()
            current_title = start.group("title")
            current_lines = []
            continue
        if current_title is None:
            continue
        if _SECTION_HEADING.match(line):
            finish()
            continue
        current_lines.append(line)
    finish()
    return blocks


def _validate_block(block: ParsedBlock) -> None:
    """Parse each supplied value through the intake rules, keeping the block."""
    if not _text(block.title):
        block.error("MISSING_TITLE", "the block has no title, so nothing is created")
    elif block.title is not None and len(block.title) > 255:
        block.error(
            "INVALID_TITLE",
            f"the title is {len(block.title)} characters; the limit is 255",
        )
        block.invalid_fields.append({"field": "title", "code": "INVALID_TITLE"})
    else:
        try:
            block.title = intake.parse_field("title", block.title)
        except intake.FieldValueError as error:
            block.error("INVALID_TITLE", error.what_failed)
            block.invalid_fields.append({"field": "title", "code": error.code})
            block.title = None

    if not _text(block.assignee):
        block.error("MISSING_ASSIGNEE", "the block has no assignee, so nothing is created")

    for field_name in ("cause", "proposed_solution"):
        raw = getattr(block, field_name)
        if not _text(raw):
            continue
        try:
            setattr(block, field_name, intake.parse_field(field_name, raw))
        except intake.FieldValueError as error:
            block.invalid_fields.append({"field": field_name, "code": error.code})
            setattr(block, field_name, None)

    criteria = [item for item in block.acceptance_criteria if _text(item)]
    if criteria:
        try:
            block.acceptance_criteria = intake.parse_field("acceptance_criteria", criteria)
        except intake.FieldValueError as error:
            block.invalid_fields.append(
                {"field": "acceptance_criteria", "code": error.code}
            )
            block.acceptance_criteria = []
    else:
        block.acceptance_criteria = []

    if block.hours_needed is not None:
        try:
            block.hours_needed = intake.parse_field("hours_needed", block.hours_needed)
        except intake.FieldValueError as error:
            block.invalid_fields.append({"field": "hours_needed", "code": error.code})
            block.hours_needed = None


def _parse_block(index: int, raw_title: str, lines: list[str]) -> ParsedBlock:
    block = ParsedBlock(index=index, title=_clean(raw_title))
    current: str | None = None
    hours_raw: str | None = None

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            current = None
            continue

        field_match = _FIELD.match(stripped)
        if field_match:
            current = _field_name(field_match.group("name"))
            value = _clean(field_match.group("value"))
            if current == "assignee":
                block.assignee = value
            elif current == "cause":
                block.cause = value
            elif current == "proposed_solution":
                block.proposed_solution = value
            elif current == "hours_needed":
                hours_raw = value
            elif current == "title" and value:
                block.title = value
            elif current == "acceptance_criteria" and value:
                block.acceptance_criteria.append(value)
            continue

        criterion = _CRITERION.match(stripped)
        if criterion and current == "acceptance_criteria":
            value = _clean(criterion.group("value"))
            if value:
                block.acceptance_criteria.append(value)
            continue

        if current in _CONTINUATION_FIELDS and not stripped.startswith(("-", "*", "#")):
            existing = getattr(block, current)
            setattr(block, current, f"{existing} {stripped}".strip() if existing else stripped)
            continue

        if current == "acceptance_criteria" and stripped.startswith(("- ", "* ")):
            value = _clean(stripped[2:])
            if value:
                block.acceptance_criteria.append(value)

    if hours_raw is not None:
        try:
            block.hours_needed = intake.parse_field("hours_needed", hours_raw)
        except intake.FieldValueError as error:
            block.invalid_fields.append({"field": "hours_needed", "code": error.code})

    _validate_block(block)
    return block


def parse_blocks(text: str) -> list[ParsedBlock]:
    """Every ``### Task:`` block in the paste, in arrival order."""
    return [
        _parse_block(index, title, lines)
        for index, (title, lines) in enumerate(_split_blocks(text), start=1)
    ]


__all__ = (
    "SCHEMA_VERSION",
    "ParsedBlock",
    "completion_signal",
    "normalize_title",
    "parse_blocks",
)
