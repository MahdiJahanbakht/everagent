"""Actor normalization and the admin authority for the feature switch.

``MM_ADMIN_USERS`` is the sole authority (D17): a descriptive role elsewhere
never grants power. Comparison trims whitespace, strips one leading ``@`` and
ignores case.
"""

from __future__ import annotations

import os
from typing import Any, Iterable, Mapping, Sequence


def normalize(actor: str | None) -> str:
    return str(actor or "").strip().lstrip("@").strip().lower()


def admins(env: dict[str, str] | None = None) -> list[str]:
    source = env if env is not None else os.environ
    raw = source.get("MM_ADMIN_USERS") or ""
    return [normalize(part) for part in raw.split(",") if normalize(part)]


def is_admin(actor: str | None, env: dict[str, str] | None = None) -> bool:
    candidate = normalize(actor)
    return bool(candidate) and candidate in admins(env)


def require_admin(actor: str | None, env: dict[str, str] | None = None) -> str:
    candidate = normalize(actor)
    if not candidate or not is_admin(candidate, env):
        from .errors import Unauthorized

        raise Unauthorized(
            "this command is admin-only; MM_ADMIN_USERS does not list the actor",
            details={"actor": candidate or None, "authority": "MM_ADMIN_USERS"},
        )
    return candidate


def actors(env: dict[str, str] | None = None) -> Iterable[str]:
    return admins(env)


def refuse_self_decision(
    admin: str,
    roles: Sequence[str],
    *,
    subject: str,
    env: Mapping[str, str] | None,
    details: Mapping[str, Any],
    deadlock_outcome: str,
) -> None:
    """D17: an admin never decides their own matter; a deadlock is reported.

    ``roles`` is every excluded relation the admin holds (empty means none, and
    the call returns). With a second admin the caller is refused and pointed at
    them; without one the deadlock is reported — nothing is ever auto-approved.
    """
    if not roles:
        return
    from .errors import TaskError, Unauthorized

    role = str(roles[0])
    others = [name for name in admins(dict(env) if env is not None else None) if name != admin]
    facts = {
        "actor": admin,
        "role": role,
        "roles": [str(item) for item in roles],
        **details,
    }
    if others:
        raise Unauthorized(
            f"{admin} is the {role} of {subject}, so another admin must decide it",
            code="SELF_DECISION_EXCLUDED",
            details={**facts, "available_admins": others},
        )
    raise TaskError(
        f"self-decision is excluded and no second admin exists; {deadlock_outcome}",
        code="ADMIN_DEADLOCK",
        details={**facts, "admins": [admin]},
    )
