#!/usr/bin/env python3
"""Populate ``team-mapping.yaml`` from the Mattermost team directory.

The team signs in through Keycloak SSO, so Mattermost carries the provisioned
username that Jira, GitLab and Mattermost all share. The script adds team
members that are missing from the mapping, keeps hand-written per-service
overrides and ``role``/``preferred_dm_hours`` values, drops the scaffold's
example people, and defaults every window to ``09:00-17:00``.

Opt-in: exits 0 without touching files when MATTERMOST_URL, MATTERMOST_TOKEN or
MM_TEAM_NAME is unset.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml

TEAM_MAPPING_HEADER = """# =============================================================================
# Team Mapping — Identity + Preferences
# =============================================================================
# Maps developer identities across Jira, GitLab, and Mattermost. The team uses
# Keycloak SSO, so `username` is the one handle every service shares; a
# per-service key appears only when that service really differs.
# Auto-populated from the Mattermost team directory; manual role,
# preferred_dm_hours and per-service handles are preserved.
#
# Preferred DM window defaults to 09:00-17:00 for everyone; add the field only
# to override it for one person.
# =============================================================================
"""

DEFAULT_DM_HOURS = "09:00-17:00"
PLACEHOLDER_NAMES = {"jane doe", "john smith", "alice admin"}
PLACEHOLDER_HANDLES = {"jane.doe", "john.smith", "alice.admin", "jdoe", "jsmith", "aalice"}
SERVICE_KEYS = ("jira_username", "gitlab_username", "mattermost_username")


def api(base: str, token: str, path: str, body: Any | None = None) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{base}/api/v4{path}",
        data=data,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = resp.read().decode()
    return json.loads(payload) if payload else {}


def fetch_team_members(base: str, token: str, team_name: str) -> list[dict[str, Any]]:
    me = api(base, token, "/users/me")
    team = api(base, token, f"/teams/name/{team_name}")
    members = api(base, token, f"/teams/{team['id']}/members?per_page=200")
    ids = [m["user_id"] for m in members if m.get("user_id") and m["user_id"] != me["id"]]
    if not ids:
        return []
    users = api(base, token, "/users/ids", ids)
    return [
        u
        for u in users
        if u.get("username")
        and not u.get("delete_at")
        and not u.get("is_bot")
        and u.get("id") != me["id"]
    ]


def _overrides(entry: dict[str, Any], username: str) -> dict[str, str]:
    extra: dict[str, str] = {}
    for key in SERVICE_KEYS:
        value = str(entry.get(key) or "").strip()
        if value and value.lower() != username.lower():
            extra[key] = value
    return extra


def _is_placeholder(entry: dict[str, Any], username: str) -> bool:
    name = str(entry.get("name") or "").strip().lower()
    return name in PLACEHOLDER_NAMES and username.lower() in PLACEHOLDER_HANDLES


def build_mapping(
    members: list[dict[str, Any]],
    existing_data: dict[str, Any],
    admin_usernames: set[str],
    default_dm_hours: str = DEFAULT_DM_HOURS,
) -> dict[str, Any]:
    existing: dict[str, dict[str, Any]] = {}
    for entry in existing_data.get("developers") or []:
        if not isinstance(entry, dict):
            continue
        handle = str(
            entry.get("mattermost_username") or entry.get("username") or ""
        ).strip().lower()
        if not handle or _is_placeholder(entry, handle):
            continue
        existing.setdefault(handle, entry)

    admins = {name.strip().lstrip("@").lower() for name in admin_usernames if name.strip()}
    seen: set[str] = set()
    developers: list[dict[str, Any]] = []

    def add(username: str, display_name: str, prev: dict[str, Any]) -> None:
        key = username.lower()
        if key in seen:
            return
        seen.add(key)
        role = "admin" if key in admins else str(prev.get("role") or "developer").strip().lower()
        developers.append(
            {
                "name": display_name,
                "username": username,
                **_overrides(prev, username),
                "preferred_dm_hours": str(prev.get("preferred_dm_hours") or "").strip()
                or default_dm_hours,
                "role": role,
            }
        )

    for user in sorted(members, key=lambda u: (u.get("username") or "").lower()):
        username = user["username"].strip()
        name = " ".join(
            part
            for part in (user.get("first_name", "").strip(), user.get("last_name", "").strip())
            if part
        ) or username
        prev = existing.get(username.lower(), {})
        add(username, str(prev.get("name") or name), prev)

    # Keep hand-written people who are not in the directory yet.
    for handle, entry in existing.items():
        if handle not in seen:
            username = str(entry.get("username") or entry.get("mattermost_username") or handle)
            add(username, str(entry.get("name") or handle), entry)

    return {"developers": developers}


def mapping_is_populated(path: Path) -> bool:
    """True when the mapping holds at least one real person, not the scaffold."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return False
    for entry in data.get("developers") or []:
        if not isinstance(entry, dict):
            continue
        handle = str(
            entry.get("mattermost_username") or entry.get("username") or ""
        ).strip()
        if handle and not _is_placeholder(entry, handle):
            return True
    return False


