"""Handled errors, each mapped to a code declared in ``manifest.json``.

A command raises :class:`TaskError` for anything the caller should relay (a
gate, a validation failure, a lock timeout). The CLI turns it into an error
envelope and the manifest's exit code. Anything else is an unexpected
exception and exits 3.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence


class TaskError(Exception):
    """A handled error carrying a manifest code and structured details."""

    code = "INTERNAL_ERROR"

    def __init__(
        self,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
        warnings: Sequence[str] | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        self.message = str(message)
        self.details = dict(details or {})
        self.warnings = list(warnings or [])


class UsageError(TaskError):
    """The invocation is malformed (exit 4)."""

    code = "USAGE_ERROR"


class FeatureDisabled(TaskError):
    """The feature switch blocks the mutation (exit 2)."""

    code = "FEATURE_DISABLED"


class LockTimeout(TaskError):
    """A record or scheduler lock was busy past the timeout (exit 2)."""

    code = "LOCK_TIMEOUT"


class Unauthorized(TaskError):
    """The actor may not run the command (exit 2)."""

    code = "UNAUTHORIZED"
