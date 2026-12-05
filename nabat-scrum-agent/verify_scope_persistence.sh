#!/usr/bin/env bash
# =============================================================================
# Nabat-Scrum-Agent — Mattermost scope state durability check
# =============================================================================
# Verifies that a runtime allowlist delta survives a FULL container recreation
# (docker compose up -d --force-recreate), while startup still recomputes the
# base membership from MM_TEAM_NAME's channels.
#
# It injects a harmless fake user id into the persisted "added" list (via the
# same code path the admin command uses), recreates the container, asserts the
# id is present in MATTERMOST_ALLOWED_USERS and that membership was recomputed,
# then removes the id and recreates once more to leave the deployment clean.
#
# Usage:
#   ./verify_scope_persistence.sh
#   SERVICE=nabat-scrum-agent CONTAINER=nabat-scrum-agent ./verify_scope_persistence.sh
#
# Hermes runs as the unprivileged RUN_USER (default: hermes). State reads and
# writes are executed as that user so the script never leaves root-owned files
# on the scope-state or hermes-home volumes.
# =============================================================================
set -euo pipefail

COMPOSE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE="${SERVICE:-nabat-scrum-agent}"
CONTAINER="${CONTAINER:-nabat-scrum-agent}"
RUN_USER="${RUN_USER:-hermes}"
TEST_ID="${TEST_ID:-scopetest-$(date +%s)}"
INJECTED=0

cd "$COMPOSE_DIR"

say() { printf '\n== %s ==\n' "$*"; }
pass() { printf '  PASS  %s\n' "$*"; }
fail() { printf '  FAIL  %s\n' "$*" >&2; exit 1; }

wait_connected() {
    local deadline=$((SECONDS + 120))
    while [ "$SECONDS" -lt "$deadline" ]; do
        state=$(docker exec -u "$RUN_USER" "$CONTAINER" sh -c \
            'cat "${HERMES_HOME:-/home/hermes/.hermes}/gateway_state.json" 2>/dev/null' || true)
        case "$state" in
            *'"mattermost":{"state":"connected"'*)
                # gateway_state.json lives on a persistent volume, so the
                # pre-recreate copy also says "connected". Only accept a state
                # file written after this container started.
                started=$(docker inspect -f '{{.State.StartedAt}}' "$CONTAINER" 2>/dev/null || true)
                updated=$(printf '%s' "$state" | sed -n 's/.*"updated_at":"\([^"]*\)".*/\1/p')
                started_epoch=$(date -d "$started" +%s 2>/dev/null || echo 0)
                updated_epoch=$(date -d "$updated" +%s 2>/dev/null || echo 0)
                if [ "$updated_epoch" -ge "$started_epoch" ] && [ "$started_epoch" -gt 0 ]; then
                    return 0
                fi
                ;;
        esac
        sleep 2
    done
    fail "gateway did not report mattermost connected within 120s"
}

cleanup() {
    if [ "$INJECTED" = "1" ]; then
        say "cleanup: removing $TEST_ID and restoring the container"
        docker exec -i -u "$RUN_USER" "$CONTAINER" python3 - "$TEST_ID" <<'PY' >/dev/null 2>&1 || true
import sys
import plugins.platforms.mattermost.adapter as guard

test_id = sys.argv[1]
state = guard._nabat_load_state()
state["added"] = [u for u in state.get("added", []) if u != test_id]
state["removed"] = [u for u in state.get("removed", []) if u != test_id]
guard._nabat_save_state(state)
PY
        docker compose up -d --force-recreate "$SERVICE" >/dev/null
    fi
}
trap cleanup EXIT

say "state file location"
STATE_PATH=$(docker exec "$CONTAINER" printenv NABAT_SCOPE_STATE_PATH || true)
[ -n "$STATE_PATH" ] || fail "NABAT_SCOPE_STATE_PATH is not set in $CONTAINER"
echo "  state path: $STATE_PATH"

state_dir=$(dirname "$STATE_PATH")
if docker inspect "$CONTAINER" --format '{{range .Mounts}}{{.Destination}}
{{end}}' | grep -qx "$state_dir"; then
    pass "$state_dir is backed by a docker volume"