def sync(commit: bool = False) -> bool:
    base = os.environ.get("MATTERMOST_URL", "").strip().rstrip("/")
    token = os.environ.get("MATTERMOST_TOKEN", "").strip() or os.environ.get(
        "MATTERMOST_BOT_TOKEN", ""
    ).strip()
    team_name = os.environ.get("MM_TEAM_NAME", "").strip()
    if not base or not token or not team_name:
        print("[mm-team-sync] Mattermost is not configured; skipping.")
        return False

    vault_path = Path(os.environ.get("VAULT_PATH", "/workspace/vault"))
    mapping_path = vault_path / "00_Agent_System" / "team-mapping.yaml"
    default_dm_hours = os.environ.get("MM_DEFAULT_DM_HOURS", DEFAULT_DM_HOURS).strip() or DEFAULT_DM_HOURS
    admin_usernames = {
        part.strip() for part in os.environ.get("MM_ADMIN_USERS", "").split(",") if part.strip()
    }

    members = fetch_team_members(base, token, team_name)
    if not members:
        print("[mm-team-sync] No team members resolved; leaving the mapping unchanged.")
        return False

    existing_data: dict[str, Any] = {}
    if mapping_path.exists():
        existing_data = yaml.safe_load(mapping_path.read_text(encoding="utf-8")) or {}

    new_data = build_mapping(members, existing_data, admin_usernames, default_dm_hours)
    rendered = TEAM_MAPPING_HEADER + "\n" + yaml.safe_dump(
        new_data, sort_keys=False, allow_unicode=True
    )
    old_text = mapping_path.read_text(encoding="utf-8") if mapping_path.exists() else ""
    if rendered == old_text:
        print(f"[mm-team-sync] No changes ({len(new_data['developers'])} developers).")
        return False

    mapping_path.parent.mkdir(parents=True, exist_ok=True)
    mapping_path.write_text(rendered, encoding="utf-8")
    print(f"[mm-team-sync] Updated {mapping_path} ({len(new_data['developers'])} developers).")

    if commit and (vault_path / ".git").exists():
        subprocess.run(
            ["git", "-C", str(vault_path), "add", "00_Agent_System/team-mapping.yaml"],
            check=True,
        )
        diff = subprocess.run(["git", "-C", str(vault_path), "diff", "--cached", "--quiet"])
        if diff.returncode != 0:
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(vault_path),
                    "commit",
                    "-m",
                    "chore: sync team-mapping.yaml from the Mattermost team directory",
                ],
                check=True,
            )
            subprocess.run(["git", "-C", str(vault_path), "push"], check=False)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync team-mapping.yaml from Mattermost.")
    parser.add_argument("--commit", action="store_true", help="Git commit and push vault changes.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit nonzero when the mapping is missing, empty, or still the scaffold.",
    )
    args = parser.parse_args()

    if args.check:
        vault_path = Path(os.environ.get("VAULT_PATH", "/workspace/vault"))
        mapping_path = vault_path / "00_Agent_System" / "team-mapping.yaml"
        if not mapping_is_populated(mapping_path):
            print(
                f"[mm-team-sync] ERROR: {mapping_path} is missing, empty, or still "
                "the scaffold; the agent has no real identities",
                file=sys.stderr,
            )
            return 1
        print(f"[mm-team-sync] {mapping_path} is populated.")
        return 0

    commit = args.commit or os.environ.get("MATTERMOST_SYNC_GIT_COMMIT", "false").lower() == "true"
    try:
        sync(commit=commit)
    except Exception as exc:  # network/permission failure: let the caller retry
        print(f"[mm-team-sync] ERROR: sync failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
