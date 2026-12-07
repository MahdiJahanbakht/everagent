#!/usr/bin/env bash
# =============================================================================
# Nabat-Scrum-Agent — End-to-End Verification Script
# =============================================================================
# Automated smoke tests for each integration point.
# Run inside the container or with appropriate env vars set.
#
# Usage:
#   ./verify.sh              # run all checks
#   ./verify.sh --section X  # run one section: ssl, posture, git, glab, jira,
#                            #   mattermost, rbac, llm, tasks
# =============================================================================
set -euo pipefail

PASS=0
FAIL=0
WARN=0

pass() { echo "  ✅ $1"; PASS=$((PASS + 1)); }
fail() { echo "  ❌ $1"; FAIL=$((FAIL + 1)); }
warn() { echo "  ⚠️  $1"; WARN=$((WARN + 1)); }

section() { echo ""; echo "━━━ $1 ━━━"; }

SECTION="${1:-all}"

# ── Corporate CA / SSL ───────────────────────────────────────────────────────
if [[ "$SECTION" == "all" || "$SECTION" == "--section" && "${2:-}" == "ssl" ]]; then
    section "Corporate CA / SSL"

    if [ -f /usr/local/share/ca-certificates/company-ca.crt ]; then
        pass "Corporate CA certificate present"
    else
        fail "Corporate CA certificate missing at /usr/local/share/ca-certificates/company-ca.crt"
    fi

    if openssl x509 -in /usr/local/share/ca-certificates/company-ca.crt -noout 2>/dev/null; then
        pass "Certificate is valid X.509"
    else
        fail "Certificate is not valid X.509"
    fi

    if [ -n "${REQUESTS_CA_BUNDLE:-}" ]; then
        pass "REQUESTS_CA_BUNDLE is set: ${REQUESTS_CA_BUNDLE}"
    else
        warn "REQUESTS_CA_BUNDLE not set"
    fi
fi

