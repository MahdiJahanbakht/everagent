# Nabat-Scrum-Agent

Autonomous AI Scrum Master agent — a servant-leader, facilitator, and process guardian for engineering teams.

## Quick Start

```bash
# 1. Configure
cp .env.example .env              # fill in real values
mkdir -p certs
cp /path/to/company-ca.crt certs/ # your corporate CA

# 2. Edit team mapping
vim vault/00_Agent_System/team-mapping.yaml

# 3. Build & run
docker compose up -d

# 4. Verify
docker compose exec nabat-scrum-agent /app/verify.sh
```

See [VERIFICATION.md](VERIFICATION.md) for the full verification checklist.

## Troubleshooting

### A build used to fail downloading `glab` (HTTP 403)

It no longer downloads anything: `glab` is installed from the Debian archive the
base image already uses. `gitlab.com` is blocked from this network (Cloudflare
1009), and the old release download only worked while its layer stayed cached —
which made a clean build impossible and made an unrelated Dockerfile edit fail.

### `docker compose build` is fast; the test suite is not

`docker compose build` builds the `runtime` target and stops there. The unit
suite lives in the `gate` stage, because it is validation rather than part of
the artifact, and CI plus `verify.sh` both run it. Build it when you want the
image-layout proof:

```bash
docker build --target gate -t nabat-scrum-agent:gate .
```


## Architecture

```
nabat-scrum-agent/
├── Dockerfile                    # Multi-stage image: runtime, plus a gate stage
├── .dockerignore                 # Keeps secrets and bytecode out of the context
├── entrypoint.sh                 # Startup: CA, git auth, vault clone, hermes
├── docker-compose.yml            # PoC orchestration
├── config.yaml                   # Hermes zone + nabat: knobs (capacity, dedup, schedules, ...)
├── .env.example                  # Required environment variables
├── run_offline_gate.sh           # Offline suite: Dockerfile gate, verify.sh, CI
├── verify.sh                     # Automated smoke tests
├── VERIFICATION.md               # Manual verification checklist
├── certs/                        # Corporate CA certificate
│   └── company-ca.crt
└── vault/                        # Obsidian vault (Git-backed)
    ├── 00_Agent_System/
    │   ├── SOUL.md               # Agent persona & guardrails
    │   ├── team-mapping.yaml     # Cross-platform identity map
    │   ├── backlog.md            # Agent improvement backlog
    │   ├── capabilities.md       # Active skill registry
    │   └── skills/
    │       ├── sprint-kickoff/
    │       ├── sprint-lifecycle/
    │       ├── task-intake/
    │       ├── task-approval/
    │       ├── task-scheduler/
    │       ├── tasklib/          # shared task helper runtime
    │       ├── check-sprint-status/
    │       ├── nightly-audit-and-ping/
    │       ├── daily-management-report/
    │       └── agent-backlog-groomer/
    ├── 01_Sprints/               # Per-sprint data + sprint registry
    ├── 02_Daily_Reports/         # Archived reports
    └── 99_Templates/             # Input templates
```

## Runtime Security

- Hermes runs as the unprivileged `hermes` user (UID 1000). The entrypoint starts as root only long enough to trust the runtime CA and repair named-volume ownership, then drops privileges with `setpriv`.
- `/home/hermes/.hermes` is backed by the `hermes-home` named volume, so sessions, memory, skills, cron jobs, and auth survive container recreation.
- `vault-data`, `scope-state`, and `hermes-home` are chowned to `hermes:hermes` on startup.
- On upgrade from the previous root-based layout, back up `/root/.hermes` **before** recreating the container. That path was ephemeral in the container filesystem; the new `hermes-home` volume starts fresh and does not import it automatically. The vault and scope-state volumes are unchanged.

Verify the posture:

```bash
docker exec nabat-scrum-agent grep '^Uid' /proc/1/status        # 1000
docker exec nabat-scrum-agent grep ' /home/hermes/.hermes ' /proc/mounts
docker exec nabat-scrum-agent cat /home/hermes/.hermes/logs/errors.log
```

## Configuration reference

Every operational knob lives under `nabat:` in `config.yaml`; the top level
stays Hermes's own schema. This section is generated from
`vault/00_Agent_System/skills/tasklib/config_schema.py` — edit the schema, then
regenerate it from the repo root:

