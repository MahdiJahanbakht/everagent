"""``plan show`` and ``plan check``: the plan version and the review gate.

Both are lock-free reads. They never write, never prompt for consent, and never
open a batch: ``plan check`` is the gate the review flow (#26) will consult
before it does.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .. import capacity as capacity_engine
from .. import envelope, plan as plan_engine
from . import draft as draft_commands

SKILL = "task-intake"


def _load(
    vault: Path,
    *,
    sprint: str,
    actor: str,
    developer: str | None,
    env: dict[str, str] | None,
):
    identity = draft_commands.resolve_identity(vault, actor, developer, env=env)
    sprint_name = draft_commands._safe_sprint_name(sprint)
    path = draft_commands.draft_path(vault, sprint_name, identity.developer.username)
    metadata, _body = draft_commands.load_draft(path)
    return identity, sprint_name, path, metadata


def plan_data(
    path: Path, metadata: Mapping[str, Any], *, include_bundle: bool = False
) -> dict[str, Any]:
    """The one shape both read commands and the consent command return."""
    gate = plan_engine.review_gate(metadata)
    data: dict[str, Any] = {
        "path": str(path),
        "sprint": metadata.get("sprint"),
        "sprint_number": metadata.get("sprint_number"),
        "developer": metadata.get("developer"),
        "revision": metadata.get("revision"),
        "plan_version": gate.plan_version,
        "task_count": gate.task_count,
        "overload_consent": plan_engine.consent_status(metadata),
        "capacity": capacity_engine.draft_view(metadata),
        "gate": gate.to_dict(),
    }
    if include_bundle:
        data["consent_bundle"] = plan_engine.consent_bundle(metadata)
    return data


def show(
    vault: Path,
    *,
    sprint: str,
    actor: str,
    developer: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    identity, sprint_name, path, metadata = _load(
        vault, sprint=sprint, actor=actor, developer=developer, env=env
    )
    data = plan_data(path, metadata, include_bundle=True)
    gate = data["gate"]
    state = "open" if gate["open"] else "blocked: " + ", ".join(gate["reasons"])
    return envelope.ok(
        f"Plan {identity.developer.username} · {sprint_name}: {data['plan_version']} · "
        f"review {state}",
        data=data,
    )


def check(
    vault: Path,
    *,
    sprint: str,
    actor: str,
    developer: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    identity, sprint_name, path, metadata = _load(
        vault, sprint=sprint, actor=actor, developer=developer, env=env
    )
    data = plan_data(path, metadata, include_bundle=False)
    gate = data["gate"]
    state = "open" if gate["open"] else "blocked: " + ", ".join(gate["reasons"])
    return envelope.ok(
        f"Review gate for {identity.developer.username} · {sprint_name} is {state}",
        data=data,
    )
