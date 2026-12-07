"""``sample``: the runtime smoke command.

It is deliberately the smallest real mutation the runtime can perform: read a
counter record, increment it, and write it back atomically under the record
lock. Operators use it to prove the envelope, the fail-closed switch, the lock,
and the atomic write from the CLI (for example during the kill-switch drill
without touching a Draft).

One write, one lock, one envelope. With ``--dry-run`` (or a ``dry_run`` switch)
it reads, plans, and writes nothing — not even a lock file.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from .. import atomic, diagnostics, envelope, feature, locking, paths
from ..errors import UsageError

SKILL = "task-approval"
RECORD_RELATIVE = "01_Sprints/.task-sample.json"
RECORD_SCHEMA_VERSION = 1


def run(
    vault: Path,
    *,
    record: Path | None = None,
    actor: str = "unknown",
    dry_run: bool = False,
    hold_ms: int = 0,
    lock_timeout: float | None = None,
) -> envelope.Envelope:
    state, effective_dry_run = feature.gate(vault, dry_run)

    try:
        target = paths.inside_vault(vault, _resolve_record(vault, record))
    except ValueError as exc:
        raise UsageError(str(exc), details={"record": str(record)}) from exc
    current, warnings = _read_counter(target)
    warnings = list(state.warnings) + warnings

    if effective_dry_run:
        return envelope.ok(
            "dry run: sample would record one write",
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "write",
                        "path": str(target),
                        "counter_from": current,
                        "counter_to": current + 1,
                    }
                ]
            },
            data={"mode": state.mode, "record": str(target), "counter": current},
            warnings=warnings,
        )

    with locking.lock_for(target, timeout=lock_timeout):
        if hold_ms > 0:
            time.sleep(min(hold_ms, 30_000) / 1000)
        current, read_warnings = _read_counter(target)
        warnings.extend(read_warnings)
        document = {
            "schema_version": RECORD_SCHEMA_VERSION,
            "counter": current + 1,
            "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "updated_by": str(actor or "unknown").strip().lstrip("@") or "unknown",
        }
        atomic.atomic_write_text(target, json.dumps(document, indent=2, sort_keys=True) + "\n")

    diagnostics.log("sample.recorded", path=str(target), counter=document["counter"])
    return envelope.ok(
        "sample recorded one write",
        data={
            "mode": state.mode,
            "record": str(target),
            "counter": document["counter"],
            "updated_by": document["updated_by"],
        },
        warnings=warnings,
    )


def _resolve_record(vault: Path, record: Path | None) -> Path:
    if record is None:
        return vault / RECORD_RELATIVE
    candidate = Path(record).expanduser()
    return candidate if candidate.is_absolute() else vault / candidate


def _read_counter(path: Path) -> tuple[int, list[str]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0, []
    except (OSError, ValueError) as exc:
        return 0, [f"ignored an unreadable sample record ({exc}); starting from zero"]
    counter = raw.get("counter") if isinstance(raw, dict) else None
    if not isinstance(counter, int) or isinstance(counter, bool) or counter < 0:
        return 0, ["ignored a sample record without a counter; starting from zero"]
    return counter, []
