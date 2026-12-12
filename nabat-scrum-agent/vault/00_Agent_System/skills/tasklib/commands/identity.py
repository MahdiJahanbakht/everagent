"""``whoami`` — the gateway-authenticated sender and their mapping entry.

This is the deterministic identity guard the skills call first. It never reads
the previous conversation, ``MM_ADMIN_USERS`` order, ``config.yaml``, or the
team-mapping order to decide who is speaking: the sender is the value Hermes
exported for this turn as ``HERMES_SESSION_USER_NAME``.
"""

from __future__ import annotations

from pathlib import Path

from .. import envelope, identity, rbac
from ..errors import Unauthorized
from . import draft as draft_commands

SKILL = "task-intake"


def whoami(vault: Path) -> envelope.Envelope:
    sender = rbac.session_actor()
    if not sender:
        # No gateway identity in this run: the caller (the agent) must correct
        # how it invokes whoami, so nobody is addressed with this message.
        raise Unauthorized(
            "no authenticated chat sender in this run",
            reader="agent",
            details={
                "reason": "no_session_sender",
                "source": rbac.SESSION_ACTOR_ENV,
                "next": "run this from a live DM or channel turn",
            },
        )

    mapping = draft_commands.load_team_mapping(vault)
    entry = mapping.get(sender)
    admin = rbac.is_admin(sender)

    if entry is None and not admin:
        # Only an admin can add the sender to team-mapping.yaml: operator copy,
        # framed in Persian, never relayed as the person's own mistake.
        raise Unauthorized(
            "the sender is not in the team mapping",
            reader="operator",
            details={
                "reason": "unknown_sender",
                "sender": sender,
                "candidates": draft_commands._candidate_names(mapping, sender),
                "next": "ask an admin to add this Mattermost username to team-mapping.yaml",
            },
        )

    data = {
        "sender": sender,
        "mapped": entry is not None,
        "admin": admin,
        "role": "manager" if admin else "developer",
        "username": sender if entry is not None else None,
        "display_name": (entry or {}).get("display_name") or sender,
        "preferred_dm_hours": (entry or {}).get("preferred_dm_hours")
        or identity.DEFAULT_DM_HOURS,
        "next": "continue" if entry is not None else "admin_not_mapped",
    }
    return envelope.ok(f"the authenticated sender is {sender}", data=data)