```bash
cd nabat-scrum-agent
PYTHONPATH=vault/00_Agent_System/skills python3 -m tasklib.config_schema
```

The command rewrites only the marked section and reports `already current` when
nothing moved; `tests.test_config_schema.GeneratedReferenceTest` fails if the
README and the schema ever disagree. `task config check` prints the same values
against the deployed file.

<!-- BEGIN GENERATED CONFIG REFERENCE -->
Every key below lives under `nabat:` in `config.yaml`. An absent block
means the documented default. A malformed, mistyped, out-of-range or
unknown key inside `nabat:` fails closed and names the key.

### `nabat:` keys

| Key | Type | Default | Reload | Read by | Meaning |
|---|---|---|---|---|---|
| `capacity.workdays` | weekday list | sat, sun, mon, tue, wed | next sprint | `tasklib.capacity` | Working weekdays, one of mon..sun; empty is invalid. |
| `capacity.hours_per_day` | number | 9 | next sprint | `tasklib.capacity` | Hours in one full capacity day (1–24). |
| `capacity.estimate_hours_per_day` | number | 8 | next sprint | `tasklib.intake` | Hours a day unit means at intake; a positive 0.5 multiple no greater than hours_per_day. Day and half-day are input units only. |
| `capacity.ceremony_days` | integer | 1 | next sprint | `tasklib.capacity` | Ceremony days deducted from each work week (>=0). |
| `capacity.task_hours_step` | number | 0.5 | next sprint | `tasklib.capacity` | Rounding step for task hours (>0). |
| `capacity.utilization_decimals` | integer | 1 | next sprint | `tasklib.capacity` | Decimal places in a rendered utilization percentage (>=0). |
| `dedup.weights.title` | number | 0.6 | live | `tasklib.dedup` | Title contribution to the duplicate score. |
| `dedup.weights.cause` | number | 0.3 | live | `tasklib.dedup` | Cause contribution to the duplicate score. |
| `dedup.weights.assignee` | number | 0.1 | live | `tasklib.dedup` | Assignee contribution to the duplicate score. |
| `dedup.title_threshold` | number | 0.6 | live | `tasklib.dedup` | Title score at which a candidate is shown. |
| `dedup.likely_threshold` | number | 0.8 | live | `tasklib.dedup` | Combined score at which a candidate is a likely duplicate. |
| `dedup.shared_token_min` | integer | 3 | live | `tasklib.dedup` | Shared tokens needed for an assignee match to count (>=0). |
| `dedup.jira_lookback_days` | integer | 90 | live | `tasklib.dedup` | Jira lookback window for duplicate search, in days (>=0). |
| `dedup.jira_max_results` | integer | 50 | live | `tasklib.dedup` | Maximum Jira results per duplicate search (>=1). |
| `dedup.max_candidates` | integer | 3 | live | `tasklib.dedup` | Maximum duplicate candidates shown per task (>=1). |
| `dedup.max_query_tokens` | integer | 5 | live | `tasklib.dedup` | Maximum title/cause tokens in a Jira query (>=1). |
| `dedup.stopwords` | string list | built-in 105-word bilingual seed | live | `tasklib.dedup` | Extra bilingual stopwords; merged with the built-in seed list. |
| `metrics.retention_sprints` | integer | 12 | live | `tasklib.metrics` | Sprints of snapshots kept before pruning (>=0). |
| `metrics.digest_hour` | integer | 12 | live | `tasklib.metrics` | Local hour (0–23) at or after which the daily team digest fires. |
| `faults.decision_working_days` | integer | 2 | live | `tasklib.faults` | Working days an admin has to decide a fault proposal (>=0). |
| `faults.reproposal_cooldown_sprints` | integer | 2 | live | `tasklib.faults` | Sprints before a dismissed fault pattern may be proposed again (>=0). |
| `faults.types.commitment_pattern.min_consecutive_sprints` | integer | 2 | live | `tasklib.faults` | Consecutive sprints that raise a commitment pattern (>=1). |
| `faults.types.responsiveness_pattern.min_sprints` | integer | 2 | live | `tasklib.faults` | Sprints that raise a responsiveness pattern (>=1). |
| `faults.types.peer_pattern.min_expired` | integer | 2 | live | `tasklib.faults` | Expired peer requests that raise a peer pattern (>=1). |
| `faults.types.peer_pattern.min_sprints` | integer | 2 | live | `tasklib.faults` | Sprints that raise a peer pattern (>=1). |
| `faults.severity.medium_at_consecutive_sprints` | integer | 3 | live | `tasklib.faults` | Consecutive sprints that make a fault medium (>=1). |
| `faults.severity.high_at_consecutive_sprints` | integer | 4 | live | `tasklib.faults` | Consecutive sprints that make a fault high (>=1). |
| `thresholds.stall_hours` | number | 24 | live | `nightly-audit-and-ping` | In Progress with no GitLab activity for this many hours is a stall (>=0). |
| `thresholds.mr_review_wait_hours` | number | 48 | live | `nightly-audit-and-ping` | An open MR without review activity for this many hours is a wait (>=0). |
| `sprint.registry` | string (optional) | — | live | `tasklib.tick` | Sprint registry path; absent means <vault>/01_Sprints/sprint-registry.yaml and SPRINT_REGISTRY remains the operator override. |
| `sprint.timezone` | IANA timezone | Asia/Tehran | restart | `tasklib.tick` | Sprint and container timezone; TZ must equal it. |
| `jira.base_url` | string (optional) | — | live | `tasklib.writer` | Jira base URL; keep it in the environment and name it here. |
| `jira.service_username` | string (optional) | — | live | `tasklib.writer` | Service account used as the reporter fallback. |
| `jira.project_keys` | string or list |  | live | `tasklib.writer` | Jira project key(s): a comma-separated string or a list. |
| `jira.board_id` | string (optional) | — | live | `tasklib.writer` | Optional Scrum board id. |
| `jira.board_name` | string (optional) | — | live | `tasklib.writer` | Preferred Scrum board name (case and separator insensitive). |
| `jira.board_aliases` | string (optional) | — | live | `tasklib.writer` | Comma-separated board alias=target pairs. |
| `jira.cancel_status` | string (optional) | — | live | `tasklib.writer` | Optional transition name used to cancel an issue. |
| `gitlab.base_url` | string (optional) | — | live | `tasklib.metrics` | GitLab base URL; keep it in the environment and name it here. |
| `gitlab.projects` | string or list |  | live | `tasklib.metrics` | GitLab projects whose merged MRs feed the close metrics: ids or group/project paths, a comma-separated string or a list. Absent means no read and a null count. The token comes from GITLAB_METRICS_TOKEN, then GITLAB_GROUP_ACCESS_TOKEN, then GITLAB_TOKEN. |
| `schedules.nightly-audit.job` | string | nightly-audit-and-ping | restart | `tasklib.cron` | Hermes cron job name (managed by `cron reconcile`). |
| `schedules.nightly-audit.cron` | 5-field cron | 0 20 * * * | restart | `tasklib.cron` | Five-field cron expression. |
| `schedules.nightly-audit.skill` | string | nightly-audit-and-ping | restart | `tasklib.cron` | Skill the job runs. |
| `schedules.nightly-audit.prompt` | text | Run the nightly-audit-and-ping skill: cross-check active Jira tasks against GitLab activity, send at most one polite Mattermost DM per developer with anomalies, and log results in 01_Daily_Clarifications.md. | restart | `tasklib.cron` | Self-contained prompt handed to Hermes. |
| `schedules.daily-report.job` | string | daily-management-report | restart | `tasklib.cron` | Hermes cron job name (managed by `cron reconcile`). |
| `schedules.daily-report.cron` | 5-field cron | 0 12 * * * | restart | `tasklib.cron` | Five-field cron expression. |
| `schedules.daily-report.skill` | string | daily-management-report | restart | `tasklib.cron` | Skill the job runs. |
| `schedules.daily-report.prompt` | text | Run the daily-management-report skill: generate the 48-hour management report with Mermaid diagrams, archive in 02_Daily_Reports/, commit/push, post to the management channel, then run `metrics digest` so the helper posts the totals-only team digest to the team channel. | restart | `tasklib.cron` | Self-contained prompt handed to Hermes. |
| `schedules.sprint-lifecycle-tick.job` | string | sprint-lifecycle-tick | restart | `tasklib.cron` | Hermes cron job name (managed by `cron reconcile`). |
| `schedules.sprint-lifecycle-tick.cron` | 5-field cron | 5 0 * * * | restart | `tasklib.cron` | Five-field cron expression. |
| `schedules.sprint-lifecycle-tick.skill` | string | sprint-lifecycle | restart | `tasklib.cron` | Skill the job runs. |
| `schedules.sprint-lifecycle-tick.prompt` | text | Run the sprint-lifecycle skill in tick mode: execute its tick helper, post pending start/end/rollover announcements, create the 14-day rollover sprint when no next sprint exists, migrate unfinished tasks to the new Jira sprint, alert admins and the team, and commit/push the registry and sprint folders. | restart | `tasklib.cron` | Self-contained prompt handed to Hermes. |
| `schedules.task-sweep.job` | string | planner-reminder-sweep | restart | `tasklib.cron` | Hermes cron job name (managed by `cron reconcile`). |
| `schedules.task-sweep.cron` | 5-field cron | 0 9,12,17 * * * | restart | `tasklib.cron` | Five-field cron expression. |
| `schedules.task-sweep.skill` | string | task-scheduler | restart | `tasklib.cron` | Skill the job runs. |
| `schedules.task-sweep.prompt` | text | Run the task-scheduler skill in sweep mode: execute the scheduler sweep helper, send only due reminders as private DMs inside each recipient's preferred_dm_hours, record every send in the per-sprint notification ledger, retry failed sends, and never decide, approve, or post to the team channel. | restart | `tasklib.cron` | Self-contained prompt handed to Hermes. |

