# Nabat-Scrum-Agent — Verification Checklist

> Use alongside `verify.sh` (automated checks). This manual checklist covers
> things that need human eyes.

---

## Pre-Flight (Before First Run)

- [ ] **`.env` populated**: Copy `.env.example` to `.env` and fill in all values
- [ ] **Corporate CA cert**: Place your `company-ca.crt` in `certs/` directory
- [ ] **Team mapping**: Edit `vault/00_Agent_System/team-mapping.yaml` with actual team member identities
- [ ] **Jira project key**: Set `JIRA_PROJECT_KEY` in `.env` to your actual project
- [ ] **Mattermost channels**: Create the team and management channels, add the bot
- [ ] **Vault Git repo**: Create the GitLab repo for the Obsidian vault, push the initial scaffold

## Automated Smoke Tests

```bash
# Build and start the container
docker compose up -d

# Run verification inside the container
docker compose exec nabat-scrum-agent /app/verify.sh

# Or run specific sections
docker compose exec nabat-scrum-agent /app/verify.sh --section git
docker compose exec nabat-scrum-agent /app/verify.sh --section glab
docker compose exec nabat-scrum-agent /app/verify.sh --section jira
docker compose exec nabat-scrum-agent /app/verify.sh --section mattermost
docker compose exec nabat-scrum-agent /app/verify.sh --section rbac
docker compose exec nabat-scrum-agent /app/verify.sh --section llm
docker compose exec nabat-scrum-agent /app/verify.sh --section tasks
docker compose exec nabat-scrum-agent /app/verify.sh --section config
docker compose exec nabat-scrum-agent /app/verify.sh --section policy
```

### Task Helper Gate (`--section tasks`)

The `tasks` section is the hard gate for the per-user task flow. It runs offline
and fails the suite on any red check:

- Unit suites: `tasklib` and `sprint-lifecycle` (both discover targets), sharded
  one process per test module by `run_offline_gate.sh`. The same script is the
  Dockerfile's `gate` stage and the CI job, so the three run one command list.
- `templates verify --all --strict` against `$VAULT_PATH`: the five artifact
  contracts plus every live Draft, manager review, carry-over review, dedup log,
  metrics log, sprint snapshot, and fault ledger. Schema, enums, derived
  invariants, heading order, append-only prefixes, hashes, cross-file
  references, and `template_version` compatibility are all enforced. A warning
  is a failure under `--strict`.
- Single-writer: no runtime file outside `tasklib/writer.py` and
  `transports/jira_write.py` names a Jira task-write tool (the read-only
  `transports/jira.py` may mention read tools only), and nothing outside
  `transports/mattermost.py` posts to the Mattermost REST API. The same section
  runs `verify.sh --self-test`, which plants a violation in each place and proves
  the check catches it.
- Feature switch: the effective mode must parse to `off`, `dry_run`, or `live`;
  a temp-vault probe proves unknown and unreadable both read as `off`.
- Writer dry-run: `tasks write --all --dry-run` plans every registered sprint
  and writes nothing. An unreachable Jira MCP is a warning; a reachable Jira
  whose preflight or marker search fails is a hard failure. A feature switch
  that is off makes the smoke a no-op.

```bash
# Prove the static check itself (also run at the end of --section tasks)
./verify.sh --self-test

# Just the task gate
VAULT_PATH=/workspace/vault ./verify.sh --section tasks
```

### Configuration and Cron (`--section config`)

- `config check` validates the deployed `config.yaml` against the one `nabat:`
  schema and prints every effective value, source and reload class. An unknown,
  mistyped, out-of-range or non-secret placeholder key fails closed and names
  the key; a v1 file is read with a deprecation warning.
- The container `TZ` must equal `nabat.sprint.timezone`.
- `cron reconcile --dry-run` must plan zero changes: the managed Hermes jobs
  match `nabat.schedules` in job name, cron, skill and prompt. A schedule change
  is a config change plus a recreate, never a live reload.

```bash
docker compose exec -T nabat-scrum-agent sh -lc \
  'python3 /workspace/vault/00_Agent_System/skills/tasklib/cli.py config check \
     --config /app/config.yaml --vault /workspace/vault --json'
VAULT_PATH=/workspace/vault ./verify.sh --section config
```

### Collaboration Policy (`--section policy`)

This section names the structural tests that keep the v2 policy from drifting.
The offline gate runs them too; here they are visible one by one:

- **Readers.** Every concrete `TaskError` class declares `person`, `operator` or
  `agent`, every manifest code carries a reader, and only `DRY_RUN` has none.
  The AST walk covers every runtime module: a `person` raise or failure
  envelope whose literal copy contains no Persian fails the build.
