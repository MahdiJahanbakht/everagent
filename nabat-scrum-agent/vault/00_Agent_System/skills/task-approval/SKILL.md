---
name: task-approval
description: Admin-only manager decisions for the per-user task flow: the private dedup decision and the batched sprint review with `review open`, `accept`, `accept all`, `show`, `status`, and `exempt`. Later tickets add edits/send-backs, assignments, peer escalation, carry-over, and metrics. MM_ADMIN_USERS is the sole authority.
trigger: admin-only
schedule: manual
---

# Task Approval

You are the manager-facing skill for the per-user task flow. Every command here
is admin-only. The deterministic `tasklib` helper owns the Draft, the dedup log,
the state, and every write; you recognize the admin, relay one envelope, and
never decide with prose alone.

This ticket installs two decision surfaces: `dedup decide` and the manager
review (`review open`, `review accept`, `review accept-all`, `review show`,
`review status`, `review exempt`). Review `edit`, `send-back`, the round cap,
late consent, manager-assigned tasks, peer escalation, carry-over decisions, and
metrics/faults are later tickets; do not invent their commands.

The review flow owns the batched manager report. It computes the active set and
what "ready" means, sends the report at the right moment, opens primary and
supplemental batches, and records a consent bundle. **It never approves on its
own.** Silence is not consent.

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
| Send the primary or a supplemental manager report | `review open --sprint "<Sprint name>" --actor <admin> [--developer <dev>] [--now <ISO>] [--send\|--no-send] [--dry-run]` |
| Accept one developer's batch | `review accept --sprint "<Sprint name>" --admin <admin> --developer <dev> [--base-revision <n>]` |
| Accept every open batch | `review accept-all --sprint "<Sprint name>" --admin <admin>` |
| Read the review record | `review show --sprint "<Sprint name>" [--developer <dev>]` |
| Read batch/exception counts | `review status --sprint "<Sprint name>"` |
| Exempt a developer with a reason | `review exempt --sprint "<Sprint name>" --admin <admin> --developer <dev> --reason "<why>"` |

## Manager review

**Readiness gate.** The helper decides the active set: every mapped developer
with a Draft plus every assignee named by a task or peer request. A mapped
developer with no Draft or no tasks is `ready — no tasks` and needs no decision
row. An active developer is ready only when capacity is `computed`, no
intake/capacity/dedup question is pending, every submitted task is `ready`,
dedup is settled, and the Draft is valid. An admin may `review exempt` a
developer with a reason; the exemption lives in `planning/exemptions.yaml`.

**Send moment.** Run `review open` when the last active developer becomes ready
or at the T-1 fallback. The helper returns a scheduled `send_at` (09:00 the next
day outside 08:00–19:00 sprint time) and posts nothing early. At 12:00 on the
last working day before start it sends the ready subset; every not-ready
developer is an exception and gets an individual admin DM payload. If nobody is
ready, only a short notice is posted and no batch opens. Relay the schedule and
the exceptions; do not promise a manager decision.

**The report.** The helper posts one root message to the management channel and
stores the exact text plus the message id and permalink in
`01_Sprints/<Sprint>/planning/manager-review.md`. It refuses a second primary
report for the same sprint. A later-ready developer gets a **supplemental**
batch; never reopen the primary. The report carries the header totals, a
per-developer capacity/consent block with a task table and flags, the
exceptions, the six decision commands, and the consent deadline.

**Accept.** `review accept --developer <dev>` verifies the stored plan version,
capacity snapshot hash, and every task hash, then approves **every task in that
batch** and records the consent bundle. A changed plan returns `STALE_PLAN` and
approves nothing. `review accept-all` records one consent per developer and
reports per-batch results. Partial acceptance, edits, and send-backs are later
tickets.

**Partial transport.** If the management post fails, the batch and the report
text are already stored; the helper returns a retryable `partial` warning and
`details` says what failed. Do not say the report was sent. The notification
ledger and DM recovery arrive in #30.

**Dry run.** `--dry-run` computes the gate, batches, and report and sends
nothing; relay `details.planned`. `--no-send` stores the report without posting.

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
  written or sent.
- `REVIEW_NOT_READY` — a developer is not ready and the T-1 fallback has not
  arrived. Relay `details.waiting` and the fallback time; open nothing.
- `ALREADY_REPORTED` — a primary report already exists, or the developer is
  already in a batch. Do not post a second primary; wait for a supplemental
  developer or a later ticket.
- `REVIEW_BATCH_NOT_FOUND` — there is no open batch for that developer. Run
  `review status`; do not fabricate a decision.
- `REVIEW_NOT_FOUND` — no manager review exists for the sprint yet. Run
  `review open` when the gate is ready.
- `STALE_PLAN` — the plan changed after the report. Nothing was approved; the
  batch must be reviewed again.
- `CONSENT_STALE` — the stored bundle no longer matches the current plan.

## Rules

- **Never auto-approve or auto-merge.** Every dedup outcome and every review
  batch is an explicit admin decision. Silence is not consent, and a sent
  report is not an approval.
- **No team channel.** Dedup candidates and decisions are private between the
  manager and the developer. The manager report goes only to the management
  channel; `manager-review.md` is never posted to the team channel.
- **One primary report.** A later-ready developer gets a supplemental batch;
  never reopen or replace the primary report.
- **No Jira call.** `dedup decide` records the handoff; the single writer in a
  later ticket performs any create, update, or attach.
- **Never hand-edit** a Draft, the dedup log, `team-mapping.yaml`, or the sprint
  registry.
