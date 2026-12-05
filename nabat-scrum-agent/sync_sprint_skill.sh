#!/usr/bin/env bash
# Safe sync of the board-alias skill files from a committed repo ref into the
# running agent's live vault and image scaffold.
#
# It NEVER rebuilds, recreates, restarts, or stops services.
# It backs up every live/scaffold file before changing it and refuses to
# overwrite a live file that differs from both the target and the old scaffold
# (live-only changes are preserved and reported as conflicts).
#
# Usage:
#   cd nabat-scrum-agent
#   ./sync_sprint_skill.sh
#
# Optional:
#   TARGET_REF=HEAD JIRA_BOARD_REF=04f0a67 AGENT_SERVICE=nabat-scrum-agent ./sync_sprint_skill.sh

set -uo pipefail
cd "$(dirname "$0")"

TARGET_REF="${TARGET_REF:-HEAD}"
JIRA_BOARD_REF="${JIRA_BOARD_REF:-04f0a67}"
AGENT_SERVICE="${AGENT_SERVICE:-nabat-scrum-agent}"
SKILL_REL="vault/00_Agent_System/skills/sprint-lifecycle"
LIVE_BASE="/workspace/vault/00_Agent_System/skills/sprint-lifecycle"
SCAFFOLD_BASE="/app/vault-scaffold/00_Agent_System/skills/sprint-lifecycle"
BACKUP_DIR="${BACKUP_DIR:-/tmp/opencode/nabat-sprint-sync-$(date +%Y%m%d-%H%M%S)}"
FILES=(jira_board.py REFERENCE.md SKILL.md)

FAIL=0
pass() { printf 'OK    %s\n' "$*"; }
warn() { printf 'WARN  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; FAIL=1; }

if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
    echo "FAIL  docker compose is not available"
    exit 2
fi
if [[ -z "$(docker compose ps -q "$AGENT_SERVICE" 2>/dev/null || true)" ]]; then
    echo "FAIL  $AGENT_SERVICE is not running; this script will not start it"
    exit 2
fi
mkdir -p "$BACKUP_DIR"
echo "Backups: $BACKUP_DIR"
echo "Docs/helper target ref: $TARGET_REF"
echo "jira_board.py target ref: $JIRA_BOARD_REF"

for file in "${FILES[@]}"; do
    target="$BACKUP_DIR/target-$file"
    live="$BACKUP_DIR/live-$file"
    scaffold="$BACKUP_DIR/scaffold-$file"
    ref="$TARGET_REF"
    [[ "$file" == "jira_board.py" ]] && ref="$JIRA_BOARD_REF"

    if ! git show "$ref:nabat-scrum-agent/$SKILL_REL/$file" > "$target"; then
        fail "$file: cannot read $ref:$SKILL_REL/$file"
        continue
    fi

    LIVE_PATH="$LIVE_BASE/$file"
    SCAFFOLD_PATH="$SCAFFOLD_BASE/$file"
    live_exists=0
    scaffold_exists=0

    if docker compose exec -T "$AGENT_SERVICE" test -f "$LIVE_PATH" 2>/dev/null; then
        live_exists=1
        docker compose exec -T "$AGENT_SERVICE" cat "$LIVE_PATH" > "$live" 2>/dev/null || true
    fi
    if docker compose exec -T "$AGENT_SERVICE" test -f "$SCAFFOLD_PATH" 2>/dev/null; then
        scaffold_exists=1
        docker compose exec -T "$AGENT_SERVICE" cat "$SCAFFOLD_PATH" > "$scaffold" 2>/dev/null || true
    fi

    live_matches_target=0
    live_matches_scaffold=0
    scaffold_matches_target=0
    [[ "$live_exists" -eq 1 ]] && cmp -s "$live" "$target" && live_matches_target=1
    [[ "$live_exists" -eq 1 && "$scaffold_exists" -eq 1 ]] && cmp -s "$live" "$scaffold" && live_matches_scaffold=1
    [[ "$scaffold_exists" -eq 1 ]] && cmp -s "$scaffold" "$target" && scaffold_matches_target=1

    if [[ "$live_matches_target" -eq 1 ]]; then
        pass "$file: live already matches target"
    elif [[ "$live_exists" -eq 0 ]]; then
        if docker compose exec -T "$AGENT_SERVICE" sh -c 'cat > "$1"' sh "$LIVE_PATH" < "$target"; then
            pass "$file: added to live vault"
        else
            fail "$file: could not add to live vault"
        fi
    elif [[ "$live_matches_scaffold" -eq 1 ]]; then
        if docker compose exec -T "$AGENT_SERVICE" sh -c 'cat > "$1"' sh "$LIVE_PATH" < "$target"; then
            pass "$file: overwrote old live vault version (matched old scaffold)"
        else
            fail "$file: could not overwrite live vault"
        fi
    else
        warn "$file: live vault has changes beyond the old scaffold and target; preserved"
        warn "$file: live copy kept at $live; target at $target"
        FAIL=1
    fi

    if [[ "$scaffold_matches_target" -eq 1 ]]; then
        pass "$file: scaffold already matches target"
    else
        if docker compose exec -T "$AGENT_SERVICE" sh -c 'cat > "$1"' sh "$SCAFFOLD_PATH" < "$target"; then
            pass "$file: scaffold updated (current container only)"
        else
            fail "$file: could not update scaffold"
        fi
    fi

    if docker compose exec -T "$AGENT_SERVICE" sha256sum "$LIVE_PATH" 2>/dev/null | grep -Fq "$(sha256sum "$target" | cut -d' ' -f1)"; then
        pass "$file: live hash verified"
    else
        fail "$file: live hash does not match target"
    fi
done

echo "Live vault Git status for the skill folder:"
docker compose exec -T "$AGENT_SERVICE" sh -c \
    'cd /workspace/vault && git status --short -- 00_Agent_System/skills/sprint-lifecycle' \
    2>/dev/null || true

echo "Backups retained at: $BACKUP_DIR"
if [[ "$FAIL" -ne 0 ]]; then
    echo "RESULT: completed with failures/conflicts"
    exit 1
fi
echo "RESULT: target files synced"
