# Approval Checklist — Cron Fix and Scaffold Activation

**Status: DRAFT — NOT EXECUTED.**

This checklist requires explicit human approval before any commit, rebuild,
recreate, restart, or cron creation.

> Command working directory: run Git/repo commands from
> `/home/mahdi/workspace/everagent`; run Docker Compose commands from
> `/home/mahdi/workspace/everagent/nabat-scrum-agent` (or use `-f`).

## Scope

- Activate the `entrypoint.sh` cron-registration fix (Hermes v0.19.0 positional
  `schedule [prompt]` arguments; visible failures).
- Make the skill scaffold update permanent by rebuilding the agent image from the
  repository.
- Preserve the live vault. The live-only `REFERENCE.md`/`SKILL.md` enhancements
  have been incorporated into the repository docs; `jira_board.py` remains at
  `04f0a67`. Live files must not be overwritten by this activation.

## Known dependency / conflict

The enhanced docs and helper behavior are committed in `a800272`
(`REFERENCE.md`, `SKILL.md`, `sprint_state.py`, `test_sprint_state.py`).
The activation candidate is `94908a9` (entrypoint cron fix, sync/verifier, and
this checklist), based on `a800272`. The previous target/image commit
`04f0a67` does **not** contain the helper enhancements, so do not build from
`04f0a67` alone.

`jira_board.py` remains unchanged at `04f0a67` (hash
`26d978aa7a9f…`). The sync helper now defaults to `TARGET_REF=HEAD` for docs and
`JIRA_BOARD_REF=04f0a67` for `jira_board.py`.

## Pre-checks

- [ ] Review and approve commits `a800272` and `94908a9`:
  - `a800272`: docs, `sprint_state.py`, and tests.
  - `94908a9`: positional cron registration, visible failures, sync/verifier,
    and this checklist.
  - `jira_board.py` is unchanged from `04f0a67`.
- [ ] Confirm the approved commits are pushed and the live vault matches them:
  ```bash
  git log -1 --oneline
  git show --stat 94908a9
  git diff --check
  git diff --stat a800272^..a800272
  sha256sum nabat-scrum-agent/vault/00_Agent_System/skills/sprint-lifecycle/{REFERENCE.md,SKILL.md}
  docker compose exec -T nabat-scrum-agent sha256sum \
    /workspace/vault/00_Agent_System/skills/sprint-lifecycle/{REFERENCE.md,SKILL.md}
  docker compose exec -T nabat-scrum-agent sh -c \
    'cd /workspace/vault && git status --short -- 00_Agent_System/skills/sprint-lifecycle'
  ```
  The committed and live doc hashes must match; the live vault status should
  show no unexpected modifications.
- [ ] Confirm the live vault has a recoverable backup of the current docs before
  activation (the previous sync backup is under
  `/tmp/opencode/nabat-sprint-sync-20261205-142911/`; create a fresh copy if the
  live docs have changed since).
- [ ] Confirm the helper supports the enhanced docs:
  ```bash
  grep -nE 'pending_jira_migration|"activate"|"status"' \
    nabat-scrum-agent/vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py
  ```
- [ ] Validate shell syntax and cron syntax:
  ```bash
  bash -n nabat-scrum-agent/entrypoint.sh
  bash -n nabat-scrum-agent/sync_sprint_skill.sh
  bash -n nabat-scrum-agent/verify_sprint_activation.sh
  grep -nE 'hermes cron create.*--(schedule|prompt)' nabat-scrum-agent/entrypoint.sh || true
  ```
  Expect no unsupported flags.
- [ ] Confirm the installed Hermes contract:
  ```bash
  docker compose exec -T nabat-scrum-agent hermes cron create --help
  ```
  Expect positional `schedule [prompt]` and `--name`.
- [ ] Run the existing helper tests:
  ```bash
  cd nabat-scrum-agent/vault/00_Agent_System/skills/sprint-lifecycle
  python3 -m unittest -q test_sprint_state.py test_jira_board.py
  ```
  Expect 46 passing tests.
