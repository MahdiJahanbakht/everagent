#!/usr/bin/env bash
# =============================================================================
# Nabat-Scrum-Agent — Container entrypoint
# =============================================================================
# 1. Reconciles runtime CA and volume ownership as root
# 2. Drops to the unprivileged hermes user
# 3. Configures Git + glab for non-interactive HTTPS auth
# 4. Clones / pulls the Obsidian vault
# 5. Starts the Hermes agent
# =============================================================================
set -euo pipefail

log() { echo "[entrypoint] $(date '+%Y-%m-%d %H:%M:%S') $*"; }

# ── 0. Root bootstrap, then drop privileges ─────────────────────────────────
if [ "$(id -u)" = "0" ]; then
    VAULT_PATH="${VAULT_PATH:-/workspace/vault}"
    HERMES_HOME="${HERMES_HOME:-/home/hermes/.hermes}"

    # Runtime CA override requires root. The baked CA is already trusted.
    if [ -f "/run/secrets/company-ca.crt" ]; then
        log "Installing runtime CA certificate from /run/secrets/company-ca.crt"
        cp /run/secrets/company-ca.crt /usr/local/share/ca-certificates/company-ca.crt
        update-ca-certificates --fresh >/dev/null 2>&1
    fi

    # Named volumes are created root-owned; hand them to the runtime user.
    mkdir -p "${VAULT_PATH}" "${HERMES_HOME}" /var/lib/nabat-scope
    log "Reconciling volume ownership for hermes..."
    chown -R hermes:hermes "${VAULT_PATH}" "${HERMES_HOME}" /var/lib/nabat-scope

    # Maintenance/verification commands run as root need to read the
    # hermes-owned vault without Git's dubious-ownership guard tripping.
    git config --global --add safe.directory "${VAULT_PATH}" 2>/dev/null || true

    exec setpriv --reuid=hermes --regid=hermes --init-groups \
        env HOME=/home/hermes HERMES_HOME="${HERMES_HOME}" VAULT_PATH="${VAULT_PATH}" "$0" "$@"
fi

# ── 1. Git configuration (runs as hermes) ───────────────────────────────────
log "Configuring Git credentials..."
git config --global http.sslCAInfo /etc/ssl/certs/ca-certificates.crt
git config --global user.name "Nabat-Scrum-Agent"
git config --global user.email "nabat-agent@noreply.local"
git config --global credential.helper 'store --file=/tmp/.git-credentials'
git config --global --add safe.directory "${VAULT_PATH}" 2>/dev/null || true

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
    # Configure glab. The update check and a stale gitlab.com login both make
    # glab call gitlab.com, which is blocked from this network; pin the
    # internal host, disable the check, and drop the stale entry.
    glab config set -g host "${GITLAB_HOST}" 2>/dev/null || true
    glab config set -g api_protocol "${GITLAB_PROTO:-https}" 2>/dev/null || true
    glab config set -g git_protocol https 2>/dev/null || true
    glab config set -g check_update false 2>/dev/null || true
    python3 - <<'PY'
import os
import pathlib

import yaml

host = os.environ["GITLAB_HOST"]
proto = os.environ.get("GITLAB_PROTO") or "https"
token = os.environ["GITLAB_TOKEN"]
path = pathlib.Path(os.environ["HOME"], ".config", "glab-cli", "config.yml")
data = {}
if path.is_file():
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
hosts = data.get("hosts")
if not isinstance(hosts, dict):
    hosts = {}
hosts.pop("gitlab.com", None)
entry = hosts.get(host) if isinstance(hosts.get(host), dict) else {}
entry.update({"api_protocol": proto, "api_host": host, "token": token})
hosts[host] = entry
data["hosts"] = hosts
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
os.chmod(path, 0o600)
PY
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

