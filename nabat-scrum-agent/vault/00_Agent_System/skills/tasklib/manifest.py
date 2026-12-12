"""Load ``manifest.json``: the authoritative command and code registry.

The manifest is plain data on purpose. It names every command, the skill that
owns it, and every code a command may emit together with its exit code, so a
new command cannot invent either.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

MANIFEST_PATH = Path(__file__).resolve().with_name("manifest.json")


def load(path: Path | None = None) -> dict[str, Any]:
    source = Path(path) if path is not None else MANIFEST_PATH
    raw = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{source} must contain a JSON object")
    return raw


def api(path: Path | None = None) -> "Manifest":
    return Manifest(load(path))


class Manifest:
    """Read-only view over the raw manifest document."""

    def __init__(self, raw: dict[str, Any]) -> None:
        self.raw = raw

    @property
    def commands(self) -> list[dict[str, Any]]:
        return list(self.raw.get("commands") or [])

    @property
    def codes(self) -> dict[str, dict[str, Any]]:
        return dict(self.raw.get("codes") or {})

    def command(self, name: str) -> dict[str, Any]:
        for command in self.commands:
            if command.get("name") == name:
                return command
        raise KeyError(f"command {name!r} is not declared in manifest.json")

    def code(self, name: str) -> dict[str, Any]:
        try:
            return self.codes[name]
        except KeyError as exc:
            raise KeyError(f"code {name!r} is not declared in manifest.json") from exc

    def exit_code(self, name: str) -> int:
        return int(self.code(name)["exit_code"])

    def readers(self) -> tuple[str, ...]:
        """The declared reader vocabulary, in the manifest's order."""
        return tuple(self.raw.get("readers") or ())

    def reader(self, name: str) -> str | None:
        """The audience a code is for: ``person``, ``operator`` or ``agent``."""
        return self.code(name).get("reader")

    def is_ok(self, name: str) -> bool:
        return bool(self.code(name)["ok"])

    def feature_modes(self) -> tuple[str, ...]:
        switch = self.raw.get("feature_switch") or {}
        return tuple(switch.get("modes") or ())

    def feature_path(self) -> str:
        switch = self.raw.get("feature_switch") or {}
        return str(switch.get("path") or "01_Sprints/.task-feature.yaml")

    def lock_timeout(self) -> float:
        lock = self.raw.get("lock") or {}
        return float(lock.get("timeout_seconds") or 10)
