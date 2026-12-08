#!/usr/bin/env python3
"""Thin entry point for the task-scheduler skill: only this skill's commands register."""

from __future__ import annotations

import sys
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parents[1]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib.entrypoint import main_for_skill  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main_for_skill("task-scheduler"))
