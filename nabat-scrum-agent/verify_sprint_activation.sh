#!/usr/bin/env bash
# Read-only post-recreation verification for the Jira board-name alias activation.
#
# This script never starts, stops, builds, recreates, or restarts services.
# It only inspects the running containers and performs a read-only Jira board GET.
#
# Usage:
#   cd nabat-scrum-agent
#   ./verify_sprint_activation.sh
#
# Optional overrides:
#   AGENT_SERVICE=nabat-scrum-agent JIRA_SERVICE=jira-mcp
#   BOARD_NAME=NAB-Scrum BOARD_ALIAS=nabat-scrum BOARD_ALIASES=nabat-scrum=NAB-Scrum
#   EXPECTED_BOARD_ID=36 PRECEDENCE_BOARD_ID=35 LOG_SINCE=10m

set -uo pipefail
cd "$(dirname "$0")"

AGENT_SERVICE="${AGENT_SERVICE:-nabat-scrum-agent}"
JIRA_SERVICE="${JIRA_SERVICE:-jira-mcp}"
BOARD_NAME="${BOARD_NAME:-NAB-Scrum}"
BOARD_ALIAS="${BOARD_ALIAS:-nabat-scrum}"
BOARD_ALIASES="${BOARD_ALIASES:-${BOARD_ALIAS}=${BOARD_NAME}}"
EXPECTED_BOARD_ID="${EXPECTED_BOARD_ID:-36}"
PRECEDENCE_BOARD_ID="${PRECEDENCE_BOARD_ID:-35}"
LOG_SINCE="${LOG_SINCE:-10m}"

HELPER="/workspace/vault/00_Agent_System/skills/sprint-lifecycle/jira_board.py"
SKILL="/workspace/vault/00_Agent_System/skills/sprint-lifecycle/SKILL.md"
REFERENCE="/workspace/vault/00_Agent_System/skills/sprint-lifecycle/REFERENCE.md"

PASS=0
FAIL=0
pass() { printf 'PASS  %s\n' "$*"; PASS=$((PASS + 1)); }
fail() { printf 'FAIL  %s\n' "$*"; FAIL=$((FAIL + 1)); }
warn() { printf 'WARN  %s\n' "$*"; }

for command in docker python3; do
    if ! command -v "$command" >/dev/null 2>&1; then
        echo "FAIL  required command not found: $command"
        exit 2
    fi
done
if ! docker compose version >/dev/null 2>&1; then
    echo "FAIL  docker compose is not available"
    exit 2
fi

echo "== Service status =="
RUNNING="$(docker compose ps --status running --services 2>/dev/null || true)"
if grep -qx "$JIRA_SERVICE" <<< "$RUNNING"; then
    pass "$JIRA_SERVICE is running"
else
    fail "$JIRA_SERVICE is not running"
fi
if grep -qx "$AGENT_SERVICE" <<< "$RUNNING"; then
    pass "$AGENT_SERVICE is running"
else
    fail "$AGENT_SERVICE is not running"
fi

AGENT_ID="$(docker compose ps -q "$AGENT_SERVICE" 2>/dev/null || true)"
if [[ -n "$AGENT_ID" ]]; then
    HEALTH="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$AGENT_ID" 2>/dev/null || echo unknown)"
    if [[ "$HEALTH" == "healthy" ]]; then
        pass "$AGENT_SERVICE health is healthy"
    else
        fail "$AGENT_SERVICE health is $HEALTH"
    fi
else
    fail "$AGENT_SERVICE container id not found"
fi

echo "== Agent environment =="
AGENT_ENV="$(docker compose exec -T "$AGENT_SERVICE" env 2>/dev/null || true)"
if [[ -z "$AGENT_ENV" ]]; then
    fail "could not read $AGENT_SERVICE environment"
