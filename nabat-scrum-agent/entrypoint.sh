#!/usr/bin/env bash
# =============================================================================
# Nabat-Scrum-Agent — Container entrypoint
# =============================================================================
# 1. Trusts corporate CA (runtime override if mounted)
# 2. Configures Git + glab for non-interactive HTTPS auth
# 3. Clones / pulls the Obsidian vault
# 4. Starts the Hermes agent
# =============================================================================
set -euo pipefail

log() { echo "[entrypoint] $(date '+%Y-%m-%d %H:%M:%S') $*"; }

# ── 1. Corporate CA (runtime override) ───────────────────────────────────────
if [ -f "/run/secrets/company-ca.crt" ]; then
    log "Installing runtime CA certificate from /run/secrets/company-ca.crt"
    cp /run/secrets/company-ca.crt /usr/local/share/ca-certificates/company-ca.crt
    update-ca-certificates --fresh >/dev/null 2>&1
fi

# ── 2. Git configuration ────────────────────────────────────────────────────
log "Configuring Git credentials..."
git config --global http.sslCAInfo /etc/ssl/certs/ca-certificates.crt
git config --global user.name "Nabat-Scrum-Agent"
git config --global user.email "nabat-agent@noreply.local"
git config --global credential.helper 'store --file=/tmp/.git-credentials'

# Vault Git credentials (HTTPS token)
if [ -n "${OBSIDIAN_GIT_TOKEN:-}" ] && [ -n "${OBSIDIAN_GIT_REPO_URL:-}" ]; then
    REPO_HOST=$(echo "${OBSIDIAN_GIT_REPO_URL}" | sed -n 's|https\?://\([^/]*\)/.*|\1|p')
    echo "https://oauth2:${OBSIDIAN_GIT_TOKEN}@${REPO_HOST}" > /tmp/.git-credentials
    log "Vault Git credentials configured for ${REPO_HOST}"
fi

# GitLab (glab) non-interactive auth
if [ -n "${GITLAB_TOKEN:-}" ] && [ -n "${GITLAB_BASE_URL:-}" ]; then
    GITLAB_HOST=$(echo "${GITLAB_BASE_URL}" | sed -e 's|^https\?://||' -e 's|/.*||')
    GITLAB_PROTO=$(echo "${GITLAB_BASE_URL}" | sed -n 's|^\(https\?\)://.*|\1|p')
    echo "${GITLAB_PROTO:-https}://oauth2:${GITLAB_TOKEN}@${GITLAB_HOST}" >> /tmp/.git-credentials
    export GITLAB_TOKEN
    export GITLAB_HOST
    # Configure glab
    glab config set -g host "${GITLAB_HOST}" 2>/dev/null || true
    glab config set -g api_protocol "${GITLAB_PROTO:-https}" 2>/dev/null || true
    log "glab configured for ${GITLAB_HOST} (${GITLAB_PROTO:-https})"
fi

# ── 3. Obsidian vault clone / pull ───────────────────────────────────────────
VAULT_PATH="${VAULT_PATH:-/workspace/vault}"
if [ -n "${OBSIDIAN_GIT_REPO_URL:-}" ]; then
    if [ -d "${VAULT_PATH}/.git" ]; then
        log "Pulling latest vault from ${OBSIDIAN_GIT_REPO_URL}..."
        cd "${VAULT_PATH}" && git pull --rebase --quiet && cd /workspace
    else
        log "Cloning vault from ${OBSIDIAN_GIT_REPO_URL}..."
        mkdir -p "${VAULT_PATH}"
        find "${VAULT_PATH}" -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true
        git clone --quiet "${OBSIDIAN_GIT_REPO_URL}" "${VAULT_PATH}"
    fi
    log "Vault ready at ${VAULT_PATH}"
else
    log "OBSIDIAN_GIT_REPO_URL not set — using baked-in vault scaffold"
fi

# Auto-scaffold missing starter structure for new/empty vault repos (never overwrites existing files)
if [ -d "/app/vault-scaffold" ]; then
    cp -rn /app/vault-scaffold/. "${VAULT_PATH}/" 2>/dev/null || true
    if [ -d "${VAULT_PATH}/.git" ] && [ -n "$(git -C "${VAULT_PATH}" status --porcelain)" ]; then
        log "Auto-scaffolding missing vault files and pushing to origin..."
        git -C "${VAULT_PATH}" add -A
        git -C "${VAULT_PATH}" commit -m "chore: auto-scaffold Nabat-Scrum-Agent vault structure" --quiet || true
        git -C "${VAULT_PATH}" push --quiet || log "Warning: could not push scaffolded vault files to origin"
    fi
fi

# ── 4. Wire Hermes home (/root/.hermes) & environment mappings ───────────────
HERMES_HOME="${HERMES_HOME:-/root/.hermes}"
mkdir -p "${HERMES_HOME}"
ln -sf /app/config.yaml "${HERMES_HOME}/config.yaml"
if [ -f "${VAULT_PATH}/00_Agent_System/SOUL.md" ]; then
    ln -sf "${VAULT_PATH}/00_Agent_System/SOUL.md" "${HERMES_HOME}/SOUL.md"
