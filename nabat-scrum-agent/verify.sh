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
#                            #   mattermost, rbac, llm, tasks, config, policy
#   ./verify.sh --section config  # config schema, TZ equality, cron drift
#   ./verify.sh --section policy  # v2 structural tests and generated reference
#   ./verify.sh --self-test  # prove the static single-writer check catches a
#                            #   planted violation and ignores the real transport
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

# ── Static helpers (also exercised by --self-test) ──────────────────────────

# Jira task writes have exactly one runtime caller: tasklib/writer.py through
# the write transport. The test double and the tests may name the tools; no
# other runtime file may. Anything printed here is a violation.
single_writer_scan() {
    local root="$1"
    local violations=""
    violations+=$(grep -RInE --include='*.py' \
        --exclude-dir=__pycache__ --exclude-dir=tests --exclude='fixture.py' \
        '(jira_create_issue|jira_update_issue|jira_add_issues_to_sprint|jira_transition_issue)' \
        "${root}" 2>/dev/null \
        | grep -vE '/(tasklib/)?writer\.py:|/transports/jira_write\.py:' || true)
    # `/api/v4` is the Mattermost REST shape; GitLab's read-only client also
    # uses its own `/api/v4`, so that one file is exempt and nothing else is.
    violations+=$(grep -RIn --include='*.py' \
        --exclude-dir=__pycache__ --exclude-dir=tests \
        --exclude='mattermost.py' --exclude='gitlab.py' \
        '/api/v4' "${root}" 2>/dev/null || true)
    printf '%s' "${violations}"
}

if [[ "${SECTION}" == "--self-test" ]]; then
    section "Verify.sh self-test"
    tmp_root=$(mktemp -d)
    cleanup_self_test() { rm -rf "${tmp_root}"; }
    trap cleanup_self_test EXIT

    mkdir -p "${tmp_root}/clean/tasklib/transports" "${tmp_root}/clean/tasklib/tests"
    printf 'transport = "jira_create_issue"\n' > "${tmp_root}/clean/tasklib/transports/jira_write.py"
    printf 'read_transport = "jira_search"\n' > "${tmp_root}/clean/tasklib/transports/jira.py"
    printf 'writer = "jira_update_issue"\n' > "${tmp_root}/clean/tasklib/writer.py"
    printf 'fake = "jira_add_issues_to_sprint"\n' > "${tmp_root}/clean/tasklib/transports/fixture.py"
    printf 'test = "jira_transition_issue"\n' > "${tmp_root}/clean/tasklib/tests/test_writer.py"
    printf 'post = "/api/v4/posts"\n' > "${tmp_root}/clean/tasklib/transports/mattermost.py"
    printf 'url = f"{base}/api/v4/projects"\n' > "${tmp_root}/clean/tasklib/transports/gitlab.py"
    printf 'none = 1\n' > "${tmp_root}/clean/tasklib/model.py"
    if [[ -z "$(single_writer_scan "${tmp_root}/clean")" ]]; then
        pass "self-test: a clean tree (writer, transports, fixture, tests) has no violation"
    else
        fail "self-test: the check false-positived: $(single_writer_scan "${tmp_root}/clean")"
    fi

    mkdir -p "${tmp_root}/jira/tasklib"
    printf 'call = "jira_create_issue"\n' > "${tmp_root}/jira/tasklib/rogue.py"
    if [[ -n "$(single_writer_scan "${tmp_root}/jira")" ]]; then
        pass "self-test: a planted Jira task-write reference outside the writer fails"
    else
        fail "self-test: a planted Jira task-write reference was not caught"
    fi

    mkdir -p "${tmp_root}/jira_read/tasklib/transports"
    printf 'read = "jira_search"\ncall = "jira_update_issue"\n' \
        > "${tmp_root}/jira_read/tasklib/transports/jira.py"
    if [[ -n "$(single_writer_scan "${tmp_root}/jira_read")" ]]; then
        pass "self-test: a task-write reference inside the read transport fails"
    else
        fail "self-test: the read transport was wrongly exempted from the task-write check"
    fi

    mkdir -p "${tmp_root}/mm/tasklib"
    printf 'url = f"{base}/api/v4/posts"\n' > "${tmp_root}/mm/tasklib/rogue.py"
    if [[ -n "$(single_writer_scan "${tmp_root}/mm")" ]]; then
        pass "self-test: a planted Mattermost REST post outside the transport fails"
    else
        fail "self-test: a planted Mattermost REST post was not caught"
    fi

    mkdir -p "${tmp_root}/mm_read/tasklib/transports"
    printf 'url = f"{base}/api/v4/projects"\n' \
        > "${tmp_root}/mm_read/tasklib/transports/gitlab_write.py"
    if [[ -n "$(single_writer_scan "${tmp_root}/mm_read")" ]]; then
        pass "self-test: the GitLab exemption is exact; a second /api/v4 transport fails"
    else
        fail "self-test: a second /api/v4 transport was wrongly exempted"
    fi

    echo ""
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo "  Self-test: ✅ ${PASS} passed | ❌ ${FAIL} failed"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    [[ "${FAIL}" -eq 0 ]]
    exit $?