- [ ] Validate Compose, board, and Jira MCP TLS/tools configuration:
  ```bash
  cd nabat-scrum-agent
  docker compose config --quiet
  docker compose exec -T nabat-scrum-agent env | \
    grep -E 'SPRINT_TIMEZONE|JIRA_BOARD_NAME|JIRA_BOARD_ALIASES|JIRA_BOARD_ID'
  docker compose exec -T jira-mcp env | \
    grep -E 'REQUESTS_CA_BUNDLE|SSL_CERT_FILE|JIRA_SSL_VERIFY|TOOLSETS'
  ```
  Expect `Asia/Tehran`, `NAB-Scrum`, the alias, the system CA paths,
  `JIRA_SSL_VERIFY=true`, and `TOOLSETS=all`.
- [ ] Confirm the live vault docs match the repository docs and the live
  `jira_board.py` matches `04f0a67`:
  ```bash
  sha256sum nabat-scrum-agent/vault/00_Agent_System/skills/sprint-lifecycle/jira_board.py
  git show 04f0a67:nabat-scrum-agent/vault/00_Agent_System/skills/sprint-lifecycle/jira_board.py | sha256sum
  ```
- [ ] Record the current running image and cron baseline:
  ```bash
  docker inspect nabat-scrum-agent --format '{{.Image}}'
  docker compose exec -T nabat-scrum-agent hermes cron list
  docker compose exec -T nabat-scrum-agent \
    sh -c 'test -f "${HERMES_HOME:-/home/hermes/.hermes}/cron/jobs.json" && echo jobs-present || echo jobs-absent'
  ```
- [ ] Confirm the activation candidate `94908a9` is based on `a800272` and
  contains the entrypoint fix plus approved sync/verifier/checklist changes.
  Do not rebuild from uncommitted files (or from `04f0a67` alone).
- [ ] Back up safely (do not commit `.env`):
  ```bash
  cp .env .env.bak-$(date +%F)
  docker tag nabat-scrum-agent-nabat-scrum-agent:latest \
    nabat-scrum-agent-nabat-scrum-agent:pre-cron-scaffold
  ```
- [ ] Record the baseline:
  ```bash
  docker compose ps
  docker compose exec -T nabat-scrum-agent hermes cron list
  ```
- [ ] Record explicit approval: approver, date, commits (`a800272` and
  `94908a9`), and the exact build/recreate commands approved.

## Rebuild / recreate steps (only after approval)

- [ ] Use commit `94908a9`; it is already committed and pushed. If any approved
  file changed during review, commit a new activation candidate and update this
  checklist. Do not build from `04f0a67` alone; that commit lacks the helper
  enhancements.
- [ ] Build the agent image:
  ```bash
  cd nabat-scrum-agent
  docker compose build nabat-scrum-agent
  ```
- [ ] Recreate the agent only:
  ```bash
  docker compose up -d nabat-scrum-agent
  ```
  - Do not use `down -v`.
  - The running `/app/vault-scaffold` update was ephemeral; this build is what
    makes the scaffold permanent.
- [ ] Watch startup logs:
  ```bash
  docker compose logs -f --tail=100 nabat-scrum-agent
  ```

## Post-checks (read-only)

- [ ] Services are healthy:
  ```bash
  docker compose ps
  docker inspect nabat-scrum-agent --format '{{.State.Health.Status}}'
  ```
- [ ] Confirm the rebuilt image and entrypoint/config hashes:
  ```bash
  docker inspect nabat-scrum-agent --format '{{.Image}}'
  docker compose exec -T nabat-scrum-agent sha256sum /app/entrypoint.sh /app/config.yaml
  sha256sum entrypoint.sh config.yaml
  ```
  The running entrypoint/config must match the approved repository files.
- [ ] Run the helper and board tests inside the rebuilt container:
  ```bash
  docker compose exec -T nabat-scrum-agent sh -c \
    'cd /workspace/vault/00_Agent_System/skills/sprint-lifecycle && \
     python3 -m unittest -q test_sprint_state.py test_jira_board.py'
  ```
  Expect 46 passing tests.
