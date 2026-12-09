#!/bin/sh
# Offline gate for the task helper runtime.
#
# Usage: run_offline_gate.sh <vault_dir> <skills_dir> [jobs]
#
# Runs the suites that gate the image, fully offline (no network, tokens, Jira):
#   1. the tasklib unit suite, sharded one process per test module
#   2. the sprint-lifecycle unit suite
#   3. cli.py templates verify --all --strict against the vault
#
# The Dockerfile's gate stage, verify.sh and CI all call this script, so a green
# gate means the same thing in all three places and there is only one copy of
# the commands to keep in step.
#
# Sharding matters: the suite drives cli.py as a subprocess for every
# assertion, so a serial run costs ~7 minutes almost entirely in interpreter
# startup. Splitting by test module (each owns a temp vault) cuts that to ~1.5
# minutes on eight cores without changing a single test.
set -eu

VAULT="${1:?usage: run_offline_gate.sh <vault_dir> <skills_dir> [jobs]}"
SKILLS="${2:?usage: run_offline_gate.sh <vault_dir> <skills_dir> [jobs]}"
JOBS="${3:-$(nproc 2>/dev/null || echo 4)}"
# Beyond eight the suite is process-spawn bound and the extra workers only add
# context switching.
JOBS=$(( JOBS > 8 ? 8 : JOBS ))
PYTHON="${PYTHON_BIN:-python3}"
TASKLIB="${SKILLS}/tasklib"

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT INT TERM
mkdir -p "${WORK}/logs"

if [ ! -d "${TASKLIB}/tests" ]; then
    echo "offline gate: FAIL — no test suite at ${TASKLIB}/tests"
    exit 1
fi

modules=$(cd "${TASKLIB}" && ls tests/test_*.py | sed -e 's|/|.|g' -e 's|\.py$||')
total=$(printf '%s\n' "${modules}" | wc -l | tr -d ' ')

echo "offline gate: tasklib suite, ${total} modules across ${JOBS} shards"
export WORK PYTHON
( cd "${TASKLIB}" && printf '%s\n' "${modules}" \
    | xargs -P "${JOBS}" -I{} sh -c '
        if "${PYTHON}" -m unittest -q "{}" >"${WORK}/logs/{}" 2>&1; then
            exit 0
        fi
        printf "%s\n" "{}" >>"${WORK}/failed"
      ' ) || true

if [ -s "${WORK}/failed" ]; then
    echo "offline gate: FAIL — tasklib suite"
    while IFS= read -r mod; do
        echo "--- ${mod}"
        tail -n 25 "${WORK}/logs/${mod}" || true
    done < "${WORK}/failed"
    exit 1
fi

# A shard that died before writing its log (OOM, missing import) would otherwise
# look like a pass, because only modules that ran can report a failure.
for mod in ${modules}; do
    if [ ! -s "${WORK}/logs/${mod}" ]; then
        echo "offline gate: FAIL — ${mod} produced no output (shard did not run)"
        exit 1
    fi
done

ran=$(cat "${WORK}"/logs/* 2>/dev/null \
    | sed -n 's/^Ran \([0-9][0-9]*\) tests\{0,1\}.*/\1/p' \
    | awk '{ total += $1 } END { print total + 0 }')
echo "offline gate: OK — tasklib ${total}/${total} modules, ${ran} tests"

# ── sprint-lifecycle ────────────────────────────────────────────────────────
if ! ( cd "${SKILLS}/sprint-lifecycle" \
        && "${PYTHON}" -m unittest discover -s . -p 'test_*.py' >"${WORK}/logs/sprint-lifecycle" 2>&1 ); then
    echo "offline gate: FAIL — sprint-lifecycle suite"
    tail -n 25 "${WORK}/logs/sprint-lifecycle"
    exit 1
fi
echo "offline gate: OK — sprint-lifecycle $(grep -E '^Ran [0-9]+ tests' "${WORK}/logs/sprint-lifecycle" | tail -n 1)"

# ── Strict artifact validation (offline) ────────────────────────────────────
if ! templates_output=$("${PYTHON}" "${TASKLIB}/cli.py" templates verify --all --strict \
        --vault "${VAULT}" 2>&1); then
    echo "offline gate: FAIL — templates verify --all --strict"
    printf '%s\n' "${templates_output}" | tail -n 5
    exit 1
fi
echo "offline gate: OK — templates verify --all --strict"
