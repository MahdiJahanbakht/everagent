"""Resolve one person's SSO identity from ``team-mapping.yaml``.

The team signs in through Keycloak SSO, so a person has one username shared by
Jira, GitLab, and Mattermost. A mapping entry stores that as ``username``; a
service key (``jira_username``, ``gitlab_username``, ``mattermost_username``)
overrides it only when that service really differs. Older entries that carry
only per-service keys keep working.
"""

from __future__ import annotations

from typing import Any, Mapping

from . import rbac

DEFAULT_DM_HOURS = "07:00-20:00"


def _text(value: Any) -> str:
    return str(value or "").strip()


def mattermost_username(entry: Mapping[str, Any] | None) -> str:
    """The stable identity and DM recipient (normalized)."""
    if not isinstance(entry, Mapping):
        return ""
    return rbac.normalize(_text(entry.get("mattermost_username")) or _text(entry.get("username")))


def jira_username(entry: Mapping[str, Any] | None) -> str:
    if not isinstance(entry, Mapping):
        return ""
    return _text(entry.get("jira_username")) or _text(entry.get("username"))


def gitlab_username(entry: Mapping[str, Any] | None) -> str:
    if not isinstance(entry, Mapping):
        return ""
    return _text(entry.get("gitlab_username")) or _text(entry.get("username"))


def dm_hours(entry: Mapping[str, Any] | None) -> str:
    """The DM window, defaulting to the team-wide 07:00-20:00."""
    if not isinstance(entry, Mapping):
        return DEFAULT_DM_HOURS
    return _text(entry.get("preferred_dm_hours")) or DEFAULT_DM_HOURS