- **Artifact templates.** A fenced block a skill writes into the sprint folder
  or the daily report contains Persian; shell, YAML, Mermaid and directory-tree
  blocks stay Latin.
- **Vault commits.** Every Python producer calls `language.vault_commit`; no
  module composes a subject itself.
- **Report empty state.** The daily report skill and its template both write
  «هیچ»; the metrics section owns its own «—».
- **Manifest coverage.** Every manifest code is documented in its owning skill
  and reachable from a test.
- **Generated reference.** `tests.test_config_schema.GeneratedReferenceTest`
  proves the README reference equals `render_reference()`; the test skips in the
  image where `README.md` is absent, and runs in the repo and CI.

```bash
VAULT_PATH=/workspace/vault ./verify.sh --section policy
```

Manual additions for the same flow:

- [ ] `01_Sprints/.task-feature.yaml` reads `off` on a fresh deploy and every
      managed cron job is a no-op.
- [ ] `config check` is clean and `cron reconcile --dry-run` plans zero changes;
      `./verify.sh --section config` reports 0 failed.
- [ ] Run the kill-switch drill in `docs/runbooks/task-management-rollout.md`
      against a vault copy; the switch disables and re-enables cleanly and no
      artifact changes while off.
- [ ] `docs/runbooks/task-management-rollout.md` exists in the code repo and
      the sign-off table is filled before the flow is called production-ready.

## Manual Verification

### 0. Runtime Security Posture
- [ ] Hermes runs as UID 1000: `docker exec nabat-scrum-agent grep '^Uid' /proc/1/status`
- [ ] `HERMES_HOME` is on a persistent volume: `docker exec nabat-scrum-agent grep ' /home/hermes/.hermes ' /proc/mounts`
- [ ] Startup logs contain no security-audit warnings for root or non-persistent data dir
- [ ] `vault-data`, `scope-state`, and `hermes-home` volumes are owned by `hermes:hermes`

### 1. Obsidian Vault Git Sync
- [ ] Agent can clone the vault repo on startup (check container logs)
- [ ] Agent can commit and push a test file
- [ ] Conflict resolution works: edit a file in the repo while agent runs, verify rebase-retry

### 2. GitLab (glab CLI)
- [ ] `glab mr list` returns results (or empty list, not an error)
- [ ] `glab api projects/:id/repository/branches` works
- [ ] Branch name search finds branches matching Jira key patterns

### 3. Jira MCP
- [ ] `getActiveSprintTasks` returns the current sprint's tasks
- [ ] `createIssue` creates a test issue successfully
- [ ] `searchIssues` with JQL returns expected results
- [ ] Clean up: delete the test issue

### 4. Mattermost
- [ ] Bot can post to the team channel
- [ ] Bot can send a DM to a test user
- [ ] Bot can create a thread and reply to it
- [ ] DM reply from a user is received by the gateway

### 4b. Mattermost Scope & Runtime Allowlist (live, human-triggered)

Scope: only channels of `MM_TEAM_NAME` the bot belongs to, DMs from members of
those channels, and outbound posts inside that scope. Run these from a human
Mattermost account; the bot cannot trigger them itself.

Watch the log in one terminal:

```bash
docker logs -f nabat-scrum-agent
```

Observed results are from the `nabat` deployment on 2026-12-01 (A–D) and
2026-12-02 (E). Log timestamps are UTC; Mattermost post timelines are ~88 s
behind the gateway clock. Baseline allowlist: 4 users (`m.jahanbakht` (admin),
`e.davoudi`, `a.mehrabani`, `m.moradi`).

**A. Admin `add`** — in a `MM_TEAM_NAME` channel (e.g. `nabat/off-topic`), as a
member of `MM_ADMIN_USERS`, send:

```text
@nabat_bot add @m.siadati
```

- [x] Bot replies: `✅ added: @m.siadati` / `Effective allowlist: 5 user(s).`
      — observed post `9befufbx8fbhtjysw7qbeetboo`.
- [x] INFO log line: `Mattermost scope: @<admin> added m.siadati (effective allowlist=N+1)`
      — observed `2026-12-01 15:59:24,490 INFO … Mattermost scope: @m.jahanbakht added m.siadati (effective allowlist=5)`.
- [ ] `m.siadati` can now DM the bot and gets a reply (authz allows the DM).
      **Not exercised** — no DM was sent by `m.siadati` during this window.
