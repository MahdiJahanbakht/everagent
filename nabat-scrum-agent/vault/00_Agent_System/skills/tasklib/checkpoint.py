"""Best-effort checkpoint commits for the vault.

Checkpoints are the only Git writes the intake flow performs: task ready, task
cancelled, declarations confirmed, submitted, and (from the scheduler) the day
boundary or a stop. A checkpoint never blocks the conversation. A missing
repository, an unrelated repository root, no changes, a failed commit, a missing
remote, or a failed push all come back as warnings; the local Draft stays
authoritative and the next checkpoint retries with a rebase before pushing.

The vault is expected to be its own Git repository. When it is only a directory
inside some other repository, the checkpoint refuses to touch the outer index
and warns instead.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from . import language

EVENTS = (
    "task ready",
    "task cancelled",
    "declarations confirmed",
    "submitted",
    "task written",
    "day boundary",
    "stop",
)

_GIT_TIMEOUT = 20
_AUTHOR = ("-c", "user.name=nabat-intake", "-c", "user.email=nabat-intake@localhost")
# Only these paths belong to the intake helper. Staging the whole vault would
# sweep in core-memory edits and another developer's in-flight Draft.
OPERATIONAL_PATHS = ("01_Sprints", "02_Daily_Reports")


def message(developer: str, sprint: str, event: str) -> str:
    """The one intake commit message (D9): Persian subject, Latin ids."""
    return language.vault_commit(
        "intake", developer=developer, sprint=sprint, phase=event
    )


def _run(vault: Path, *args: str, timeout: int = _GIT_TIMEOUT) -> subprocess.CompletedProcess:
    environment = dict(os.environ)
    environment.setdefault("GIT_TERMINAL_PROMPT", "0")
    environment.setdefault("GIT_ASKPASS", "true")
    return subprocess.run(
        ["git", "-C", str(vault), *args],
        capture_output=True,
        text=True,
        env=environment,
        timeout=timeout,
    )


def _root(vault: Path) -> Path | None:
    result = _run(vault, "rev-parse", "--show-toplevel")
    if result.returncode != 0:
        return None
    root = result.stdout.strip()
    if not root:
        return None
    try:
        return Path(root).resolve()
    except OSError:
        return None


def _has_changes(vault: Path) -> bool:
    result = _run(vault, "status", "--porcelain")
    return result.returncode == 0 and bool(result.stdout.strip())


def _has_remote(vault: Path) -> bool:
    result = _run(vault, "remote")
    return result.returncode == 0 and bool(result.stdout.strip())


def checkpoint(
    vault: Path,
    *,
    developer: str,
    sprint: str,
    event: str,
) -> list[str]:
    """Commit the vault at a checkpoint; return warnings, never raise."""
    warnings: list[str] = []
    vault = Path(vault)
    try:
        root = _root(vault)
        if root is None:
            return [
                f"checkpoint skipped: {vault} is not a Git repository; the Draft is saved locally"
            ]
        if root != vault.resolve():
            return [
                "checkpoint skipped: the vault is not the root of its Git repository; "
                "the Draft is saved locally"
            ]
        if not _has_changes(vault):
            return ["checkpoint skipped: no vault changes to commit"]

        paths = [name for name in OPERATIONAL_PATHS if (vault / name).exists()]
        if not paths:
            return [
                "checkpoint skipped: no operational vault changes to commit"
            ]
        staged = _run(vault, "add", "-A", "--", *paths)
        if staged.returncode != 0:
            return [f"checkpoint skipped: git add failed ({staged.stderr.strip()})"]
        pending = _run(vault, "diff", "--cached", "--quiet")
        if pending.returncode == 0:
            return [
                "checkpoint skipped: no operational vault changes to commit"
            ]

        committed = _run(vault, *_AUTHOR, "commit", "-m", message(developer, sprint, event))
        if committed.returncode != 0:
            return [f"checkpoint commit failed ({committed.stderr.strip()}); the Draft is saved locally"]

        if not _has_remote(vault):
            return ["checkpoint committed locally; no git remote is configured to push"]
        pushed = _run(vault, "push")
        if pushed.returncode == 0:
            return warnings
        rebased = _run(vault, "pull", "--rebase", "--autostash")
        if rebased.returncode == 0:
            pushed = _run(vault, "push")
        if pushed.returncode != 0:
            warnings.append(
                "checkpoint committed locally but the push failed; "
                "the next checkpoint retries with pull --rebase"
            )
        return warnings
    except subprocess.TimeoutExpired:
        return ["checkpoint skipped: git did not finish in time; the Draft is saved locally"]
    except Exception as exc:  # never a blocker
        return [f"checkpoint skipped: {exc}; the Draft is saved locally"]
