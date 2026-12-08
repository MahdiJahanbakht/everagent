"""The single JSON envelope every command prints on stdout.

Shape (order is part of the contract)::

    {"ok": true, "code": null, "message": "...", "details": {},
     "warnings": [], "data": {}, "dry_run": false}

``code`` is ``null`` on a plain success and a manifest code on a dry run or an
error. Exit codes also come from the manifest: 0 success, 2 handled error,
3 unexpected exception, 4 usage error.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from typing import IO, Any, Mapping, Sequence

from . import manifest as manifest_module

FIELDS = ("ok", "code", "message", "details", "warnings", "data", "dry_run")


@dataclass(frozen=True)
class Envelope:
    ok: bool = True
    code: str | None = None
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "code": self.code,
            "message": self.message,
            "details": dict(self.details),
            "warnings": list(self.warnings),
            "data": dict(self.data),
            "dry_run": self.dry_run,
        }


def ok(
    message: str,
    *,
    data: Mapping[str, Any] | None = None,
    details: Mapping[str, Any] | None = None,
    warnings: Sequence[str] | None = None,
    dry_run: bool = False,
    code: str | None = None,
) -> Envelope:
    return Envelope(
        ok=True,
        code=code,
        message=message,
        details=dict(details or {}),
        warnings=list(warnings or []),
        data=dict(data or {}),
        dry_run=dry_run,
    )


def failure(
    code: str,
    message: str,
    *,
    details: Mapping[str, Any] | None = None,
    warnings: Sequence[str] | None = None,
    data: Mapping[str, Any] | None = None,
    dry_run: bool = False,
) -> Envelope:
    return Envelope(
        ok=False,
        code=code,
        message=message,
        details=dict(details or {}),
        warnings=list(warnings or []),
        data=dict(data or {}),
        dry_run=dry_run,
    )


def validate(envelope: Envelope, registry: "manifest_module.Manifest | None" = None) -> None:
    """Fail loudly if an envelope would break the contract or the manifest."""
    registry = registry or manifest_module.api()
    if envelope.code is None:
        if not envelope.ok:
            raise ValueError("an error envelope needs a manifest code")
    else:
        declared = registry.code(envelope.code)
        if bool(declared["ok"]) != envelope.ok:
            raise ValueError(
                f"code {envelope.code!r} is declared ok={declared['ok']} "
                f"but the envelope says ok={envelope.ok}"
            )
    if envelope.dry_run and envelope.code != "DRY_RUN":
        raise ValueError("a dry-run envelope must carry code DRY_RUN")


def emit(envelope: Envelope, stream: IO[str] | None = None) -> None:
    """Write exactly one compact JSON document plus a newline."""
    stream = stream or sys.stdout
    stream.write(json.dumps(envelope.to_dict(), ensure_ascii=False) + "\n")
    stream.flush()