- [x] No agent turn for the command itself (no `conversation turn: … msg='add …'`)
      — no `inbound message` line and 0 `conversation turn` entries in that container.

**B. Admin `remove`** — in the same channel:

```text
@nabat_bot remove @m.siadati
```

- [x] Bot replies: `✅ removed: @m.siadati` / `Effective allowlist: 4 user(s).`
      — observed post `c8ja7k98w3ds5m5hnoay4psqww`.
- [x] INFO log line: `Mattermost scope: @<admin> removed m.siadati (effective allowlist=N)`
      — observed `2026-12-01 15:59:39,126 INFO … Mattermost scope: @m.jahanbakht removed m.siadati (effective allowlist=4)`.
- [ ] A DM from `m.siadati` is now denied (**and their channel messages too** —
      the allowlist gates every sender); gateway logs `Unauthorized user: … on mattermost`
      and does not answer. **Pending**: no DM was received from `m.siadati`
      (DM channel `zsr1b41w7jgftb31rer6wxgcpo` had no posts and no
      `Unauthorized user` line appeared).

**C. Out-of-team channel** — in `arman/town-square` send:

```text
@nabat_bot status
```

- [x] INFO log line appears with the **arman** channel id (`nh6ydymfjfgtpck5s6yr3wtwac`
      in the current deployment, not `tnp6k1q3zpbnuxkoy35a69x9pr`):
      `Mattermost scope: ignored message in non-allowed channel 'town-square' (<id>) from @<user> post=<post-id>`
      — observed `2026-12-01 16:00:31,436 INFO … ignored message in non-allowed channel 'town-square' (nh6ydymfjfgtpck5s6yr3wtwac) from @m.jahanbakht post=rme9f5xkfi8pmqd5yfmzh6ubzh`.
- [x] **No** `inbound message: … chat=<id>` line for that channel id and **no** bot reply.
- [x] The `nabat/town-square` id (`tnp6k1q3zpbnuxkoy35a69x9pr`) still produces
      `inbound message: …` when used — observed `2026-12-01 16:05:30,140 inbound message: … user=m.moradi chat=tnp6k1q3zpbnuxkoy35a69x9pr`.

**D. Non-admin attempt** — send `@nabat_bot add @someone` as a non-admin:

- [x] Bot replies `⛔ Only Mattermost admins (MM_ADMIN_USERS) can change the allowlist.`
      — observed post `gmms9b7cmif7zdp5u98t18sd6c` from `m.moradi`'s
      `@nabat_bot add @m.siadati` (post `np4piiu4epgxzey4d54nmb7kda`).
- [x] No allowlist change (`added: []`, `removed: ["qfusr135wpfht8znn8nggay6dw"]`,
      `members: 4`) and no agent turn for the command (no `inbound message`,
      no `Mattermost scope: … added/removed` line).

**E. Durability across recreation** (automated):

```bash
./verify_scope_persistence.sh
```

- [x] Confirms the state dir is a mounted volume, injects a delta, recreates the
      container, and verifies the delta is re-applied while base membership is recomputed.
      — observed 2026-12-02 04:48Z, exit code 0:

      ```
        state path: /var/lib/nabat-scope/mattermost_scope.json
        PASS  /var/lib/nabat-scope is backed by a docker volume
        base members: 4, updated_at: 2026-12-01T16:09:51.593609+00:00
        persisted added: scopetest-1796186897
        PASS  gateway reconnected after recreation
        PASS  MATTERMOST_ALLOWED_USERS contains persisted delta
        PASS  MATTERMOST_ALLOWED_CHANNELS resolved (3 channels)
        PASS  state re-applied: members=4, channels=3, added contains scopetest-1796186897
      ```

      After the script's cleanup recreate: `added: []`,
      `removed: ["qfusr135wpfht8znn8nggay6dw"]`, `members: 4`,
      `channels: 3` (`town-square`, `off-topic`, `engineering-leads`),
      `MATTERMOST_ALLOWED_USERS` = the same 4 users, `MATTERMOST_ALLOW_ALL_USERS=false`,
      gateway `running` with `mattermost: connected`, and 0 ERROR/Traceback lines
      in `gateway.log`/`errors.log` (only the root / non-persistent `~/.hermes`
      security-audit warnings that this run started with; both are fixed now).

      Note: the Hermes home (`/home/hermes/.hermes`) and the scope state
      (`/var/lib/nabat-scope`) both live on docker volumes, so gateway logs and
      allowlist deltas survive recreation. Older runs used the ephemeral
      `/root/.hermes`, which no longer exists.


