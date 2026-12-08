#!/usr/bin/env python3
"""Thin entry point for the deterministic lifecycle tick.

The composition lives in ``tasklib.tick``; this script only makes the skill
runnable with the vault in place, exactly like ``sprint_state.py``:

    python3 .../sprint-lifecycle/tick.py tick --vault /workspace/vault
    python3 .../sprint-lifecycle/tick.py catch-up --vault /workspace/vault --reason startup
    python3 .../sprint-lifecycle/tick.py status --vault /workspace/vault

Every invocation prints one JSON envelope and uses the shared exit codes
(0 success, 2 handled error, 3 unexpected, 4 usage).
"""

from __future__ import annotations

import sys
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parents[1]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib.entrypoint import main_for_skill  # noqa: E402

VERBS = ("tick", "catch-up", "status")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    verb = args[0] if args and args[0] in VERBS else "tick"
    rest = args[1:] if args and args[0] in VERBS else args
    return main_for_skill("sprint-lifecycle", ["scheduler", verb, *rest])


if __name__ == "__main__":
    raise SystemExit(main())