### Cron jobs

`nabat.schedules` is the only cron definition; `task cron reconcile`
creates, edits in place, or removes the managed Hermes jobs. Skill
frontmatter carries `schedule: config`, never an expression.

Entrypoint pins every managed job to `LITELLM_MODEL` and to the provider
Hermes resolves from the live config (`cron reconcile --model
"${LITELLM_MODEL}"`), because Hermes fails an unpinned job closed when the
global model or provider changes. Changing either and recreating the container
repins all four jobs; a reconcile that cannot pin aborts startup.
`hermes cron create/edit` has no `--model`/`--provider` flag, so the pin goes
through Hermes' job-store API and is read back before the gateway starts.

| Config key | Job | Cron | Skill | Reload |
|---|---|---|---|---|
| `schedules.nightly-audit` | `nightly-audit-and-ping` | `0 20 * * *` | `nightly-audit-and-ping` | restart |
| `schedules.daily-report` | `daily-management-report` | `0 12 * * *` | `daily-management-report` | restart |
| `schedules.sprint-lifecycle-tick` | `sprint-lifecycle-tick` | `5 0 * * *` | `sprint-lifecycle` | restart |
| `schedules.task-sweep` | `planner-reminder-sweep` | `0 9,12,17 * * *` | `task-scheduler` | restart |