### 4c. Sprint Lifecycle
- [ ] An admin DM `sprint create ...` creates the next number in `01_Sprints/sprint-registry.yaml`
- [ ] A non-admin receives the admin-only refusal from `sprint-lifecycle` and the registry is unchanged
- [ ] A non-admin can use `check-sprint-status` to list sprints and view one sprint
- [ ] The 00:05 tick starts a due sprint and posts one announcement to the team channel
- [ ] The 00:05 tick completes an active sprint at 00:05 on its end date
- [ ] If no next sprint exists, the tick creates a 14-day rollover, carries unfinished tasks, and announces admins/team
- [ ] A planned next sprint suppresses the automatic rollover
- [ ] A kanban sprint can be created/updated and rollover inherits kanban without creating a Jira sprint
- [ ] A scrum sprint creates/uses the Jira sprint on the scrum board
- [ ] `JIRA_BOARD_NAME=NAB-Scrum` resolves to the scrum board `NAB-Scrum` (id 36)
- [ ] `JIRA_BOARD_NAME=nabat-scrum` with `JIRA_BOARD_ALIASES=nabat-scrum=NAB-Scrum` also resolves to board 36
- [ ] `JIRA_BOARD_ID` takes precedence over both board-name forms
- [ ] `python3 -m unittest test_jira_board.py` passes (alias, direct name, ID precedence)
- [ ] With no board name/id configured, admins are asked to choose and no Jira sprint is created
- [ ] `SPRINT_TIMEZONE=Asia/Tehran` makes the tick and date logic use Tehran time
- [ ] A failed announcement post is retried by the next tick
- [ ] `sprint update` changes only the fields the admin named
- [ ] A Jira sprint-create permission denial leaves the sprint in the vault, leaves `jira_sprint_id` unset, and sends a partial-completion report naming the missing Jira side and the fix
- [ ] A partially completed sprint is not announced as active or described as synced to Jira
- [ ] A Jira 403 after the sprint is written to the vault produces a partial-completion report: vault sprint exists, Jira sprint is missing, `jira_sprint_id` is unset, the fix is stated, and the next tick will retry
- [ ] A permission failure is not announced to the team as a normal sprint start/end; it goes to the requester, admins, and management channel
- [ ] The agent does not call `attach-jira` when the Jira sprint was not created or reused

### 5. RBAC & Permissions
- [ ] Admin user can trigger `sprint-kickoff` command
- [ ] Non-admin user is rejected from `sprint-kickoff` with a polite message
- [ ] Non-admin user is rejected from `sprint-lifecycle` mutations with a polite message
- [ ] Non-admin user can use `check-sprint-status` (all_users allowlist)
- [ ] Write-approval gate prevents unauthorized skill modifications
- [ ] A simulated integration 403 produces the SOUL.md partial-completion report with Done / Not done / Why / Current state / Fix / Next step
- [ ] The daily management report lists unresolved agent permission failures under "Agent Operational Blockers"

### 6. Sprint Kickoff (End-to-End)
- [ ] Submit sprint metadata via Mattermost; the agent registers it and scaffolds the vault folder
- [ ] The team announcement says only "planning opened" and contains no task counts
- [ ] A Scrum kickoff that receives task blocks refuses them with a one-line `task-intake` pointer and performs no task or Jira write
- [ ] The 00:05 tick posts the task-bearing kickoff summary after the writer and overview
- [ ] A Kanban kickoff stays on the guarded legacy branch and is not reachable for Scrum
- [ ] `feature guard --sprint <name>` reports the new flow at or above the cutover and the legacy path below it or when the feature is off
- [ ] A Jira permission denial leaves the vault registration and scaffolding committed, reports the partial Jira status, and does not claim the plan was synced

### 6b. Peer Decline and Contest

- [ ] `request decline --reason-code capacity|conflict|skills|scope_unclear|other`
      is terminal; the creator's Draft carries the coarse band and a
      one-working-day `contest_deadline`, never the exact code or the `--note`.
- [ ] The same content cannot return through `task assign` or `request create`
      for that person in that sprint (`REQUEST_DECLINED_BEFORE` /
      `ASSIGNMENT_DECLINED`).
- [ ] `request contest --reason "<why>"` inside the window reopens the existing
      escalation as `escalation_source: declined`; outside it the command
      returns `REQUEST_CONTEST_WINDOW_CLOSED`.
- [ ] `request uphold --admin <admin> --reason "<why>"` finalises the decline;
      `request override` is refused for the `wrong_ask` band and marked
      `override_after_decline` in the allowed bands.