# ── Runtime Security Posture ─────────────────────────────────────────────────
if [[ "$SECTION" == "all" || "$SECTION" == "--section" && "${2:-}" == "posture" ]]; then
    section "Runtime Security Posture"

    home="${HERMES_HOME:-/home/hermes/.hermes}"
    pid_uid=$(awk '/^Uid:/{print $2; exit}' /proc/1/status 2>/dev/null || true)
    pid_gid=$(awk '/^Gid:/{print $2; exit}' /proc/1/status 2>/dev/null || true)

    if [ "$pid_uid" = "1000" ] && [ "$pid_gid" = "1000" ]; then
        pass "Hermes runs as UID/GID 1000"
    else
        fail "Hermes process UID/GID is ${pid_uid:-unknown}/${pid_gid:-unknown}, expected 1000/1000"
    fi

    if [ "$HOME" = "/home/hermes" ] && [ "$home" = "/home/hermes/.hermes" ]; then
        pass "HOME and HERMES_HOME use the unprivileged Hermes home"
    else
        fail "HOME/HERMES_HOME is not the expected /home/hermes and /home/hermes/.hermes"
    fi

    mount_line=$(awk -v target="$home" '$2 == target {print; exit}' /proc/mounts 2>/dev/null || true)
    if [ -n "$mount_line" ]; then
        pass "$home is a mount point"
        fstype=$(printf '%s\n' "$mount_line" | awk '{print $3}')
        src=$(printf '%s\n' "$mount_line" | awk '{print $1}')
        case "$fstype" in
            overlay|tmpfs|aufs)
                fail "$home is on ephemeral $fstype storage"
                ;;
            *)
                pass "$home is on persistent $fstype storage"
                ;;
        esac
        case "$src" in
            /dev/*) pass "$home is backed by a host device ($src), not container overlay" ;;
            *) warn "Cannot confirm the hermes-home volume name from inside the container (source: $src)" ;;
        esac
    else
        fail "$home is not a mount point — data would be ephemeral"
    fi

    owner=$(stat -c '%U:%G' "$home" 2>/dev/null || true)
    if [ "$owner" = "hermes:hermes" ]; then
        pass "$home is owned by hermes:hermes"
    else
        fail "$home ownership is ${owner:-unknown}, expected hermes:hermes"
    fi

    if [ -e /root/.hermes ]; then
        warn "/root/.hermes still exists — confirm the legacy path is not in use"
    else
        pass "Legacy /root/.hermes is absent"
    fi
fi

# ── Obsidian Vault Git ───────────────────────────────────────────────────────
if [[ "$SECTION" == "all" || "$SECTION" == "--section" && "${2:-}" == "git" ]]; then
    section "Obsidian Vault Git"

    VAULT_PATH="${VAULT_PATH:-/workspace/vault}"

    # Vault git must run as the runtime user. Running it as root makes Git's
    # credential store rewrite /tmp/.git-credentials root-owned, which locks
    # the agent (hermes) out of the vault.
    if [ "$(id -u)" = "0" ]; then
        VAULT_RUN_AS=(setpriv --reuid=hermes --regid=hermes --init-groups env HOME=/home/hermes)
    else
        VAULT_RUN_AS=()
    fi
    vault_git() { "${VAULT_RUN_AS[@]}" git -C "${VAULT_PATH}" "$@"; }

    if [ -d "${VAULT_PATH}/.git" ]; then
        pass "Vault is a Git repository"
    else
        fail "Vault at ${VAULT_PATH} is not a Git repository"
    fi

    if vault_git remote -v | grep -q origin; then
        pass "Vault has 'origin' remote"
    else
        fail "Vault missing 'origin' remote"
    fi

    creds_file="/tmp/.git-credentials"
    if [ -f "${creds_file}" ]; then
        creds_owner=$(stat -c '%U:%G' "${creds_file}" 2>/dev/null || true)
        if [ "${creds_owner}" = "hermes:hermes" ]; then
            pass "Vault Git credentials are owned by hermes:hermes"
        else
            fail "Vault Git credentials are owned by ${creds_owner:-unknown}, expected hermes:hermes (run: chown hermes:hermes ${creds_file})"
        fi
    else
        warn "Vault Git credentials file ${creds_file} not found"
    fi

    # Test pull (read access)
    if vault_git fetch --dry-run 2>/dev/null; then
        pass "Vault Git fetch (read access) works"
    else
        fail "Vault Git fetch failed — check OBSIDIAN_GIT_TOKEN"
    fi

    # Test push (write access) — dry run only
    if vault_git push --dry-run 2>/dev/null; then
        pass "Vault Git push (write access) works (dry-run)"
    else
        warn "Vault Git push dry-run failed — might be a permissions issue"
    fi

    # Vault must match the GitLab remote and have no uncommitted changes.
    head_local=$(vault_git rev-parse HEAD 2>/dev/null || true)
    head_remote=$(vault_git ls-remote origin refs/heads/main 2>/dev/null | awk '{print $1}')
    if [ -n "${head_local}" ] && [ "${head_local}" = "${head_remote}" ]; then
        pass "Vault is in sync with origin/main (${head_local:0:7})"
    else
        fail "Vault HEAD ${head_local:0:7} does not match origin/main ${head_remote:0:7} — commit and push the vault"
    fi

    if [ -z "$(vault_git status --porcelain 2>/dev/null)" ]; then
        pass "Vault working tree is clean"
    else
        fail "Vault has uncommitted changes — commit and push the vault"
    fi

    # Verify vault structure
    for dir in "00_Agent_System" "01_Sprints" "02_Daily_Reports" "99_Templates"; do
        if [ -d "${VAULT_PATH}/${dir}" ]; then
            pass "Vault directory exists: ${dir}/"
        else
            fail "Vault directory missing: ${dir}/"
        fi
    done

    for file in "00_Agent_System/SOUL.md" "00_Agent_System/team-mapping.yaml" "00_Agent_System/backlog.md" "00_Agent_System/capabilities.md"; do
        if [ -f "${VAULT_PATH}/${file}" ]; then
            pass "Vault file exists: ${file}"
        else
            fail "Vault file missing: ${file}"
        fi
    done
fi

# ── GitLab (glab CLI) ───────────────────────────────────────────────────────
if [[ "$SECTION" == "all" || "$SECTION" == "--section" && "${2:-}" == "glab" ]]; then
    section "GitLab (glab CLI)"

    if command -v glab &>/dev/null; then
        pass "glab CLI is installed ($(glab version 2>/dev/null | head -1))"
    else
        fail "glab CLI not found"
    fi

    if [ -n "${GITLAB_TOKEN:-}" ]; then
        pass "GITLAB_TOKEN is set"
    else
        fail "GITLAB_TOKEN is not set"
    fi

    if [ -n "${GITLAB_BASE_URL:-}" ]; then
        pass "GITLAB_BASE_URL is set: ${GITLAB_BASE_URL}"
    else
        fail "GITLAB_BASE_URL is not set"
    fi

    # Test API connectivity
    GITLAB_HOST=$(echo "${GITLAB_BASE_URL:-}" | sed -n 's|https://\([^/]*\).*|\1|p')
    if [ -n "${GITLAB_HOST}" ]; then
        if curl -fsSk --max-time 10 "https://${GITLAB_HOST}/api/v4/version" \
            -H "PRIVATE-TOKEN: ${GITLAB_TOKEN:-}" >/dev/null 2>&1; then
            pass "GitLab API is reachable and authenticated"
        else
            fail "GitLab API unreachable or auth failed at ${GITLAB_HOST}"
        fi
    fi
fi

# ── Jira MCP ────────────────────────────────────────────────────────────────
if [[ "$SECTION" == "all" || "$SECTION" == "--section" && "${2:-}" == "jira" ]]; then
    section "Jira MCP Server"

    if [ -n "${JIRA_MCP_URL:-}" ]; then
        pass "JIRA_MCP_URL is set: ${JIRA_MCP_URL}"
    else
        fail "JIRA_MCP_URL is not set"
    fi

    if [ -n "${JIRA_TOKEN:-}" ]; then
        pass "JIRA_TOKEN is set"
    else
        fail "JIRA_TOKEN is not set"
    fi

    # Static shape checks: Hermes reads auth from a top-level `headers` mapping
    # and `tools` as an include/exclude mapping. The old `auth` object and the
    # invented camelCase tool declarations were silently ignored (or raised).
    CONFIG_FILE="${CONFIG_FILE:-/app/config.yaml}"
    JIRA_PYTHON="${PYTHON_BIN:-python3}"

    if [ -f "${CONFIG_FILE}" ]; then
        if "${JIRA_PYTHON}" - "${CONFIG_FILE}" <<'PY' 2>/dev/null
import sys

import yaml

with open(sys.argv[1], encoding="utf-8") as handle:
    config = yaml.safe_load(handle) or {}

server = ((config.get("mcp_servers") or {}).get("jira")) or {}
headers = server.get("headers")

ok = (
    isinstance(headers, dict)
    and str(headers.get("Authorization", "")).strip() == "Bearer ${JIRA_TOKEN}"
    and "auth" not in server
    and "token" not in server
)
sys.exit(0 if ok else 1)
PY
        then
            pass 'Jira MCP auth uses top-level headers (Authorization: Bearer ${JIRA_TOKEN})'
        else
            fail "Jira MCP auth is not the Hermes shape (needs headers.Authorization, no auth/token block)"
        fi

        if "${JIRA_PYTHON}" - "${CONFIG_FILE}" <<'PY' 2>/dev/null
import sys

import yaml

with open(sys.argv[1], encoding="utf-8") as handle:
    config = yaml.safe_load(handle) or {}

server = ((config.get("mcp_servers") or {}).get("jira")) or {}
tools = server.get("tools")
include = tools.get("include") if isinstance(tools, dict) else None

ok = (
    isinstance(include, list)
    and {"jira_search", "jira_get_issue"}.issubset(include)
    and all(str(name).startswith("jira_") for name in include)
)
sys.exit(0 if ok else 1)
PY
        then
            pass "Jira MCP tools filter is an include list of real jira_* names"
        else
            fail "Jira MCP tools filter is not an include list of real jira_* tool names"
        fi

        if "${JIRA_PYTHON}" - "${CONFIG_FILE}" <<'PY' 2>/dev/null
import sys

import yaml

with open(sys.argv[1], encoding="utf-8") as handle:
    config = yaml.safe_load(handle) or {}

sys.exit(0 if "service_username" in (config.get("jira") or {}) else 1)
PY
        then
            pass "Jira reporter fallback exposes jira.service_username"
        else
            fail "Jira reporter fallback is not configured (missing jira.service_username)"
        fi
    else
        fail "config.yaml not found at ${CONFIG_FILE}"
    fi

    # Hermes 0.19 gates HTTP transport on ``streamablehttp_client`` and then
    # prefers ``streamable_http_client`` (mcp >= 1.24). mcp 2.x dropped the
    # gated name, so the whole 2.x line is unusable here.
    if "${JIRA_PYTHON}" - <<'PY' 2>/dev/null
from mcp.client.streamable_http import streamable_http_client  # noqa: F401
from mcp.client.streamable_http import streamablehttp_client  # noqa: F401
PY
    then
        pass "mcp SDK streamable-HTTP client is importable"
    else
        fail "mcp SDK missing the streamable-HTTP client Hermes needs — install requirements.txt (mcp>=1.24,<2)"
    fi

    # Test MCP server connectivity
    if [ -n "${JIRA_MCP_URL:-}" ]; then
        MCP_BASE="${JIRA_MCP_URL%/mcp}"
        if curl -fsSk --max-time 10 "${MCP_BASE}/healthz" >/dev/null 2>&1 || \
           curl -fsSk --max-time 10 "${JIRA_MCP_URL}" >/dev/null 2>&1; then
            pass "Jira MCP server is reachable"
        else
            warn "Jira MCP server health check failed at ${JIRA_MCP_URL}"
        fi
    fi
fi

# ── Mattermost ──────────────────────────────────────────────────────────────
if [[ "$SECTION" == "all" || "$SECTION" == "--section" && "${2:-}" == "mattermost" ]]; then
    section "Mattermost"

    if [ -n "${MATTERMOST_URL:-}" ]; then
        pass "MATTERMOST_URL is set: ${MATTERMOST_URL}"
    else
        fail "MATTERMOST_URL is not set"
    fi

    if [ -n "${MATTERMOST_BOT_TOKEN:-}" ]; then
        pass "MATTERMOST_BOT_TOKEN is set"
    else
        fail "MATTERMOST_BOT_TOKEN is not set"
    fi

    # Test Mattermost API connectivity (used by built-in Hermes Mattermost connection)
    if [ -n "${MATTERMOST_URL:-}" ] && [ -n "${MATTERMOST_BOT_TOKEN:-}" ]; then
        MM_CHECK_URL="${MATTERMOST_URL}"
        if [ -f /.dockerenv ]; then
            MM_CHECK_URL="${MM_CHECK_URL//localhost/host.docker.internal}"
            MM_CHECK_URL="${MM_CHECK_URL//127.0.0.1/host.docker.internal}"
        fi
        if curl -fsSk --max-time 10 "${MM_CHECK_URL}/api/v4/users/me" \
            -H "Authorization: Bearer ${MATTERMOST_BOT_TOKEN}" >/dev/null 2>&1; then
            pass "Mattermost API is reachable and bot is authenticated"
        else
            fail "Mattermost API unreachable or bot auth failed"
        fi
    fi
fi

# ── RBAC / Permissions ──────────────────────────────────────────────────────
if [[ "$SECTION" == "all" || "$SECTION" == "--section" && "${2:-}" == "rbac" ]]; then
    section "RBAC & Permissions"

    if [ -n "${MM_ADMIN_USERS:-}" ]; then
        pass "MM_ADMIN_USERS is set: ${MM_ADMIN_USERS}"
    else
        fail "MM_ADMIN_USERS is not set — RBAC will not work"
    fi

    # Verify config.yaml has write_approval enabled
    CONFIG_FILE="${CONFIG_FILE:-/app/config.yaml}"
    if [ -f "${CONFIG_FILE}" ]; then
        if grep -q "write_approval: true" "${CONFIG_FILE}"; then
            pass "Write approval gates are enabled in config.yaml"
        else
            warn "Write approval may not be enabled in config.yaml"
        fi
    else
        fail "config.yaml not found at ${CONFIG_FILE}"
    fi
fi

# ── LiteLLM ─────────────────────────────────────────────────────────────────
if [[ "$SECTION" == "all" || "$SECTION" == "--section" && "${2:-}" == "llm" ]]; then
    section "LiteLLM Backend"

    if [ -n "${LITELLM_API_BASE:-}" ]; then
        pass "LITELLM_API_BASE is set: ${LITELLM_API_BASE}"
    else
        fail "LITELLM_API_BASE is not set"
    fi

    # Test LiteLLM connectivity
    if [ -n "${LITELLM_API_BASE:-}" ]; then
        if curl -fsSk --max-time 10 "${LITELLM_API_BASE}/models" \
            -H "Authorization: Bearer ${LITELLM_API_KEY:-}" >/dev/null 2>&1; then
            pass "LiteLLM API is reachable"
        else
            warn "LiteLLM API unreachable — check network/auth"
        fi
    fi
fi

# ── Task helper runtime ─────────────────────────────────────────────────────
# Stub gate: the unit suite plus the fail-closed feature switch. Ticket #42
# hardens this section (manifest meta-test, strict templates, single-writer
# grep, dry-run smoke); keep the checks here honest until then.
if [[ "$SECTION" == "all" || "$SECTION" == "--section" && "${2:-}" == "tasks" ]]; then
    section "Task Helper Runtime"

    TASKS_VAULT="${VAULT_PATH:-/workspace/vault}"
    TASKS_SKILLS="${SKILLS_DIR:-${TASKS_VAULT}/00_Agent_System/skills}"
    TASKS_PYTHON="${PYTHON_BIN:-python3}"

    if [ -d "${TASKS_SKILLS}/tasklib" ]; then
        pass "Task helper runtime present: tasklib/"
    else
        fail "Task helper runtime missing at ${TASKS_SKILLS}/tasklib"
    fi

    for suite in tasklib sprint-lifecycle; do
        if suite_output=$("${TASKS_PYTHON}" -m unittest discover -s "${TASKS_SKILLS}/${suite}" -p 'test_*.py' 2>&1); then
            pass "Unit suite green: ${suite}"
        else
            fail "Unit suite failed: ${suite}"
            printf '%s\n' "${suite_output}" | tail -n 20
        fi
    done

    # Missing, unreadable, or unknown must resolve to off — never to an
    # enabled mode. A broken switch may not leave an unknown mode reported.
    switch_mode=$(
        "${TASKS_PYTHON}" "${TASKS_SKILLS}/tasklib/cli.py" feature show --vault "${TASKS_VAULT}" 2>/dev/null \
            | "${TASKS_PYTHON}" -c 'import json, sys; print(json.load(sys.stdin)["data"]["mode"])' 2>/dev/null || true
    )
    case "${switch_mode}" in
        off|dry_run|live) pass "Feature switch resolves to a known mode: ${switch_mode}" ;;
        *) fail "Feature switch did not resolve to off/dry_run/live (got '${switch_mode:-nothing}')" ;;
    esac
fi

# ── Summary ─────────────────────────────────────────────────────────────────
echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Results: ✅ ${PASS} passed | ❌ ${FAIL} failed | ⚠️  ${WARN} warnings"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

if [ "${FAIL}" -gt 0 ]; then
    echo "  Some checks FAILED. Fix the issues above before proceeding."
    exit 1
else
    echo "  All critical checks passed."
    exit 0
fi
