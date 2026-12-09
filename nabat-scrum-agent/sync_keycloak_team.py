#!/usr/bin/env python3
"""Sync developer identities from Keycloak into vault/00_Agent_System/team-mapping.yaml.

Opt-in: exits 0 without modifying files when KEYCLOAK_URL or KEYCLOAK_REALM is unset.
Preserves existing per-developer `preferred_dm_hours` and manual `role` overrides.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import requests
import yaml

TEAM_MAPPING_HEADER = """# =============================================================================
# Team Mapping — Identity + Preferences
# =============================================================================
# Maps developer identities across Jira, GitLab, and Mattermost. The team uses
# Keycloak SSO, so `username` is the one handle every service shares; a
# per-service key appears only when that service really differs.
# Auto-synced from Keycloak when KEYCLOAK_URL is configured; manual edits to
# preferred_dm_hours and role are preserved across syncs.
#
# Preferred DM window defaults to 09:00-17:00 for everyone; add the field only
# to override it for one person.
# =============================================================================
"""


def _docker_rewrite(url: str) -> str:
    if Path("/.dockerenv").exists():
        return url.replace("localhost", "host.docker.internal").replace(
            "127.0.0.1", "host.docker.internal"
        )
    return url


def _verify_tls() -> bool | str:
    ca_bundle = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("SSL_CERT_FILE")
    if ca_bundle and Path(ca_bundle).exists():
        return ca_bundle
    return os.environ.get("KEYCLOAK_SSL_VERIFY", "true").lower() != "false"


def get_access_token(session: requests.Session, base_url: str, realm: str) -> str:
    """Authenticate to Keycloak via client_credentials or admin password grant."""
    client_id = os.environ.get("KEYCLOAK_CLIENT_ID", "").strip()
    client_secret = os.environ.get("KEYCLOAK_CLIENT_SECRET", "").strip()
    admin_user = os.environ.get("KEYCLOAK_ADMIN_USERNAME", "").strip()
    admin_pass = os.environ.get("KEYCLOAK_ADMIN_PASSWORD", "").strip()

    if client_id and client_secret:
        token_realm = os.environ.get("KEYCLOAK_TOKEN_REALM", realm).strip() or realm
        payload = {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }
    elif admin_user and admin_pass:
        token_realm = os.environ.get("KEYCLOAK_TOKEN_REALM", "master").strip() or "master"
        payload = {
            "grant_type": "password",
            "client_id": client_id or "admin-cli",
            "username": admin_user,
            "password": admin_pass,
        }
    else:
        raise ValueError(
            "Set KEYCLOAK_CLIENT_ID + KEYCLOAK_CLIENT_SECRET (or "
            "KEYCLOAK_ADMIN_USERNAME + KEYCLOAK_ADMIN_PASSWORD)"
        )

    token_url = f"{base_url}/realms/{token_realm}/protocol/openid-connect/token"
    resp = session.post(token_url, data=payload, timeout=15)
    resp.raise_for_status()
    return resp.json()["access_token"]


def _paginated_get(session: requests.Session, url: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    first = 0
    page_size = 200
    base_params = dict(params or {})
    while True:
        page_params = {**base_params, "first": first, "max": page_size}
        resp = session.get(url, params=page_params, timeout=15)
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        results.extend(batch)
        if len(batch) < page_size:
            break
        first += page_size
    return results


def resolve_group_id(session: requests.Session, base_url: str, realm: str, group_name: str) -> str:
    """Find a Keycloak group ID by exact name or path."""
    url = f"{base_url}/admin/realms/{realm}/groups"
    groups = _paginated_get(session, url, {"search": group_name})

    def _walk(nodes: list[dict[str, Any]]) -> str | None:
        for node in nodes:
            if node.get("name") == group_name or node.get("path") == group_name:
                return node["id"]
            sub = _walk(node.get("subGroups") or [])
            if sub:
                return sub
        return None

    gid = _walk(groups)
    if not gid:
        raise ValueError(f"Keycloak group not found: {group_name}")
    return gid


def fetch_users(
    session: requests.Session,
    base_url: str,
    realm: str,
    group_name: str = "",
) -> list[dict[str, Any]]:
    """Fetch enabled human users from a Keycloak group or the whole realm."""
    if group_name:
        gid = resolve_group_id(session, base_url, realm, group_name)
        url = f"{base_url}/admin/realms/{realm}/groups/{gid}/members"
        users = _paginated_get(session, url)
    else:
        url = f"{base_url}/admin/realms/{realm}/users"
        users = _paginated_get(session, url, {"enabled": "true"})

    filtered = []
    for u in users:
        username = (u.get("username") or "").strip()
        if not username or username.startswith("service-account-"):
            continue
        if u.get("enabled") is False:
            continue
        filtered.append(u)
    return filtered


def _overrides(prev: dict[str, Any], username: str) -> dict[str, str]:
    """Keep only per-service handles that differ from the SSO username."""
    extra: dict[str, str] = {}
    for key in ("jira_username", "gitlab_username", "mattermost_username"):
        value = str(prev.get(key) or "").strip()
        if value and value.lower() != username.lower():
            extra[key] = value
    return extra


def build_team_mapping(
    kc_users: list[dict[str, Any]],
    existing_data: dict[str, Any],
    admin_usernames: set[str],
    default_dm_hours: str = "09:00-17:00",
) -> dict[str, Any]:
    """Merge Keycloak users with existing team-mapping.yaml preferences."""
    existing_by_user: dict[str, dict[str, Any]] = {}
    for entry in existing_data.get("developers") or []:
        for key in ("mattermost_username", "jira_username", "gitlab_username", "username"):
            val = (entry.get(key) or "").strip()
            if val:
                existing_by_user.setdefault(val, entry)

    developers: list[dict[str, Any]] = []
    for u in sorted(kc_users, key=lambda x: (x.get("username") or "").lower()):
        username = u["username"].strip()
        full_name = " ".join(
            part for part in (u.get("firstName", "").strip(), u.get("lastName", "").strip()) if part
        ) or username
        prev = existing_by_user.get(username, {})
        role = "admin" if username in admin_usernames else prev.get("role", "developer")
        developers.append(
            {
                "name": full_name,
                "username": username,
                **_overrides(prev, username),
                "preferred_dm_hours": prev.get("preferred_dm_hours") or default_dm_hours,
                "role": role,
            }
        )

    return {"developers": developers}


def sync(commit: bool = False) -> bool:
    base_url = os.environ.get("KEYCLOAK_URL", "").strip().rstrip("/")
    realm = os.environ.get("KEYCLOAK_REALM", "").strip()
    if not base_url or not realm:
        print("[keycloak-sync] KEYCLOAK_URL or KEYCLOAK_REALM not set; skipping.")
        return False

    base_url = _docker_rewrite(base_url)
    vault_path = Path(os.environ.get("VAULT_PATH", "/workspace/vault"))
    mapping_path = vault_path / "00_Agent_System" / "team-mapping.yaml"
    group_name = os.environ.get("KEYCLOAK_GROUP", "").strip()
    admin_group = os.environ.get("KEYCLOAK_ADMIN_GROUP", "").strip()
    default_dm_hours = os.environ.get("KEYCLOAK_DEFAULT_DM_HOURS", "09:00-17:00").strip()

    session = requests.Session()
    session.verify = _verify_tls()
    token = get_access_token(session, base_url, realm)
    session.headers.update({"Authorization": f"Bearer {token}"})

    kc_users = fetch_users(session, base_url, realm, group_name)
    admin_usernames: set[str] = set()
    if admin_group:
        admin_users = fetch_users(session, base_url, realm, admin_group)
        admin_usernames = {u["username"].strip() for u in admin_users if u.get("username")}

    # Also honor MM_ADMIN_USERS as fallback admin markers
    for admin in os.environ.get("MM_ADMIN_USERS", "").split(","):
        if admin.strip():
            admin_usernames.add(admin.strip())

    existing_data: dict[str, Any] = {}
    if mapping_path.exists():
        existing_data = yaml.safe_load(mapping_path.read_text(encoding="utf-8")) or {}

    new_data = build_team_mapping(
        kc_users=kc_users,
        existing_data=existing_data,
        admin_usernames=admin_usernames,
        default_dm_hours=default_dm_hours,
    )

    rendered = TEAM_MAPPING_HEADER + "\n" + yaml.safe_dump(new_data, sort_keys=False, allow_unicode=True)
    old_text = mapping_path.read_text(encoding="utf-8") if mapping_path.exists() else ""
    if rendered == old_text:
        print(f"[keycloak-sync] No changes ({len(new_data['developers'])} developers).")
        return False

    mapping_path.parent.mkdir(parents=True, exist_ok=True)
    mapping_path.write_text(rendered, encoding="utf-8")
    print(f"[keycloak-sync] Updated {mapping_path} ({len(new_data['developers'])} developers).")

    if commit and (vault_path / ".git").exists():
        subprocess.run(["git", "-C", str(vault_path), "add", "00_Agent_System/team-mapping.yaml"], check=True)
        diff = subprocess.run(["git", "-C", str(vault_path), "diff", "--cached", "--quiet"])
        if diff.returncode != 0:
            subprocess.run(
                ["git", "-C", str(vault_path), "commit", "-m", "chore: sync team-mapping.yaml from Keycloak"],
                check=True,
            )
            subprocess.run(["git", "-C", str(vault_path), "push"], check=False)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync team-mapping.yaml from Keycloak.")
    parser.add_argument("--commit", action="store_true", help="Git commit and push vault changes.")
    args = parser.parse_args()
    commit = args.commit or os.environ.get("KEYCLOAK_SYNC_GIT_COMMIT", "false").lower() == "true"
    sync(commit=commit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