### Not configurable

| Constant | Value | Why it stays in code |
|---|---|---|
| config_version | 2 | Artifact schema gate, not a policy knob. |
| sprint length | 14 days | Rollover is a lifecycle rule; changing it is a code change. |
| sprint calendar | planning/calendar.yaml | Per-sprint team off days live in the sprint record, not the global config. |
| nightly anomaly DM cap | 1 per developer per run | A variable cap is a later policy change; the cron prompt states the literal. |
| notification ledger schema | 1 | Stored state shape; a new shape is a migration, not a knob. |
| cron managed-state path | $HERMES_HOME/nabat/managed-crons.json | Reconcile bookmark; derived, never hand-edited. |
<!-- END GENERATED CONFIG REFERENCE -->

### Task flow commands (collaboration policy v2)

These are the commands v2 adds or re-aims. Every one returns a single JSON
envelope with `reader` (`person`, `operator` or `agent`) beside `code`; the
owning skill's reference carries the full flag set.

| Command | Owner | What it does |
|---|---|---|
| `config check [--json]` | `task-approval` | Validate `config.yaml` against the one schema and print every effective value, its source and its reload class. `--json` adds the raw document. |
| `cron reconcile [--dry-run] [--model <model>]` | `task-scheduler` | Make the managed Hermes jobs match `nabat.schedules`: create, edit in place, or remove only what a previous reconcile recorded. `--dry-run` prints the plan; `--model` pins every managed job to that model (entrypoint passes `LITELLM_MODEL`). |
| `request decline --reason-code <capacity\|conflict\|skills\|scope_unclear\|other> [--note "<private>"]` | `task-intake` | Terminal decline of a peer request. The exact code and note stay in the target's `peer_declines[]`; the creator sees only the coarse band and the one-working-day contest deadline. |
| `request contest --reason "<why>"` | `task-intake` | Creator or admin reopens a decline as an escalation (`escalation_source: declined`) inside the one-working-day window. |
| `request uphold --admin <admin> --reason "<why>"` | `task-approval` | Finalise the declined request. `request override` is refused for the `wrong_ask` band. |
| `metrics digest --actor scheduler [--sprint "<Sprint name>"] [--now <ISO>] [--dry-run]` | `task-scheduler` | Render and post the totals-only town-square digest after the 12:00 report. Skips a non-working day, an empty or unchanged sprint, and a team below three active developers. |