else
    for expected in \
        "SPRINT_TIMEZONE=Asia/Tehran" \
        "JIRA_BOARD_NAME=${BOARD_NAME}" \
        "JIRA_BOARD_ALIASES=${BOARD_ALIASES}"; do
        if grep -qxF "$expected" <<< "$AGENT_ENV"; then
            pass "env $expected"
        else
            fail "env $expected missing"
        fi
    done
    if grep -q '^JIRA_BOARD_ID=' <<< "$AGENT_ENV"; then
        pass "env JIRA_BOARD_ID is present (value may be empty)"
    else
        warn "JIRA_BOARD_ID not exported; treating it as empty"
    fi
fi

echo "== Skill files =="
if docker compose exec -T "$AGENT_SERVICE" test -f "$HELPER" 2>/dev/null; then
    pass "jira_board.py is present in the live vault"
else
    fail "jira_board.py is missing from the live vault"
fi
if docker compose exec -T "$AGENT_SERVICE" grep -qE 'JIRA_BOARD_ALIASES|board_aliases|nabat-scrum=NAB-Scrum' "$REFERENCE" 2>/dev/null; then
    pass "REFERENCE.md documents board aliases"
else
    fail "REFERENCE.md is missing board-alias documentation"
fi
if docker compose exec -T "$AGENT_SERVICE" grep -q 'jira_board.py' "$SKILL" 2>/dev/null; then
    pass "SKILL.md uses jira_board.py"
else
    fail "SKILL.md is missing the jira_board.py reference"
fi

echo "== Live Jira board resolution =="
BOARDS_FILE="$(mktemp)"
ERROR_FILE="$(mktemp)"
trap 'rm -f "$BOARDS_FILE" "$ERROR_FILE"' EXIT

if docker compose exec -T "$JIRA_SERVICE" /app/.venv/bin/python - <<'PY' > "$BOARDS_FILE" 2>"$ERROR_FILE"
import json
import os

import requests

base = os.environ["JIRA_URL"].rstrip("/")
token = os.environ.get("JIRA_PERSONAL_TOKEN") or os.environ.get("JIRA_API_TOKEN")
response = requests.get(
    f"{base}/rest/agile/1.0/board",
    params={"maxResults": 50},
    headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    },
    timeout=15,
    verify="/etc/ssl/certs/ca-certificates.crt",
)
response.raise_for_status()
print(json.dumps(response.json().get("values", [])))
PY
then
    pass "read-only Jira board lookup succeeded"
else
    fail "read-only Jira board lookup failed (details in $ERROR_FILE)"
fi

resolve() {
    local name="$1"
    local aliases="$2"
    local board_id="$3"
    local args=(--boards -)
    [[ -n "$name" ]] && args+=(--board-name "$name")
    [[ -n "$aliases" ]] && args+=(--aliases "$aliases")
    [[ -n "$board_id" ]] && args+=(--board-id "$board_id")
    docker compose exec -T "$AGENT_SERVICE" python3 "$HELPER" "${args[@]}" < "$BOARDS_FILE"
}

board_id_of() {
    python3 -c 'import json,sys; print(json.load(sys.stdin)["board"]["id"])' 2>/dev/null
}

