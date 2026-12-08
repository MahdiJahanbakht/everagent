"""stderr-only diagnostics.

stdout carries exactly one envelope, so every log line, warning, and traceback
goes to stderr. Log lines are greppable and never contain task content.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from typing import IO, Any


def timestamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def log(event: str, *, level: str = "info", stream: IO[str] | None = None, **fields: Any) -> None:
    stream = stream or sys.stderr
    payload = {"at": timestamp(), "level": level, "event": event}
    payload.update({key: value for key, value in fields.items() if value is not None})
    stream.write("tasklib " + json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    stream.flush()