# Auto-scaffold missing starter structure for new/empty vault repos (never
# overwrites existing files). Stage only paths the scaffold provides: the live
# vault also holds runtime state (Drafts, reports, locks) that must never be
# swept into a scaffold commit by `git add -A`.
if [ -d "/app/vault-scaffold" ]; then
    cp -rn /app/vault-scaffold/. "${VAULT_PATH}/" 2>/dev/null || true
    if [ -d "${VAULT_PATH}/.git" ]; then
        while IFS= read -r rel; do
            [ -e "${VAULT_PATH}/${rel}" ] || continue
            # Only untracked scaffold files need staging; tracked files are
            # left alone (cp never overwrites). Ignored runtime paths are
            # skipped rather than force-added.
            if git -C "${VAULT_PATH}" ls-files --error-unmatch -- "${rel}" >/dev/null 2>&1; then
                continue
            fi
            if git -C "${VAULT_PATH}" check-ignore -q -- "${rel}"; then
                continue
            fi
            git -C "${VAULT_PATH}" add -- "${rel}" || true
        done < <(cd /app/vault-scaffold && find . -type f | sed 's|^\./||')
        if ! git -C "${VAULT_PATH}" diff --cached --quiet; then
            log "Auto-scaffolding missing vault files and pushing to origin..."
            git -C "${VAULT_PATH}" commit -m "chore: auto-scaffold Nabat-Scrum-Agent vault structure" --quiet || true
            git -C "${VAULT_PATH}" push --quiet || log "Warning: could not push scaffolded vault files to origin"
        fi
    fi
fi

# ── 4. Wire Hermes home (/home/hermes/.hermes) & environment mappings ───────
HERMES_HOME="${HERMES_HOME:-/home/hermes/.hermes}"
mkdir -p "${HERMES_HOME}"

# Validate the one config schema before anything is rendered or started. A
# malformed, mistyped, out-of-range or unknown key inside `nabat:` aborts here
# and names the key; it never silently changes policy, and the runtime copy is
# not written. An absent block still means the documented default.
TASKLIB_CLI="${VAULT_PATH}/00_Agent_System/skills/tasklib/cli.py"
if [ -f "${TASKLIB_CLI}" ]; then
    if ! python3 "${TASKLIB_CLI}" config check --config /app/config.yaml --vault "${VAULT_PATH}" >/dev/null; then
        log "ERROR: config.yaml failed validation; refusing to start"
        exit 1
    fi
fi
# Hermes reads the model name only from config.yaml and does not expand
# ${VAR} there. Render the runtime copy from the pristine /app template so
# .env stays the single source for the model, and fail fast rather than start
# the gateway with the literal placeholder.
rm -f "${HERMES_HOME}/config.yaml"
if [ -z "${LITELLM_MODEL:-}" ]; then
    log "ERROR: LITELLM_MODEL is empty; refusing to start with an unresolved model"
    exit 1
fi
if [ -z "${LITELLM_API_BASE:-}" ]; then
    log "ERROR: LITELLM_API_BASE is empty; refusing to start without a provider endpoint"
    exit 1
fi
python3 - "${LITELLM_MODEL}" "${LITELLM_API_BASE}" "${HERMES_HOME}/config.yaml" <<'PY'
import os
import pathlib
import sys

model, base, target = sys.argv[1], sys.argv[2], pathlib.Path(sys.argv[3])
template = pathlib.Path("/app/config.yaml").read_text(encoding="utf-8")
# Hermes does not expand ${VAR} inside config.yaml. Render the model and the
# admin usernames so the agent reads the real authority instead of a literal
# placeholder. Secrets stay in the environment.
rendered = (
    template.replace("${LITELLM_MODEL}", model)
    .replace("${LITELLM_API_BASE}", base)
    .replace("${MM_ADMIN_USERS}", os.environ.get("MM_ADMIN_USERS", ""))
)
target.write_text(rendered, encoding="utf-8")
PY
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
    # Hermes' REST/WebSocket client needs an explicit scheme.
    case "${MATTERMOST_URL}" in
        http://*|https://*) ;;
        *) export MATTERMOST_URL="https://${MATTERMOST_URL}" ;;
    esac
    export MATTERMOST_URL="${MATTERMOST_URL//localhost/host.docker.internal}"
    export MATTERMOST_URL="${MATTERMOST_URL//127.0.0.1/host.docker.internal}"
    # Hermes strips MATTERMOST_* from sandboxed tool processes (it treats the
    # category as messaging config) and refuses to re-allow it through
    # env_passthrough. Skills run tasklib inside that sandbox, so publish the
    # same, non-secret URL under a non-Hermes name that survives the scrub. It
    # is always derived here, never set in .env, so the two cannot drift.
    export NABAT_MATTERMOST_URL="${MATTERMOST_URL}"
fi
export MATTERMOST_TOKEN="${MATTERMOST_TOKEN:-${MATTERMOST_BOT_TOKEN:-}}"
# Default-deny: DMs are limited to members of the bot's team channels, which
# are resolved into MATTERMOST_ALLOWED_USERS below.
export MATTERMOST_ALLOW_ALL_USERS="${MATTERMOST_ALLOW_ALL_USERS:-false}"

