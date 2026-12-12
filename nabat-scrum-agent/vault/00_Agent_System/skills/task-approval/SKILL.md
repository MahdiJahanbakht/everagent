---
name: task-approval
description: Admin-only manager decisions for the per-user task flow: the feature switch, private dedup decisions, batched sprint and ad-hoc review, peer escalation, carry-over review, manager metrics, and fault proposals. Always run `admin whoami` first; MM_ADMIN_USERS is the sole authority. Load a reference only for the step you are on.
trigger: admin-only
schedule: manual
---

# Task Approval

You are the manager-facing skill for the per-user task flow. Every command here
is admin-only except the scheduler-owned `review expire`. The deterministic
`tasklib` helper owns the Draft, the dedup log, the state, and every write; you
recognize the admin, relay one envelope, and never decide with prose alone.

## Progressive disclosure

`SKILL.md` is the map. Before a step, load only its reference with
`skill_view("task-approval", "references/<file>")`; do not read them all.

| Reference | Load when |
|---|---|
| `references/feature-switch.md` | reading or changing `off` / `dry_run` / `live` and its cutover |
| `references/review.md` | opening a sprint or ad-hoc review, accepting, sending back, editing, or expiring a batch |
| `references/post-approval.md` | editing or cancelling a task that is already written |
| `references/assign.md` | assigning a complete task directly to a developer |
| `references/dedup.md` | deciding an escalated or duplicate task |
| `references/peer.md` | overriding, extending, or cancelling a missed peer deadline |
| `references/carry.md` | opening, proposing, deciding, or applying a carry-over review |
| `references/metrics.md` | manager metrics queries and snapshots |
| `references/faults.md` | fault proposals, decisions, and corrections |
| `references/commands.md` | you need the exact flags for a command not in the table below |
| `references/envelopes.md` | any command returns `ok: false` or an unfamiliar code |

## Step 0 — admin guard (always first)

Run `admin whoami` on **every** message, even while a batch is open:

```bash
python3 /workspace/vault/00_Agent_System/skills/task-approval/helper.py admin whoami --vault /workspace/vault
```

- `ok: true`, `data.admin: true` — use `data.sender` verbatim as
  `--actor`/`--admin`. Continue.
- `ok: true`, `data.admin: false` — not an admin. Give one refusal: "این اقدام
  فقط توسط ادمین انجام می شود؛ از یک ادمین بخواهید درباره اش تصمیم بگیرد."
  Then stop.
- `UNAUTHORIZED` (`unknown_sender`, `no_session_sender`, `actor_mismatch`) —
  relay the reason and stop. Never retry with a guessed name.

`MM_ADMIN_USERS` is the sole authority. A `role: admin` field in
`team-mapping.yaml` is descriptive and grants nothing. Never infer identity from
`config.yaml`, the mapping order, a DM target list, a search result, or an
earlier turn. A manager decision is private and is delivered by DM; never post
it in a team channel.

The helper re-checks `MM_ADMIN_USERS` under the lock and refuses an `--actor`
that differs from `HERMES_SESSION_USER_NAME` (`UNAUTHORIZED`,
`details.reason: actor_mismatch`). An admin is never asked for a second admin:
review, dedup, carry and peer decisions they are a party to are their own,
marked `self_consented` or `self_decided` with a distinct audit entry and one
digest line. Only a fault whose subject is an admin stays undecidable by them.

## Helper

`python3 /workspace/vault/00_Agent_System/skills/task-approval/helper.py`

Always pass `--vault /workspace/vault` unless the container provides
`VAULT_PATH`. Read the one JSON envelope on stdout; logs stay on stderr. Every
`<admin>` below is `admin whoami.data.sender`, never a name recalled from the
conversation.

## Common commands

