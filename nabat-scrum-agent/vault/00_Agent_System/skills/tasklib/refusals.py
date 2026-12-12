"""The one refusal ledger per person per sprint.

A person's *no* is remembered once per sprint, by the normalised content key,
whether the work arrived as a peer request (``request decline``) or as a
manager-assigned task (``task decline``). The same content then cannot come
back through the other door: a peer refusal blocks ``task assign`` and a task
refusal blocks ``request create``.

The ledger is ``01_Sprints/<Sprint>/planning/refusals.yaml``. It is append-only
and written by the two decline commands only; a read never rewrites it. Content
is compared with :func:`content_key`, the single definition of "the same work".
The one sanctioned exception is the reasoned, marked, band-gated manager
override after a contest; it is not written here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import yaml

from . import atomic, dedup, locking

SCHEMA_VERSION = 1
LEDGER_RELATIVE = "01_Sprints/{sprint}/planning/refusals.yaml"
SOURCES = ("peer_request", "task_assign")


def ledger_path(vault: Path, sprint: str) -> Path:
    return Path(vault) / LEDGER_RELATIVE.format(sprint=sprint)


def content_key(task: Mapping[str, Any]) -> tuple[str, str, str, tuple[str, ...], float]:
    """The material content that defines "the same work" for a refusal.

    Title, cause, solution, the ordered acceptance criteria, and hours. An
    emphasis-only change is the same work; a materially revised ask is not.
    """
    criteria = task.get("acceptance_criteria")
    hours = task.get("hours_needed")
    return (
        dedup.normalize_text(task.get("title")),
        dedup.normalize_text(task.get("cause")),
        dedup.normalize_text(task.get("proposed_solution")),
        tuple(dedup.normalize_text(item) for item in criteria or []),
        float(hours) if isinstance(hours, (int, float)) and not isinstance(hours, bool) else 0.0,
    )


def _read(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"version": SCHEMA_VERSION, "entries": []}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {"version": SCHEMA_VERSION, "entries": []}
    if not isinstance(raw, Mapping):
        return {"version": SCHEMA_VERSION, "entries": []}
    entries = raw.get("entries")
    if not isinstance(entries, list):
        entries = []
    return {"version": SCHEMA_VERSION, "entries": [item for item in entries if isinstance(item, Mapping)]}


def entries(vault: Path, sprint: str) -> list[dict[str, Any]]:
    """Every refusal recorded for the sprint, in append order."""
    return [dict(item) for item in _read(ledger_path(vault, sprint))["entries"]]


def _normalised(value: Any) -> list[Any]:
    if not isinstance(value, (list, tuple)):
        return []
    return list(value)


def _same(row: Mapping[str, Any], key: tuple[Any, ...]) -> bool:
    stored = row.get("content_key")
    if not isinstance(stored, (list, tuple)) or len(stored) != len(key):
        return False
    for left, right in zip(_normalised(stored), key):
        if isinstance(right, tuple):
            if tuple(_normalised(left)) != right:
                return False
        elif isinstance(right, float):
            try:
                if abs(float(left) - right) > 1e-9:
                    return False
            except (TypeError, ValueError):
                return False
        elif left != right:
            return False
    return True


def find(
    vault: Path, *, sprint: str, developer: str, key: tuple[Any, ...]
) -> dict[str, Any] | None:
    """The first refusal of the same content by this person in this sprint."""
    for row in entries(vault, sprint):
        if str(row.get("developer") or "") != str(developer):
            continue
        if _same(row, key):
            return row
    return None


def record(
    vault: Path,
    *,
    sprint: str,
    developer: str,
    source: str,
    ref: str,
    content: Mapping[str, Any],
    at: str,
) -> dict[str, Any]:
    """Append one refusal; a retry of the same refusal is a no-op."""
    if source not in SOURCES:
        raise ValueError(f"unknown refusal source {source!r}; expected one of {SOURCES}")
    path = ledger_path(vault, sprint)
    key = content_key(content)
    with locking.lock_for(path):
        document = _read(path)
        rows = document["entries"]
        for row in rows:
            if (
                str(row.get("developer") or "") == str(developer)
                and str(row.get("ref") or "") == str(ref)
                and str(row.get("source") or "") == source
            ):
                return dict(row)
        row = {
            "at": at,
            "developer": str(developer),
            "source": source,
            "ref": str(ref),
            "content_key": [
                key[0],
                key[1],
                key[2],
                list(key[3]),
                key[4],
            ],
        }
        rows.append(row)
        document["version"] = SCHEMA_VERSION
        atomic.atomic_write_text(
            path,
            yaml.safe_dump(document, sort_keys=False, allow_unicode=True),
        )
    return row


__all__ = (
    "SCHEMA_VERSION",
    "LEDGER_RELATIVE",
    "SOURCES",
    "ledger_path",
    "content_key",
    "entries",
    "find",
    "record",
)
