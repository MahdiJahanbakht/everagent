"""Actor normalization and the admin authority for the feature switch.

``MM_ADMIN_USERS`` is the sole authority: a descriptive role elsewhere never
grants power, and an admin is never asked for a second admin (ADR 0005).
Comparison trims whitespace, strips one leading ``@`` and ignores case.
"""

from __future__ import annotations

import os
from typing import Iterable

# Hermes exports the authenticated sender of the current gateway turn to every
# tool subprocess. It is the only trustworthy source for "who am I talking to";
# MM_ADMIN_USERS, config.yaml, team-mapping.yaml and the previous turn are not.
SESSION_ACTOR_ENV = "HERMES_SESSION_USER_NAME"


def normalize(actor: str | None) -> str:
    return str(actor or "").strip().lstrip("@").strip().lower()


def session_actor(env: dict[str, str] | None = None) -> str:
    """The gateway-authenticated sender of this turn, or ``""`` off-platform."""
    source = env if env is not None else os.environ
    return normalize(source.get(SESSION_ACTOR_ENV) or "")


def bind_actor(actor: str | None, env: dict[str, str] | None = None) -> str:
    """Bind a caller-supplied actor to the gateway-authenticated sender.

    A chat turn may omit ``--actor`` (the helper fills in the sender) but it may
    never name a different person or a service actor. A scheduled or CLI run has
    no session sender and keeps the old behaviour. The model cannot be trusted
    to copy the sender correctly, so this is the enforcement behind the skill's
    identity guard.
    """
    session = session_actor(env)
    if not session:
        return normalize(actor)
    candidate = normalize(actor)
    if not candidate:
        return session
    if candidate != session:
        from .errors import Unauthorized

        # The call named someone other than the authenticated sender: the
        # agent must correct its own invocation, so this is not person copy.
        raise Unauthorized(
            "the actor must be the sender of this conversation",
            reader="agent",
            details={
                "reason": "actor_mismatch",
                "actor": candidate,
                "session_actor": session,
            },
        )
    return session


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
