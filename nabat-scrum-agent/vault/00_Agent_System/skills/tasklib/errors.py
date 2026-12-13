"""Handled errors, each mapped to a code declared in ``manifest.json``.

A command raises :class:`TaskError` for anything the caller should relay (a
gate, a validation failure, a lock timeout). The CLI turns it into an error
envelope and the manifest's exit code. Anything else is an unexpected
exception and exits 3.

Every failure is typed by the reader it is for — ``person``, ``operator`` or
``agent`` (ADR 0004). The manifest declares the reader per code, so a raise
gets its reader from the code it carries; a concrete class declares the reader
of the code it owns, and ``tests/test_readers.py`` fails a class that does not.
A raise passes ``reader=`` only where one code serves two audiences.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

READERS = ("person", "operator", "agent")


class TaskError(Exception):
    """A handled error carrying a manifest code, a reader, and details."""

    code = "INTERNAL_ERROR"
    # No default on purpose: this ``None`` is what the structural test looks
    # for, so a concrete class that forgets to declare a reader fails the build.
    reader: str | None = None

    def __init__(
        self,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
        warnings: Sequence[str] | None = None,
        code: str | None = None,
        reader: str | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        self.message = str(message)
        self.details = dict(details or {})
        self.warnings = list(warnings or [])
        # Only a raise that overrides a mixed-audience code sets this; the
        # envelope otherwise takes the reader from the manifest entry of the
        # code, so the class declaration never overrides a code's own audience.
        self.reader_override = reader


class UsageError(TaskError):
    """The invocation is malformed (exit 4); the agent fixes its own call."""

    code = "USAGE_ERROR"
    reader = "agent"


class FeatureDisabled(TaskError):
    """The feature switch blocks the mutation (exit 2); an admin turns it on."""

    code = "FEATURE_DISABLED"
    reader = "operator"


class LockTimeout(TaskError):
    """A record or scheduler lock was busy past the timeout (exit 2)."""

    code = "LOCK_TIMEOUT"
    reader = "operator"


class Unauthorized(TaskError):
    """The actor may not run the command (exit 2); another person can help."""

    code = "UNAUTHORIZED"
    reader = "person"