fi

# Sync team-mapping.yaml from Keycloak if configured (opt-in, non-fatal)
if [ -n "${KEYCLOAK_URL:-}" ] && [ -n "${KEYCLOAK_REALM:-}" ]; then
    python3 /app/sync_keycloak_team.py --commit || log "WARNING: Keycloak team sync failed; using existing team-mapping.yaml"
fi

# Map custom .env names to Hermes built-in env vars
export OPENAI_API_KEY="${OPENAI_API_KEY:-${LITELLM_API_KEY:-}}"
export OPENAI_BASE_URL="${OPENAI_BASE_URL:-${LITELLM_API_BASE:-}}"
if [ -n "${MATTERMOST_URL:-}" ]; then
    export MATTERMOST_URL="${MATTERMOST_URL//localhost/host.docker.internal}"
    export MATTERMOST_URL="${MATTERMOST_URL//127.0.0.1/host.docker.internal}"
fi
export MATTERMOST_TOKEN="${MATTERMOST_TOKEN:-${MATTERMOST_BOT_TOKEN:-}}"
export MATTERMOST_ALLOW_ALL_USERS="${MATTERMOST_ALLOW_ALL_USERS:-true}"

# Ensure bot is a member of the configured Mattermost team & channels, and resolve
# human-readable channel names (MM_TEAM_CHANNEL, MM_MANAGEMENT_CHANNEL) to IDs for Hermes.
if [ -n "${MATTERMOST_URL:-}" ] && [ -n "${MATTERMOST_TOKEN:-}" ] && [ -n "${MM_TEAM_NAME:-}" ]; then
    eval "$(python3 - <<'PYEOF' || true
import os, json, shlex, urllib.request, urllib.error

base = os.environ["MATTERMOST_URL"].rstrip("/")
token = os.environ["MATTERMOST_TOKEN"]
team_name = os.environ["MM_TEAM_NAME"]
team_ch_name = os.environ.get("MM_TEAM_CHANNEL", "").strip()
mgmt_ch_name = os.environ.get("MM_MANAGEMENT_CHANNEL", "").strip()

def api(method, path, body=None):
    req = urllib.request.Request(
        f"{base}/api/v4{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode())

try:
    uid = api("GET", "/users/me")["id"]
    tid = api("GET", f"/teams/name/{team_name}")["id"]
    try:
        api("POST", f"/teams/{tid}/members", {"team_id": tid, "user_id": uid})
    except urllib.error.HTTPError:
        pass
    resolved = {}
    for key, ch_name in [("team", team_ch_name), ("mgmt", mgmt_ch_name)]:
        if not ch_name:
            continue
        try:
            ch = api("GET", f"/teams/{tid}/channels/name/{ch_name}")
            resolved[key] = ch["id"]
            try:
                api("POST", f"/channels/{ch['id']}/members", {"user_id": uid})
            except urllib.error.HTTPError:
                pass
        except urllib.error.HTTPError:
            pass
    if "team" in resolved:
        print(f"export MATTERMOST_HOME_CHANNEL={shlex.quote(resolved['team'])}")
    allowed = [resolved[k] for k in ("team", "mgmt") if k in resolved]
    if allowed:
        print(f"export MATTERMOST_ALLOWED_CHANNELS={shlex.quote(','.join(allowed))}")
    if "mgmt" in resolved:
        print(f"export MATTERMOST_FREE_RESPONSE_CHANNELS={shlex.quote(resolved['mgmt'])}")
except Exception as e:
    import sys
    print(f"[entrypoint] Note: Mattermost auto-join/resolve skipped ({e})", file=sys.stderr)
PYEOF
)"
fi

# Register default cron schedules if not already present
if ! hermes cron list 2>/dev/null | grep -q "nightly-audit-and-ping"; then
    hermes cron create --name "nightly-audit-and-ping" --schedule "0 20 * * *" \
        --prompt "Run the nightly-audit-and-ping skill: cross-check active Jira tasks against GitLab activity, send at most one polite Mattermost DM per developer with anomalies, and log results in 01_Daily_Clarifications.md." \
        2>/dev/null || true
fi
if ! hermes cron list 2>/dev/null | grep -q "daily-management-report"; then
    hermes cron create --name "daily-management-report" --schedule "0 12 * * *" \
        --prompt "Run the daily-management-report skill: generate the 48-hour management report with Mermaid diagrams, archive in 02_Daily_Reports/, commit/push, and post to Mattermost." \
        2>/dev/null || true
fi

# ── 5. Start Hermes gateway ──────────────────────────────────────────────────
log "Starting Hermes gateway..."
exec hermes gateway run --accept-hooks "$@"