fi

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

    for file in "00_Agent_System/SOUL.md" "00_Agent_System/GLOSSARY.md" "00_Agent_System/team-mapping.yaml" "00_Agent_System/backlog.md" "00_Agent_System/capabilities.md"; do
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
    GITLAB_HOST=$(echo "${GITLAB_BASE_URL:-}" | sed -e 's|^https\?://||' -e 's|/.*||')
    if [ -n "${GITLAB_HOST}" ]; then
        if curl -fsSk --max-time 10 "https://${GITLAB_HOST}/api/v4/version" \
            -H "PRIVATE-TOKEN: ${GITLAB_TOKEN:-}" >/dev/null 2>&1; then
            pass "GitLab API is reachable and authenticated"
        else
            fail "GitLab API unreachable or auth failed at ${GITLAB_HOST}"
        fi

        if [ "$(glab config get host 2>/dev/null)" = "${GITLAB_HOST}" ]; then
            pass "glab default host is ${GITLAB_HOST}"
        else
            fail "glab default host is not ${GITLAB_HOST}"
        fi

        if [ "$(glab config get check_update 2>/dev/null)" = "false" ]; then
            pass "glab update check is disabled (no gitlab.com call)"
        else
            fail "glab update check still calls gitlab.com"
        fi

        if glab auth status --hostname "${GITLAB_HOST}" >/dev/null 2>&1; then
            pass "glab is authenticated to ${GITLAB_HOST}"
        else
            fail "glab is not authenticated to ${GITLAB_HOST}"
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

sys.exit(0 if "service_username" in ((config.get("nabat") or {}).get("jira") or {}) else 1)
PY
        then
            pass "Jira reporter fallback exposes nabat.jira.service_username"
        else
            fail "Jira reporter fallback is not configured (missing nabat.jira.service_username)"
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

    # Hermes strips MATTERMOST_* from sandboxed tool processes, so the gateway
    # must export the derived name. PID 1 is that gateway; its environ is 0400
    # owned by hermes and this container has no SYS_PTRACE, hence setpriv.
    if [ -n "${MATTERMOST_URL:-}" ] && [ -f /.dockerenv ]; then
        if [ "$(id -u)" = "0" ]; then
            gateway_env=$(setpriv --reuid=hermes --regid=hermes --init-groups \
                sh -c "tr '\0' '\n' < /proc/1/environ" 2>/dev/null || true)
        else
            gateway_env=$(tr '\0' '\n' < /proc/1/environ 2>/dev/null || true)
        fi
        if printf '%s\n' "${gateway_env}" | grep -q '^NABAT_MATTERMOST_URL=https\?://'; then
            pass "Gateway exports NABAT_MATTERMOST_URL (sandboxed tasklib runs can post)"
        else
            fail "NABAT_MATTERMOST_URL is missing from the gateway environment"
        fi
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

    # The runtime copy must carry the resolved admin list, not the placeholder:
    # Hermes does not expand ${VAR} in config.yaml.
    RENDERED_CONFIG="${HERMES_HOME:-/home/hermes/.hermes}/config.yaml"
    if [ -f "${RENDERED_CONFIG}" ]; then
        if grep -q 'admins: \${MM_ADMIN_USERS}' "${RENDERED_CONFIG}"; then
            fail "runtime config.yaml still has the literal \${MM_ADMIN_USERS} placeholder"
        else
            pass "runtime config.yaml carries the resolved MM_ADMIN_USERS list"
        fi
    else
        warn "runtime config.yaml not found at ${RENDERED_CONFIG}"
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

    if [ -n "${LITELLM_MODEL:-}" ]; then
        pass "LITELLM_MODEL is set: ${LITELLM_MODEL}"
    else
        fail "LITELLM_MODEL is not set"
    fi

    # Hermes does not expand ${VAR} in the model field; the entrypoint renders
    # the runtime config. A leftover placeholder means the gateway would send
    # the literal string as a model name.
    if grep -q '\${LITELLM_MODEL}' /home/hermes/.hermes/config.yaml 2>/dev/null; then
        fail "Runtime config still contains the unresolved \${LITELLM_MODEL} placeholder"
    else
        pass "Runtime config model is rendered from LITELLM_MODEL"
    fi

    if python3 -c "import yaml; d = yaml.safe_load(open('/home/hermes/.hermes/config.yaml')); fb = d.get('fallback_providers') or d.get('fallback_model') or []; fb = [fb] if isinstance(fb, dict) else fb; raise SystemExit(0 if any(isinstance(e, dict) and e.get('model') == 'qwen-chat' for e in fb) else 1)" 2>/dev/null; then
        pass "Fallback chain contains qwen-chat"
    else
        fail "Fallback chain does not contain qwen-chat"
    fi
