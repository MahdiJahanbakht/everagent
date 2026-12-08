"""Per-skill entry points: register only that skill's commands.

The full ``cli.py`` stays the unrestricted helper (a human operator or an
integration may call any command). Each skill ships a thin entry point that
asks this module for its owner's command list and hands it to the parser, so a
``task-intake`` process cannot dispatch ``review accept`` even if a model asks
it to. ``manifest.json`` remains the single source of ownership.
"""

from __future__ import annotations

from typing import Sequence

from . import cli, manifest

ENTRY_POINTS = {
    "task-intake": "task-intake/helper.py",
    "task-approval": "task-approval/helper.py",
    "task-scheduler": "task-scheduler/helper.py",
    "sprint-lifecycle": "sprint-lifecycle/tick.py",
}


def known_skills() -> tuple[str, ...]:
    return tuple(ENTRY_POINTS)


def commands_for_skill(skill: str) -> list[str]:
    if skill not in ENTRY_POINTS:
        raise KeyError(f"unknown skill {skill!r}; expected one of {sorted(ENTRY_POINTS)}")
    return [
        command["name"]
        for command in manifest.api().commands
        if command.get("skill") == skill
    ]


def main_for_skill(skill: str, argv: Sequence[str] | None = None) -> int:
    return cli.main(list(argv) if argv is not None else None, skill=skill)


__all__ = ("ENTRY_POINTS", "commands_for_skill", "known_skills", "main_for_skill")