v2 records: the self-consent mark, the self-decision mark plus
`conflict_roles`, the decline block (`reason_band`, `contest_deadline`,
`appealable`), `peer_declines[]` in the target's Draft only, and
`override_after_decline`.

v2 ledger kinds: `review_decision`, `review_expiry_warning`, `adhoc_consent`
(alongside the existing reminder and carry kinds).

## Skills

| Skill | Trigger | Schedule | Description |
|-------|---------|----------|-------------|
| sprint-kickoff | Admin command | Manual | Register metadata, scaffold vault, post neutral "planning opened" (no Scrum task writes) |
| task-intake | All users | Manual | Draft intake, dedup, capacity, submit, peer/ad-hoc/carry, decline and contest, Jalali dates, private `my metrics` |
| task-approval | Admin command | Manual | Review decisions, manager-assigned work, escalation and contest uphold, carry, post-approval edits, `config check` |
| task-scheduler | Cron | `config: task-sweep` | One global reminder sweep, metrics replay, `cron reconcile`, and the 12:00 `metrics digest`; private DMs only |
| sprint-lifecycle | Admin command + cron | `config: sprint-lifecycle-tick` | Create/start/end/update Scrum/Kanban sprints; auto transition + 14-day rollover |
| check-sprint-status | All users | Manual | Read-only sprint list/status |
| nightly-audit-and-ping | Cron | `config: nightly-audit` | Jira ↔ GitLab audit, Persian audit log and developer DMs |
| daily-management-report | Cron | `config: daily-report` | Persian 48h report with Mermaid diagrams, then the totals-only team digest |
| agent-backlog-groomer | Admin command | Manual | Capture/refine/stage improvements |

## Collaboration policy v2

The v2 policy (spec #66, scheduled by
[`docs/plan/collaboration-v2-backlog.md`](../docs/plan/collaboration-v2-backlog.md))
is implemented as slices S0–S18:

- one `nabat:` config schema, `config check`, a generated reference, and
  `nabat.schedules` with `cron reconcile`;
- a `reader` on every failure and in the envelope, one Persian voice for the
  person, English diagnostics, and Jalali input stored as ISO;
- estimate days converted to hours, self-consent and self-decision, banded
  declines with contest and uphold, and mid-sprint first notices;
- one ledgered Persian DM per review decision;
- town-square totals above the three-developer floor, with the per-person table
  and series kept private;
- one Persian vault-commit helper, Persian artifact templates, and the
  five structural tests in `verify.sh --section policy`.

The operator rollout record, including the deployment step after the PR merge
and the two known gaps filed as
[#87](https://github.com/MahdiJahanbakht/everagent/issues/87), is in
[`docs/runbooks/task-management-rollout.md`](../docs/runbooks/task-management-rollout.md)
§13.

## Integrations

- **LiteLLM** — OpenAI-compatible LLM proxy
- **Jira** — MCP server (task management)
- **GitLab** — glab CLI (code activity, MRs)
- **Mattermost** — Built-in Hermes connection (inbound + outbound)
- **Obsidian Vault** — Git-backed shared source of truth