else
    fail "$state_dir is NOT a mounted volume — deltas would not survive recreation"
fi

read -r MEMBERS_BEFORE UPDATED_BEFORE <<EOF
$(docker exec "$CONTAINER" python3 -c "
import json
s = json.load(open('$STATE_PATH'))
print(len(s.get('members', [])), s.get('updated_at', ''))
")
EOF
echo "  base members: $MEMBERS_BEFORE, updated_at: $UPDATED_BEFORE"
[ "$MEMBERS_BEFORE" -gt 0 ] || fail "state file has no base members (entrypoint did not resolve?)"

say "inject persisted delta via the guard (test id: $TEST_ID)"
INJECTED=1
docker exec -i -u "$RUN_USER" "$CONTAINER" python3 - "$TEST_ID" <<'PY'
import sys
import plugins.platforms.mattermost.adapter as guard

state = guard._nabat_load_state()
state.setdefault("added", [])
if sys.argv[1] not in state["added"]:
    state["added"].append(sys.argv[1])
guard._nabat_save_state(state)
print("  persisted added:", sys.argv[1])
PY

say "recreate container (docker compose up -d --force-recreate $SERVICE)"
docker compose up -d --force-recreate "$SERVICE" >/dev/null
wait_connected
pass "gateway reconnected after recreation"

say "assert persisted delta + recomputed membership"
ENV_USERS=""
for _ in $(seq 1 15); do
    ENV_USERS=$(docker exec -u "$RUN_USER" "$CONTAINER" sh -c \
        'tr "\0" "\n" < /proc/1/environ | sed -n "s/^MATTERMOST_ALLOWED_USERS=//p"' 2>/dev/null || true)
    case ",$ENV_USERS," in
        *",$TEST_ID,"*) break ;;
    esac
    sleep 2
done
grep -q "$TEST_ID" <<<",$ENV_USERS," || fail "persisted delta missing from MATTERMOST_ALLOWED_USERS after recreation"
pass "MATTERMOST_ALLOWED_USERS contains persisted delta"

ENV_CHANNELS=""
for _ in $(seq 1 15); do
    ENV_CHANNELS=$(docker exec -u "$RUN_USER" "$CONTAINER" sh -c \
        'tr "\0" "\n" < /proc/1/environ | sed -n "s/^MATTERMOST_ALLOWED_CHANNELS=//p"' 2>/dev/null || true)
    [ -n "$ENV_CHANNELS" ] && break
    sleep 2
done
[ -n "$ENV_CHANNELS" ] || fail "MATTERMOST_ALLOWED_CHANNELS is empty after recreation"
pass "MATTERMOST_ALLOWED_CHANNELS resolved ($(tr ',' '\n' <<<"$ENV_CHANNELS" | wc -l | tr -d ' ') channels)"

STATE_JSON_FILE=$(mktemp)
docker exec "$CONTAINER" cat "$STATE_PATH" > "$STATE_JSON_FILE"
python3 - "$TEST_ID" "$MEMBERS_BEFORE" "$UPDATED_BEFORE" "$STATE_JSON_FILE" <<'PY'
import json, sys

test_id, members_before, updated_before = sys.argv[1], int(sys.argv[2]), sys.argv[3]
with open(sys.argv[4]) as fh:
    state = json.load(fh)
errors = []
if test_id not in state.get("added", []):
    errors.append("test id missing from persisted 'added' list")
if len(state.get("members", [])) != members_before:
    errors.append(f"membership not recomputed: {len(state.get('members', []))} != {members_before}")
if not state.get("updated_at") or state.get("updated_at") == updated_before:
    errors.append("updated_at did not change on startup")
if not state.get("channels"):
    errors.append("no channels resolved on startup")
if errors:
    print("  FAIL  " + "; ".join(errors))
    sys.exit(1)
print(f"  PASS  state re-applied: members={len(state.get('members', []))}, channels={len(state.get('channels', {}))}, added contains {test_id}")
PY
rm -f "$STATE_JSON_FILE"

say "durability check complete — persisted admin deltas survive recreation"
