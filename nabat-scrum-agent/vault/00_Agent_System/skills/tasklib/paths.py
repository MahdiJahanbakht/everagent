"""Vault path resolution shared by every command.

A skill runs the helper from inside the vault (``00_Agent_System/skills``), so
the package itself is the last-resort anchor. ``--vault`` wins, then
``VAULT_PATH`` (set by the container entrypoint), then the anchor.
"""

from __future__ import annotations

import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
SKILLS_DIR = PACKAGE_DIR.parent
VAULT_ROOT = SKILLS_DIR.parents[1]


def resolve_vault(value: str | os.PathLike[str] | None = None) -> Path:
    if value:
        return Path(value).expanduser().resolve()
    configured = os.environ.get("VAULT_PATH")
    if configured:
        return Path(configured).expanduser().resolve()
    return VAULT_ROOT


def feature_switch_path(vault: Path, relative: str = "01_Sprints/.task-feature.yaml") -> Path:
    return vault / relative


def inside_vault(vault: Path, path: Path) -> Path:
    """Reject a write outside the vault so a bad argument cannot escape it."""
    resolved = path.expanduser().resolve()
    if resolved != vault and vault not in resolved.parents:
        raise ValueError(f"{resolved} is outside the vault {vault}")
    return resolved