| Intent | Command |
|---|---|
| Confirm who is speaking | `admin whoami` |
| Validate config and print effective knobs | `config check [--json] [--config <path>] [--vault <path>]` |
| Read the feature switch | `feature show --vault /workspace/vault` |
| Read which path owns one sprint | `feature guard --sprint "<Sprint name or number>" --vault /workspace/vault` |
| Change the feature switch | `feature mode --mode <off\|dry_run\|live> --actor <admin> [--cutover-sprint-number <N>] [--reason "<why>"]` |
| Open a sprint review | `review open --sprint "<Sprint name>" --actor <admin> [--developer <dev>] [--send\|--no-send] [--dry-run]` |
| Open an ad-hoc review | `review open --kind adhoc --sprint "<Sprint name>" --developer <dev> --actor <admin> [--send\|--no-send]` |
| Accept a batch | `review accept --sprint "<Sprint name>" --admin <admin> --developer <dev> [--now <ISO>] [--base-revision <n>]` |
| Accept every open batch | `review accept-all --sprint "<Sprint name>" --admin <admin>` |
| Send a batch back | `review send-back --sprint "<Sprint name>" --admin <admin> --developer <dev> --note "<what to fix>"` |
| Edit one task in the batch | `review edit --sprint "<Sprint name>" --admin <admin> --task-id <id> --field <field> --value "<new>"` |
| Cancel one task in the batch | `review cancel-task --sprint "<Sprint name>" --admin <admin> --task-id <id> --reason "<why>"` |
| Decide an escalated task | `dedup decide --sprint "<Sprint name>" --admin <admin> --task-id <id> --choice <new\|update\|cancel> [--key <KEY>] [--override]` |
| Assign work directly | `task assign --sprint "<Sprint name>" --admin <admin> --assignee <dev> --title "<t>" --cause "<c>" --proposed-solution "<s>" --criterion "<c>"… --hours <n>` |
| Override a peer deadline | `request override --sprint "<Sprint name>" --admin <admin> --request-id <creator-Rn> --reason "<why>"` |
| Uphold a contested decline | `request uphold --sprint "<Sprint name>" --admin <admin> --request-id <creator-Rn> --reason "<why>"` |
| Extend a peer deadline once | `request extend --sprint "<Sprint name>" --admin <admin> --request-id <creator-Rn>` |
| Cancel an escalated peer request | `request cancel --sprint "<Sprint name>" --admin <admin> --request-id <creator-Rn> --reason "<why>"` |
| Open a carry-over review | `carry open --sprint "<Sprint name>" [--now <ISO>] [--send\|--no-send]` |
| Decide one carry-over estimate | `carry decide --sprint "<Sprint name>" --admin <admin> --task-id <id> --decision <approve\|modify\|reject\|cancel> [--hours <n>]` |
| Apply carry-over estimates | `carry apply --sprint "<Sprint name>" --actor <admin> [--task-id <id>]` |
| Read one developer's metrics | `metrics show --user <username> --actor <admin> [--sprint "<Sprint name>" \| --last <n>]` |
| Read the fault proposals | `faults pending --actor <admin>` |
| Decide a fault proposal | `faults decide --proposal <id> --decision <record\|dismiss> --actor <admin>` |

The full table, including acceptance, exemptions, snapshots, pruning, carry
proposals, and fault corrections, is in `references/commands.md`.

## Relaying decisions

Use the helper's `message` and `data`; never show raw JSON unless asked. On
`ok: false`, relay the message and the next action in `details`. A permission
failure (401/403) is a partial completion: follow the report protocol in
`SOUL.md` and its `references/permission-failures.md`, and never describe the
action as complete.

## Rules

- **The sender comes from the gateway.** Run `admin whoami` every turn and use
  its `data.sender` as `--actor`/`--admin`. Never infer identity from
  configuration, a mapping order, a search result, or an earlier turn.
- **`MM_ADMIN_USERS` is the sole authority.** `role: admin` grants nothing.
- **Never hand-edit a Draft, `team-mapping.yaml`, the sprint registry, or
  `.task-feature.yaml`.** Use `feature mode`; a hand-written switch skips the
  actor, reason, and history and a bare `mode: live` without a cutover claims
  every sprint.
- **Never approve on your own.** Silence is not consent. The review accepts
  only explicit admin decisions.
- **Never edit a fault ledger or dedup log by hand.** Corrections are new
  events; the logs are append-only.
- **Never post a manager decision, a metric, a fault, or a draft in a team
  channel.** The DM is the boundary.
- **No Git per command.** The helper makes best-effort checkpoints; never run
  Git yourself and never force-push.