fi

# ── Task helper runtime ─────────────────────────────────────────────────────
# The hard gate for the per-user task flow (ticket #42): unit suites, strict
# offline artifact validation, the single-writer static check, a fail-closed
# feature switch, and a writer dry run that must write nothing.
if [[ "$SECTION" == "all" || "$SECTION" == "--section" && "${2:-}" == "tasks" ]]; then
    section "Task Helper Runtime"

    TASKS_VAULT="${VAULT_PATH:-/workspace/vault}"
    TASKS_SKILLS="${SKILLS_DIR:-${TASKS_VAULT}/00_Agent_System/skills}"
    TASKS_PYTHON="${PYTHON_BIN:-python3}"
    TASKS_CLI="${TASKS_SKILLS}/tasklib/cli.py"
    CONFIG_FILE="${CONFIG_FILE:-/app/config.yaml}"

    if [ -d "${TASKS_SKILLS}/tasklib" ]; then
        pass "Task helper runtime present: tasklib/"
    else
        fail "Task helper runtime missing at ${TASKS_SKILLS}/tasklib"
    fi

    # ── Offline gate (hard fail) ────────────────────────────────────────────
    # Unit suites (both discover targets) and the strict artifact validation in
    # one call, because the Dockerfile gate stage and CI run the same script:
    # one command list, one meaning of "green". It shards the suite across
    # cores, so this costs ~1.5 minutes instead of ~7.
    GATE_SCRIPT="${GATE_SCRIPT:-$(dirname "$0")/run_offline_gate.sh}"
    GATE_JOBS="${GATE_JOBS:-$(nproc 2>/dev/null || echo 4)}"
    GATE_OUTPUT=""
    if [ -f "${GATE_SCRIPT}" ]; then
        if GATE_OUTPUT=$(PYTHON_BIN="${TASKS_PYTHON}" \
                "${GATE_SCRIPT}" "${TASKS_VAULT}" "${TASKS_SKILLS}" "${GATE_JOBS}" 2>&1); then
            pass "Offline gate green: tasklib + sprint-lifecycle suites, templates verify --all --strict"
        else
            fail "Offline gate failed"
        fi
    else
        fail "Offline gate script missing at ${GATE_SCRIPT}"
    fi
    if [ -n "${GATE_OUTPUT}" ]; then
        printf '%s\n' "${GATE_OUTPUT}" | sed 's/^/      /' | tail -n 20
    fi

    # ── Single-writer static check (hard fail) ──────────────────────────────
    violations=$(single_writer_scan "${TASKS_SKILLS}")
    if [ -z "${violations}" ]; then
        pass "Single-writer: no Jira task-write or Mattermost post outside its owner"
    else
        fail "Single-writer violation: a file outside the writer/transport names a Jira write tool or posts to Mattermost"
        printf '%s\n' "${violations}" | sed 's/^/      /' | head -n 10
    fi

    # ── Feature switch: parse and fail closed (hard fail) ───────────────────
    switch_output=$("${TASKS_PYTHON}" "${TASKS_CLI}" feature show --vault "${TASKS_VAULT}" 2>/dev/null || true)
    switch_mode=$(printf '%s' "${switch_output}" | "${TASKS_PYTHON}" -c \
        'import json,sys; print(json.load(sys.stdin)["data"]["mode"])' 2>/dev/null || true)
    case "${switch_mode}" in
        off|dry_run|live) pass "Feature switch resolves to a known mode: ${switch_mode}" ;;
        *) fail "Feature switch did not resolve to off/dry_run/live (got '${switch_mode:-nothing}')" ;;
    esac

    # The live file cannot prove the fail-closed path, so probe a temp vault
    # with an unknown and an unreadable switch; both must read as off.
    switch_probe=$(mktemp -d)
    mkdir -p "${switch_probe}/01_Sprints"
    printf 'mode: side_effects\n' > "${switch_probe}/01_Sprints/.task-feature.yaml"
    probe_mode=$("${TASKS_PYTHON}" "${TASKS_CLI}" feature show --vault "${switch_probe}" 2>/dev/null \
        | "${TASKS_PYTHON}" -c 'import json,sys; print(json.load(sys.stdin)["data"]["mode"])' 2>/dev/null || true)
    printf '\000\001 not yaml' > "${switch_probe}/01_Sprints/.task-feature.yaml"
    probe_unreadable=$("${TASKS_PYTHON}" "${TASKS_CLI}" feature show --vault "${switch_probe}" 2>/dev/null \
        | "${TASKS_PYTHON}" -c 'import json,sys; print(json.load(sys.stdin)["data"]["mode"])' 2>/dev/null || true)
    rm -rf "${switch_probe}"
    if [ "${probe_mode}" = "off" ] && [ "${probe_unreadable}" = "off" ]; then
        pass "Feature switch fails closed on an unknown and an unreadable mode"
    else
        fail "Feature switch did not fail closed (unknown='${probe_mode}', unreadable='${probe_unreadable}')"
    fi

    # ── Writer dry-run smoke (offline; MCP unreachable is a warning) ────────
    smoke_args=(tasks write --all --dry-run --vault "${TASKS_VAULT}")
    if [ -f "${CONFIG_FILE}" ]; then
        smoke_args+=(--config "${CONFIG_FILE}")
    fi
    if smoke_output=$("${TASKS_PYTHON}" "${TASKS_CLI}" "${smoke_args[@]}" 2>/dev/null); then
        smoke_rc=0
    else
        smoke_rc=$?
    fi
    smoke_code=$(printf '%s' "${smoke_output}" | "${TASKS_PYTHON}" -c \
        'import json,sys; print(json.load(sys.stdin).get("code") or "")' 2>/dev/null || true)
    smoke_verdict=$(printf '%s' "${smoke_output}" | "${TASKS_PYTHON}" -c '
import json, sys
try:
    payload = json.load(sys.stdin)
except Exception:
    print("unparseable")
    raise SystemExit
data = payload.get("data") or {}
counts = data.get("counts") or {}
blocked = sum(int(counts.get(k) or 0) for k in ("blocked", "failed", "partial"))
blocked += len(data.get("errors") or [])
gated = 0
other_gated = 0
for run in data.get("sprints") or []:
    for result in run.get("results") or []:
        if result.get("status") != "gated":
            if result.get("status") not in ("skipped", "dry_run", None):
                other_gated += 1
            continue
        if result.get("gate_reason") == "search_unavailable":
            gated += 1
        else:
            other_gated += 1
print(f"blocked={blocked} unavailable={gated} other={other_gated}")
' 2>/dev/null || echo "unparseable")
    if [ "${smoke_rc}" = "4" ]; then
        fail "Writer dry run is a usage error: ${smoke_output}"
    elif [ "${smoke_code}" = "FEATURE_DISABLED" ]; then
        pass "Writer dry run: feature switch off, so the smoke is a no-op (nothing written)"
    elif [ "${smoke_rc}" != "0" ] || [ "${smoke_code}" != "DRY_RUN" ] || [ "${smoke_verdict}" = "unparseable" ]; then
        fail "Writer dry run did not produce a DRY_RUN envelope (rc=${smoke_rc}, code='${smoke_code}')"
    elif printf '%s' "${smoke_verdict}" | grep -q 'blocked=[1-9]'; then
        fail "Writer dry run found a preflight or marker-search failure (${smoke_verdict})"
        printf '%s\n' "${smoke_output}" | tail -n 3
    elif printf '%s' "${smoke_verdict}" | grep -q 'other=[1-9]'; then
        fail "Writer dry run is gated for a reason other than an unreachable Jira (${smoke_verdict})"
    elif printf '%s' "${smoke_verdict}" | grep -q 'unavailable=[1-9]'; then
        warn "Writer dry run: Jira MCP unreachable; planned calls were not verified (${smoke_verdict})"
    else
        pass "Writer dry run planned the sprint and wrote nothing (${smoke_verdict})"
    fi

    # VERIFICATION.md uses --self-test as proof of the static check. Run it here
    # so the tasks gate proves the checker still catches a planted violation.
    if self_output=$(bash "${BASH_SOURCE[0]}" --self-test 2>&1); then
        pass "verify.sh --self-test passed (clean tree, planted Jira and Mattermost violations)"
    else
        fail "verify.sh --self-test failed"
        printf '%s\n' "${self_output}" | tail -n 8
    fi
fi

# ── Configuration and cron ──────────────────────────────────────────────────
# `config.yaml` owns every knob; `nabat.schedules` is the only cron
# definition. This section proves the deployed file validates, the container
# clock equals the configured sprint timezone, and the live Hermes jobs match
# the config with no drift. It is also `--section config`.
if [[ "$SECTION" == "all" || "$SECTION" == "--section" && "${2:-}" == "config" ]]; then
    section "Configuration and Cron"

    CONFIG_VAULT="${VAULT_PATH:-/workspace/vault}"
    CONFIG_SKILLS="${SKILLS_DIR:-${CONFIG_VAULT}/00_Agent_System/skills}"
    CONFIG_CLI="${CONFIG_SKILLS}/tasklib/cli.py"
    CONFIG_PYTHON="${PYTHON_BIN:-python3}"
    CONFIG_TZ="${TZ:-}"

    if [ ! -f "${CONFIG_CLI}" ]; then
        warn "Task helper CLI missing at ${CONFIG_CLI}; skipping config checks"
    else
        config_output=$("${CONFIG_PYTHON}" "${CONFIG_CLI}" config check \
            --config "${CONFIG_FILE:-/app/config.yaml}" \
            --vault "${CONFIG_VAULT}" 2>/dev/null || true)
        config_code=$(printf '%s' "${config_output}" | "${CONFIG_PYTHON}" -c \
            'import json,sys; print(json.load(sys.stdin).get("code") or "")' 2>/dev/null || true)
        config_tz=$(printf '%s' "${config_output}" | "${CONFIG_PYTHON}" -c \
            'import json,sys; print(json.load(sys.stdin).get("data", {}).get("timezone") or "")' 2>/dev/null || true)
        if [ -z "${config_output}" ] || [ -n "${config_code}" ]; then
            fail "config check failed (code='${config_code:-unparseable}')"
            printf '%s\n' "${config_output}" | tail -n 3
        else
            pass "config.yaml validates against the one schema"
            if [ -n "${CONFIG_TZ}" ] && [ "${CONFIG_TZ}" = "${config_tz}" ]; then
                pass "TZ equals nabat.sprint.timezone (${config_tz})"
            else
                fail "TZ='${CONFIG_TZ:-unset}' does not equal nabat.sprint.timezone='${config_tz:-unset}'"
            fi
        fi

        cron_output=$("${CONFIG_PYTHON}" "${CONFIG_CLI}" cron reconcile --dry-run \
            --model "${LITELLM_MODEL:-}" --vault "${CONFIG_VAULT}" 2>/dev/null || true)
        cron_counts=$(printf '%s' "${cron_output}" | "${CONFIG_PYTHON}" -c \
            'import json,sys; d=json.load(sys.stdin).get("data", {}); print(len(d.get("created",[])), len(d.get("updated",[])), len(d.get("removed",[])))' 2>/dev/null || true)
        if [ -z "${cron_counts}" ]; then
            fail "cron reconcile --dry-run produced no plan"
        elif [ "${cron_counts}" = "0 0 0" ]; then
            pass "live Hermes cron jobs match nabat.schedules (schedule, prompt, skill, model pin)"
        else
            fail "cron drift: created/updated/removed = ${cron_counts}"
        fi
    fi
fi

# ── Collaboration policy v2 ─────────────────────────────────────────────────
# D9's five structural tests and the generated config reference. The offline
# gate runs the same modules; naming them here makes a policy regression visible
# in the verify output. Repo-only files (README.md, docs/runbooks) are absent in
# the image, so those two checks skip there and run in the repo and CI.
if [[ "$SECTION" == "all" || "$SECTION" == "--section" && "${2:-}" == "policy" ]]; then
    section "Collaboration Policy v2"

    POLICY_VAULT="${VAULT_PATH:-/workspace/vault}"
    POLICY_SKILLS="${SKILLS_DIR:-${POLICY_VAULT}/00_Agent_System/skills}"
    POLICY_TASKLIB="${POLICY_SKILLS}/tasklib"
    POLICY_PYTHON="${PYTHON_BIN:-python3}"

    if [ ! -d "${POLICY_TASKLIB}/tests" ]; then
        warn "Tasklib tests missing at ${POLICY_TASKLIB}/tests; skipping policy checks"
    else
        structural_tests=(
            tests.test_readers.ReaderDeclarationTest
            tests.test_readers.ManifestReaderTest
            tests.test_language.TemplateLanguageTest
            tests.test_language.ArtifactTemplateLanguageTest
            tests.test_language.VaultCommitProducerTest
            tests.test_language.ReportEmptyStateTest
            tests.test_language.AgentInstructionFilesTest
            tests.test_language.IntakeFlowLanguageTest
            tests.test_language.ReviewLanguageTest
            tests.test_language.PersonReaderLanguageTest
        )
        if ( cd "${POLICY_TASKLIB}" && "${POLICY_PYTHON}" -m unittest -q \
                "${structural_tests[@]}" >/dev/null 2>&1 ); then
            pass "D9 structural tests: readers and person Persian, artifact templates, vault-commit helper, report empty state, manifest coverage"
        else
            fail "D9 structural tests failed"
            ( cd "${POLICY_TASKLIB}" && "${POLICY_PYTHON}" -m unittest -q \
                "${structural_tests[@]}" 2>&1 | tail -n 12 | sed 's/^/      /' ) || true
        fi

        if ( cd "${POLICY_TASKLIB}" && "${POLICY_PYTHON}" -m unittest -q \
                tests.test_config_schema.GeneratedReferenceTest >/dev/null 2>&1 ); then
            pass "Generated config reference matches the schema (skips in the image without README.md)"
        else
            fail "Generated config reference drifted from tasklib/config_schema.py"
        fi
    fi

    POLICY_RUNBOOK="${POLICY_REPO:-$(dirname "$0")/..}/docs/runbooks/task-management-rollout.md"
    if [ -f "${POLICY_RUNBOOK}" ]; then
        missing_tokens=()
        for token in "config check" "cron reconcile" "request contest" \
                     "request uphold" "request decline" "metrics digest" \
                     "nabat.schedules" "estimate_hours_per_day" "sprint.timezone" \
                     "config_version"; do
            grep -qF "${token}" "${POLICY_RUNBOOK}" || missing_tokens+=("${token}")
        done
        if [ "${#missing_tokens[@]}" -eq 0 ]; then
            pass "Runbook inventory names every v2 command and config key"
        else
            fail "Runbook inventory is missing: ${missing_tokens[*]}"
        fi
    else
        warn "Runbook not present at ${POLICY_RUNBOOK}; skipping the inventory check (normal in the image)"
    fi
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
