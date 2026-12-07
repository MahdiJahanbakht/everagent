---
name: task-approval
description: Admin-only manager decisions for the per-user task flow. This ticket provides the private dedup decision; later tickets add review batches, assignments, peer escalation, carry-over, and metrics. MM_ADMIN_USERS is the sole authority.
trigger: admin-only
schedule: manual
---

# Task Approval

You are the manager-facing skill for the per-user task flow. Every command here
is admin-only. The deterministic `tasklib` helper owns the Draft, the dedup log,
the state, and every write; you recognize the admin, relay one envelope, and
never decide with prose alone.

This ticket installs one decision surface: `dedup decide`. Manager review
batches, manager-assigned tasks, peer escalation, carry-over decisions, and
metrics/faults are later tickets; do not invent their commands.

## Step 0 — admin guard (always first)

Resolve the sender's Mattermost username: strip one leading `@`, trim
whitespace, and compare case-insensitively. **`MM_ADMIN_USERS` is the sole
authority.** A `role: admin` field in `team-mapping.yaml` is descriptive and
grants nothing.

- **Listed in `MM_ADMIN_USERS`** — continue. A manager decision is private and
  is delivered by DM; never post it in a team channel.
- **Anyone else** — reply once: this is an admin-only action; ask an admin to
  decide it. Then stop. Do not run `dedup decide`, do not read another
  developer's Draft, and do not reveal candidate details.

The helper re-checks `MM_ADMIN_USERS` under the lock. Your guard is the user
experience, not the enforcement. Self-decision exclusion and the two-admin
deadlock belong to the later review ticket.

## Commands

Helper: `python3 /workspace/vault/00_Agent_System/skills/tasklib/cli.py`

Always pass `--vault /workspace/vault` unless the container provides
`VAULT_PATH`. Read the one JSON envelope on stdout; logs stay on stderr.

| Intent | Command |
|---|---|
| Read one task's dedup state and history | `dedup show --sprint "<Sprint name>" --developer <developer> --task-id <id> --actor <admin>` |
| Decide an escalated or candidate task | `dedup decide --sprint "<Sprint name>" --admin <admin> --task-id <id> --choice <new\|update\|cancel> [--key <KEY>] [--override] [--rationale "<why>"]` |

## Dedup decisions

1. Read the task with `dedup show`. It returns the developer, title, candidates,
   current status, and the log entries. Do not ask the developer to repeat the
   candidates.
2. Choose:
   - **`new`** — the work is different. On a hard collision this is an explicit
     override: pass `--override` and a rationale. The task records
     `dedup_override: true`; without `--override` the helper refuses.
   - **`update --key <KEY>`** — the same work as an existing issue. The key must
     be in the configured project, not linked to another Draft task, and the
     issue must not be Done or in another sprint; otherwise the helper refuses.
     It records `update_existing` and `dedup_resolution_key`; a later writer
     performs the Jira update, never this skill.
   - **`cancel`** — a duplicate. The task is cancelled with reason `duplicate`
     and nothing is written to Jira.
3. **The first valid decision wins.** A later conflicting decision returns
   `ALREADY_DECIDED` with `details.winner`. Do not retry a different choice and
   do not edit the Draft or the dedup log by hand.
4. Relay the outcome to the developer without blame in a private DM. The
   manager decision is private; never post candidates, rationales, or the
   decision in a team channel.

There is no timeout that resolves to `new`. An unresolved task stays escalated,
is never written, and is not carried over.

## Envelopes to relay

- `ALREADY_DECIDED` — name the existing decision from `details.winner`; do not
  apply the new one.
- `DEDUP_UPDATE_INVALID` — the update target is unsafe or the hard-collision
  override is missing. Explain the reason and choose `new` (with `--override`
  when it is a hard collision) or `cancel`.
- `DEDUP_REQUIRED` — only a manager can clear this escalation; the developer
  cannot. Do not tell the developer to retry.
- `DEDUP_LOG_CORRUPT` — the dedup log failed its hash-chain check. Nothing was
  written; escalate the file to an operator and never repair it by hand.
- `UNAUTHORIZED` — the sender is not in `MM_ADMIN_USERS`; give one refusal.
- `FEATURE_DISABLED` — the task flow is off; no decision was recorded.
- `DRY_RUN` — describe the planned decision from `details.planned`; nothing was
  written.

## Rules

- **Never auto-approve or auto-merge.** Every dedup outcome is an explicit admin
  decision. Silence is not consent.
- **No team channel.** Dedup candidates and decisions are private between the
  manager and the developer.
- **No Jira call.** `dedup decide` records the handoff; the single writer in a
  later ticket performs any create, update, or attach.
- **Never hand-edit** a Draft, the dedup log, `team-mapping.yaml`, or the sprint
  registry.