- [ ] Cron jobs were created:
  ```bash
  docker compose exec -T nabat-scrum-agent hermes cron list
  ```
  Expect exactly:
  - `nightly-audit-and-ping` — `0 20 * * *`
  - `daily-management-report` — `0 12 * * *`
  - `sprint-lifecycle-tick` — `5 0 * * *`
  No duplicate names; confirm the container timezone is `Asia/Tehran`:
  ```bash
  docker compose exec -T nabat-scrum-agent printenv TZ SPRINT_TIMEZONE
  ```
- [ ] Cron registry exists:
  ```bash
  docker compose exec -T nabat-scrum-agent \
    sh -c 'test -f "${HERMES_HOME:-/home/hermes/.hermes}/cron/jobs.json" && echo present'
  ```
- [ ] No registration failures or startup errors:
  ```bash
  docker compose logs --since=10m nabat-scrum-agent | \
    grep -iE 'failed to register|Traceback|ModuleNotFoundError|ImportError|SyntaxError' || true
  ```
  Expect no output.
- [ ] Confirm the running entrypoint uses positional schedule/prompt:
  ```bash
  docker compose exec -T nabat-scrum-agent grep -n 'sprint-lifecycle-tick' /app/entrypoint.sh
  docker compose exec -T nabat-scrum-agent grep -nE 'hermes cron create.*--(schedule|prompt)' /app/entrypoint.sh || true
  ```
- [ ] Confirm the permanent scaffold contains the approved docs and helper:
  ```bash
  docker compose exec -T nabat-scrum-agent sha256sum \
    /app/vault-scaffold/00_Agent_System/skills/sprint-lifecycle/{jira_board.py,REFERENCE.md,SKILL.md}
  ```
  Compare with the repository hashes.
- [ ] Confirm the live vault was preserved and still has the approved docs:
  ```bash
  docker compose exec -T nabat-scrum-agent sha256sum \
    /workspace/vault/00_Agent_System/skills/sprint-lifecycle/{jira_board.py,REFERENCE.md,SKILL.md}
  ```
- [ ] Run the read-only activation verifier:
  ```bash
  ./verify_sprint_activation.sh
  ```
  Expect all checks passing (board alias/direct/ID precedence, TLS/tools, cron,
  logs, skill files).
- [ ] Confirm Jira MCP TLS/tools are still correct:
  ```bash
  docker compose exec -T jira-mcp printenv REQUESTS_CA_BUNDLE SSL_CERT_FILE JIRA_SSL_VERIFY TOOLSETS
  ```
- [ ] Confirm no unintended Jira writes occurred during activation. The
  activation itself only creates local cron jobs; Jira writes remain for the
  scheduled tick. If a tick has already run, inspect Jira for a newly
  created/moved sprint before rollback.

## Rollback

- [ ] Keep commit `a800272` (docs/helper/tests) unless the docs/helper are also
  implicated. If the activation candidate itself must be undone, revert only
  `94908a9`; keep `a800272` and the live vault docs.
- [ ] Restore `.env` from the pre-activation backup.
- [ ] Restore the previous image:
  ```bash
  docker tag nabat-scrum-agent-nabat-scrum-agent:pre-cron-scaffold \
    nabat-scrum-agent-nabat-scrum-agent:latest
  docker compose up -d --force-recreate nabat-scrum-agent
  ```
- [ ] If the new run created cron jobs, remove them after approval:
  ```bash
  docker compose exec -T nabat-scrum-agent hermes cron remove <name>
  ```
  Do not remove unrelated jobs.
- [ ] Restore vault skill files only if they were changed during activation
  outside the approved docs patch. Do not overwrite the newer live vault docs;
  use the pre-activation backups. Do not delete the `vault-data` volume.
- [ ] If a scheduled tick ran and created/moved Jira issues, manually clean up
  those Jira changes; the runtime rollback cannot undo Jira writes.
- [ ] Verify rollback read-only:
  - `.env` matches the backup.
  - Running agent image matches the `pre-cron-scaffold` tag.
  - Vault state is the expected pre-activation state; live docs were not
    overwritten.
  - Services are healthy.
  - `hermes cron list` is back to the recorded baseline (currently expected:
    no jobs before activation).
  - Record the repo commit and image tag used for rollback.
- [ ] Record the rollback reason and any manual follow-up.