# Scope the bot to the MM_TEAM_NAME team only:
#   - join the configured channels (MM_TEAM_CHANNEL, MM_MANAGEMENT_CHANNEL)
#   - whitelist every channel of that team the bot is a member of
#   - allow DMs only from members of those channels
# Hermes reads MATTERMOST_ALLOWED_CHANNELS / _FREE_RESPONSE_CHANNELS /
# _ALLOWED_USERS, so a failed resolution must fail closed (sentinel values)
# rather than leave the agent talking anywhere it happens to be a member.
if [ -n "${MATTERMOST_URL:-}" ] && [ -n "${MATTERMOST_TOKEN:-}" ] && [ -n "${MM_TEAM_NAME:-}" ]; then
    eval "$(python3 - <<'PYEOF' || true
import os, json, shlex, sys, urllib.request, urllib.error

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
    with urllib.request.urlopen(req, timeout=10) as resp:
        payload = resp.read().decode()
        return json.loads(payload) if payload else {}

def log(msg):
    print(f"[entrypoint] Mattermost: {msg}", file=sys.stderr)

try:
    uid = api("GET", "/users/me")["id"]
    tid = api("GET", f"/teams/name/{team_name}")["id"]
    try:
        api("POST", f"/teams/{tid}/members", {"team_id": tid, "user_id": uid})
    except urllib.error.HTTPError:
        pass

    joined = {c["id"] for c in api("GET", "/users/me/channels")}
    join_failures = []

    # Ensure the bot is a member of the two configured channels.
    for name in (team_ch_name, mgmt_ch_name):
        if not name:
            continue
        try:
            ch = api("GET", f"/teams/{tid}/channels/name/{name}")
        except urllib.error.HTTPError:
            log(f"configured channel not found in team {team_name}: {name}")
            if name == team_ch_name:
                join_failures.append(
                    {"channel": name, "error": "configured channel not found"}
                )
            continue
        if ch["id"] not in joined:
            try:
                api("POST", f"/channels/{ch['id']}/members", {"user_id": uid})
                joined.add(ch["id"])
            except urllib.error.HTTPError:
                log(f"could not join channel {name}")
                if name == team_ch_name:
                    join_failures.append(
                        {"channel": name, "error": "could not join channel"}
                    )

    # Scope: only this team's public/private channels the bot is in.
    team_channels = api("GET", f"/users/me/teams/{tid}/channels")
    allowed = [
        c for c in team_channels
        if c["id"] in joined
        and not c.get("delete_at")
        and c.get("type") in ("O", "P")
    ]
    allowed.sort(key=lambda c: c["name"])

    if not allowed:
        raise RuntimeError(f"bot is not a member of any channel in team {team_name}")

    ids = [c["id"] for c in allowed]

    def find_id(name):
        return next((c["id"] for c in allowed if c["name"] == name), None)

    home = find_id(team_ch_name) or ids[0]
    mgmt = find_id(mgmt_ch_name)

    # DM scope: only members of the channels above.
    member_ids = set()
    for cid in ids:
        for m in api("GET", f"/channels/{cid}/members"):
            if m.get("user_id"):
                member_ids.add(m["user_id"])
    member_ids.discard(uid)

    # Persist scope state. Startup membership is authoritative; admin
    # add/remove deltas are layered on top and survive restarts AND container
    # recreation (the path is on a docker volume, see docker-compose.yml).
    legacy_state_path = os.path.join(
        os.environ.get("HERMES_HOME") or "/home/hermes/.hermes", "mattermost_scope.json"
    )
    state_path = (
        os.environ.get("NABAT_SCOPE_STATE_PATH") or legacy_state_path
    )
    previous = {}
    for candidate in (state_path, legacy_state_path):
        try:
            with open(candidate) as fh:
                previous = json.load(fh)
            break
        except Exception:
            continue
    added = {u for u in previous.get("added") or [] if u}
    removed = {u for u in previous.get("removed") or [] if u}
    effective = sorted((member_ids | added) - removed)

    import datetime
    state = {
        "team": team_name,
        "channels": {c["id"]: c["name"] for c in allowed},
        "members": sorted(member_ids),
        "join_failures": join_failures,
        "admins": [
            a.strip().lstrip("@")
            for a in os.environ.get("MM_ADMIN_USERS", "").split(",")
            if a.strip()
        ],
        "added": sorted(added),
        "removed": sorted(removed),
        "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    try:
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        with open(state_path + ".tmp", "w") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
        os.replace(state_path + ".tmp", state_path)
    except Exception as e:
        log(f"could not persist scope state: {e}")

    print(f"export MATTERMOST_HOME_CHANNEL={shlex.quote(home)}")
    print(f"export MATTERMOST_ALLOWED_CHANNELS={shlex.quote(','.join(ids))}")
    if mgmt:
        print(f"export MATTERMOST_FREE_RESPONSE_CHANNELS={shlex.quote(mgmt)}")
    if effective:
        print(f"export MATTERMOST_ALLOWED_USERS={shlex.quote(','.join(effective))}")
    log(
        f"team={team_name} channels={[c['name'] for c in allowed]} "
        f"dm_users={len(effective)} (+{len(added)} added, -{len(removed)} removed)"
    )
except Exception as e:
    log(f"auto-join/resolve failed ({e}); running fail-closed")
    print(f"export MATTERMOST_ALLOWED_CHANNELS={shlex.quote('__scope_unresolved__')}")
    print(f"export MATTERMOST_ALLOWED_USERS={shlex.quote('__scope_unresolved__')}")
PYEOF
)"
fi

