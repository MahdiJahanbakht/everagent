"""Deterministic helper runtime for the per-user task flow.

The model decides intent and prose; this package decides truth and writes.
Every command prints one JSON envelope on stdout (see :mod:`tasklib.envelope`),
logs to stderr, and reports a code declared in ``manifest.json``.
"""

from __future__ import annotations

SCHEMA_VERSION = 1

__all__ = ["SCHEMA_VERSION"]
