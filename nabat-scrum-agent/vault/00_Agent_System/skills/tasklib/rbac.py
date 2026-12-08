"""Actor normalization and the admin authority for the feature switch.

``MM_ADMIN_USERS`` is the sole authority (D17): a descriptive role elsewhere
never grants power. Comparison trims whitespace, strips one leading ``@`` and
ignores case.
"""

from __future__ import annotations

import os
from typing import Iterable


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