# Populate team-mapping.yaml from the Mattermost team directory. Mattermost
# carries the Keycloak-provisioned username, so one handle covers Jira, GitLab
# and Mattermost. The script preserves manual roles/hours and drops the
# scaffold's example people.
#
# Identity is mandatory: the agent must never start on the scaffold. Retry a few
# times so a Mattermost that is still starting does not leave the vault on
# defaults; if the sync cannot run but the on-disk mapping is already real,
# startup may continue. A missing/empty/scaffold mapping is fatal.
if [ -n "${MATTERMOST_URL:-}" ] && [ -n "${MATTERMOST_TOKEN:-}" ] && [ -n "${MM_TEAM_NAME:-}" ]; then
    synced=false
    for attempt in 1 2 3; do
        if python3 /app/sync_mattermost_team.py --commit; then
            synced=true
            break
        fi
        log "WARNING: Mattermost team sync failed (attempt ${attempt}/3)"
        sleep 2
    done
    if [ "$synced" != "true" ]; then
        log "WARNING: Mattermost team sync did not complete; validating the on-disk mapping"
    fi
else
    log "WARNING: Mattermost identity sync is not configured; validating the on-disk mapping"
fi
if ! python3 /app/sync_mattermost_team.py --check; then
    log "ERROR: team-mapping.yaml is still empty or the scaffold; refusing to start the agent with default identities"
    exit 1
fi

# Reconcile the managed Hermes cron jobs from `nabat.schedules`, the only cron
# definition. The command is idempotent: it creates a missing job, edits an
# existing one in place on schedule/prompt/skill drift, and removes only the
# jobs a previous run recorded as managed. Unmanaged jobs are never touched.
# The four shipped jobs keep their names and expressions, so the first run on an
# existing container writes nothing.
#
# Every managed job is pinned to LITELLM_MODEL. A Hermes cron job left unpinned
# fails closed on the next fire when the global model changes ("global inference
# config drifted ... and this job is unpinned"), so the pin is how a model change
# in .env reaches the scheduler: change the model, recreate the container, and
# this reconcile repins all four and reads the store back. A pin that does not
# stick, or any CLI failure, is fatal: never start drifted.
if [ -f "${TASKLIB_CLI}" ]; then
    if ! reconcile_output="$(python3 "${TASKLIB_CLI}" cron reconcile \
            --vault "${VAULT_PATH}" --model "${LITELLM_MODEL}" 2>&1)"; then
        log "ERROR: cron reconcile failed; refusing to start with drifted schedules"
        log "${reconcile_output}"
        exit 1
    fi
    log "Cron reconcile: ${reconcile_output}"
fi

# ── 5. Startup catch-up, then Hermes gateway ─────────────────────────────────
# One deterministic lifecycle tick when the last tick is missing or older than
# 25 hours. A feature switch that is off, a held scheduler lock, or a handled
# error exits without writing and must never block the gateway; the next cron
# run retries.
TASKLIB_CLI="${VAULT_PATH}/00_Agent_System/skills/tasklib/cli.py"
if [ -f "${TASKLIB_CLI}" ]; then
    log "Running startup lifecycle catch-up..."
    python3 "${TASKLIB_CLI}" scheduler catch-up \
        --vault "${VAULT_PATH}" --reason startup >/dev/null 2>&1 \
        || log "Startup catch-up skipped (feature off, lock held, or handled error)"
fi

log "Starting Hermes gateway..."
exec hermes gateway run --accept-hooks "$@"