### 7. Nightly Audit (Simulated)
- [ ] Manually trigger the nightly audit skill
- [ ] Verify it cross-checks Jira ↔ GitLab correctly
- [ ] Verify DMs are consolidated (one per developer)
- [ ] Verify DM tone matches SOUL.md guidelines
- [ ] Verify audit log written to `01_Daily_Clarifications.md`

### 8. Daily Report (Simulated)
- [ ] Manually trigger the daily report skill
- [ ] Verify Mermaid pie chart renders correctly in Mattermost
- [ ] Verify blocker dependency graph appears when blockers exist
- [ ] Verify developer clarifications are included (not raw silence)
- [ ] Verify report archived in `02_Daily_Reports/`
- [ ] Agent Operational Blockers writes «هیچ» when nothing is outstanding; the
      metrics section keeps its own «—» and the report never promises a removed
      "No crossed exceptions" line
- [ ] After the report, `metrics digest --actor scheduler` posts one totals-only
      team digest with no names, ranking or vault path; it skips a non-working
      day, an empty/unchanged sprint, and a team below three active developers
- [ ] A `TEAM_CHANNEL_UNAVAILABLE` appears under Agent Operational Blockers and
      is not re-posted by hand; fault proposals never appear in the report

### 9. Agent Backlog Groomer
- [ ] `backlog add: test idea` creates a new BL-NNN entry
- [ ] `backlog refine: BL-NNN` enters Grill Mode (one question at a time)
- [ ] `backlog stage: BL-NNN` creates a Git branch + MR
- [ ] Admin receives Mattermost notification with MR link
- [ ] Admin can request edits via chat and agent applies them

## Sprint Board-Alias Activation & Rollback

### Post-recreation verification

Run the read-only verifier after intentionally recreating the services:

```bash
cd nabat-scrum-agent
./verify_sprint_activation.sh
```

It checks service status, agent environment, live vault skill files, live board
resolution (alias, direct name, and board-ID precedence), Jira MCP TLS/tools,
the lifecycle cron, and recent logs. It **does not** start, stop, build,
recreate, or restart services.

Overrides if your deployment differs:

```bash
BOARD_NAME=NAB-Scrum BOARD_ALIAS=nabat-scrum \
BOARD_ALIASES=nabat-scrum=NAB-Scrum \
EXPECTED_BOARD_ID=36 PRECEDENCE_BOARD_ID=35 LOG_SINCE=10m \
./verify_sprint_activation.sh
```

### Rollback verification (read-only)

After an intentional rollback, verify the restored state without recreating services:

- [ ] **`.env` restored** — compare with the pre-activation backup:
  ```bash
  cmp -s .env .env.bak-YYYY-MM-DD && echo "env matches backup"
  ```
  Or diff only `JIRA_BOARD_NAME`, `JIRA_BOARD_ALIASES`, and `JIRA_BOARD_ID`.
- [ ] **Previous image tag exists**:
  ```bash
  docker image inspect nabat-scrum-agent-nabat-scrum-agent:pre-04f0a67 --format '{{.Id}}'
  ```
- [ ] **Running agent uses that image**:
  ```bash
  test "$(docker inspect nabat-scrum-agent --format '{{.Image}}')" = \
       "$(docker image inspect nabat-scrum-agent-nabat-scrum-agent:pre-04f0a67 --format '{{.Id}}')"
  ```
- [ ] **Vault state restored** — the live vault is at the pre-activation commit and
  does not contain the new board helper/alias markers:
  ```bash
  git -C <vault-path> rev-parse HEAD
  test ! -f <vault-path>/00_Agent_System/skills/sprint-lifecycle/jira_board.py
  ! grep -q JIRA_BOARD_ALIASES <vault-path>/00_Agent_System/skills/sprint-lifecycle/REFERENCE.md
  ```
  Replace `<vault-path>` with the host vault repo or `/workspace/vault` inside the container.
- [ ] **Services healthy**:
  ```bash
  docker compose ps
  docker inspect nabat-scrum-agent --format '{{.State.Health.Status}}'   # healthy
  ```
- [ ] **No board-alias config remains in the running agent**:
  ```bash
  docker compose exec -T nabat-scrum-agent env | grep -E 'JIRA_BOARD_(NAME|ALIASES|ID)' || true
  ```
  Expect the restored/pre-activation values.
- [ ] These checks are read-only. Do not run `docker compose up`, `down`, or
  `restart` merely to verify rollback.

## Post-Verification

- [ ] Delete test Jira issues
- [ ] Delete test Git branches
- [ ] Clear test entries from `backlog.md`
- [ ] Verify container logs are clean (no recurring errors)