if [[ -s "$BOARDS_FILE" ]]; then
    ALIAS_OUT="$(resolve "$BOARD_ALIAS" "$BOARD_ALIASES" "" 2>>"$ERROR_FILE" || true)"
    ALIAS_ID="$(printf '%s' "$ALIAS_OUT" | board_id_of)"
    if [[ "$ALIAS_ID" == "$EXPECTED_BOARD_ID" ]]; then
        pass "alias $BOARD_ALIAS -> board $EXPECTED_BOARD_ID"
    else
        fail "alias $BOARD_ALIAS -> ${ALIAS_ID:-no board} (expected $EXPECTED_BOARD_ID)"
    fi

    DIRECT_OUT="$(resolve "$BOARD_NAME" "" "" 2>>"$ERROR_FILE" || true)"
    DIRECT_ID="$(printf '%s' "$DIRECT_OUT" | board_id_of)"
    if [[ "$DIRECT_ID" == "$EXPECTED_BOARD_ID" ]]; then
        pass "direct $BOARD_NAME -> board $EXPECTED_BOARD_ID"
    else
        fail "direct $BOARD_NAME -> ${DIRECT_ID:-no board} (expected $EXPECTED_BOARD_ID)"
    fi

    ID_OUT="$(resolve "" "" "$EXPECTED_BOARD_ID" 2>>"$ERROR_FILE" || true)"
    ID_ID="$(printf '%s' "$ID_OUT" | board_id_of)"
    if [[ "$ID_ID" == "$EXPECTED_BOARD_ID" ]]; then
        pass "board ID $EXPECTED_BOARD_ID -> board $EXPECTED_BOARD_ID"
    else
        fail "board ID $EXPECTED_BOARD_ID -> ${ID_ID:-no board}"
    fi

    PRECEDENCE_OUT="$(resolve "$BOARD_ALIAS" "$BOARD_ALIASES" "$PRECEDENCE_BOARD_ID" 2>>"$ERROR_FILE" || true)"
    PRECEDENCE_ID="$(printf '%s' "$PRECEDENCE_OUT" | board_id_of)"
    if [[ "$PRECEDENCE_ID" == "$PRECEDENCE_BOARD_ID" ]]; then
        pass "board ID $PRECEDENCE_BOARD_ID takes precedence over names"
    else
        fail "board ID $PRECEDENCE_BOARD_ID did not take precedence (got ${PRECEDENCE_ID:-no board})"
    fi
else
    fail "board resolution skipped: no board list"
fi

echo "== Jira MCP TLS/tools =="
JIRA_ENV="$(docker compose exec -T "$JIRA_SERVICE" env 2>/dev/null || true)"
for expected in \
    "REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt" \
    "SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt" \
    "JIRA_SSL_VERIFY=true" \
    "TOOLSETS=all"; do
    if grep -qxF "$expected" <<< "$JIRA_ENV"; then
        pass "jira-mcp env $expected"
    else
        fail "jira-mcp env $expected missing"
    fi
done
if docker compose exec -T "$JIRA_SERVICE" test -f /etc/ssl/certs/ca-certificates.crt 2>/dev/null; then
    pass "jira-mcp system CA bundle is present"
else
    fail "jira-mcp system CA bundle is missing"
fi

echo "== Cron =="
if docker compose exec -T "$AGENT_SERVICE" hermes cron list 2>/dev/null | grep -q 'sprint-lifecycle-tick'; then
    pass "sprint-lifecycle-tick cron is registered"
else
    fail "sprint-lifecycle-tick cron is missing"
fi

echo "== Logs =="
JIRA_TLS_HITS="$(docker compose logs --since="$LOG_SINCE" "$JIRA_SERVICE" 2>&1 | grep -ciE 'ssl|certificate|verify' || true)"
JIRA_TLS_HITS="${JIRA_TLS_HITS:-0}"
if [[ "$JIRA_TLS_HITS" -eq 0 ]]; then
    pass "no recent jira-mcp TLS log lines"
else
    fail "found $JIRA_TLS_HITS recent jira-mcp TLS log lines"
fi

AGENT_ERROR_HITS="$(docker compose logs --since="$LOG_SINCE" "$AGENT_SERVICE" 2>&1 | grep -ciE 'Traceback|ModuleNotFoundError|ImportError|SyntaxError' || true)"
AGENT_ERROR_HITS="${AGENT_ERROR_HITS:-0}"
if [[ "$AGENT_ERROR_HITS" -eq 0 ]]; then
    pass "no recent agent traceback/import-error lines"
else
    fail "found $AGENT_ERROR_HITS recent agent traceback/import-error lines"
fi

echo
echo "Summary: ${PASS} passed, ${FAIL} failed"
[[ "$FAIL" -eq 0 ]]
