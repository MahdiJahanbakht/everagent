---
name: task-approval
description: Admin-only manager decisions for the per-user task flow: the admin-only feature switch (`feature show`, `feature guard`, `feature mode`), the private dedup decision, the batched sprint review with `review open` (`--kind adhoc` for mid-sprint work), `accept`, `accept all`, `edit`, `send-back`, `cancel-task`, `expire`, `show`, `status`, and `exempt`, the peer escalation decision with `request override`, `request extend`, and `request cancel`, the carry-over review with `carry open`, `carry propose`, `carry status`, per-task `carry decide`, `carry apply`, and the scheduler-owned `carry import`, plus the post-approval `tasks post-approve` edit and `tasks cancel` through the same single writer, and the manager-only `faults pending`, `faults decide`, and `faults correct` consent surface. MM_ADMIN_USERS is the sole authority.
trigger: admin-only
schedule: manual
---

# Task Approval

You are the manager-facing skill for the per-user task flow. Every command here
is admin-only except the scheduler-owned `review expire`. The deterministic
`tasklib` helper owns the Draft, the dedup log, the state, and every write; you
recognize the admin, relay one envelope, and never decide with prose alone.

This skill owns the dedup decision, the batched manager review (including the
ad-hoc review for work added during an active sprint, opened with `review open
--kind adhoc` and decided through the same `accept` surface), the peer
escalation decision (`request override`, `request extend`, `request cancel`),
the whole carry-over flow (`carry open`, `carry collect` for the developer,
`carry propose`, `carry status`, `carry decide`, `carry apply`), and the
scheduler-owned `carry import` that lands the carried tasks in the successor
Draft. The private metrics surface (`metrics user`, `metrics sprint`,
`metrics team`, `metrics daily`) and the fault lifecycle (`faults pending`,
`faults decide`, `faults correct`) are manager-only; never invent a counter, a
proposal, or a decision.

The review flow owns the batched manager report. It computes the active set and
what "ready" means, sends the report at the right moment, opens primary,
supplemental, and ad-hoc batches, and records a consent bundle. **It never
approves on its own.** Silence is not consent.

## Step 0 — admin guard (always first)

Resolve the sender from the gateway, never from a guess. Hermes exports the
authenticated sender of the current chat turn as `HERMES_SESSION_USER_NAME`;
strip one leading `@` and use it as `--actor`/`--admin`:

```bash
ACTOR="${HERMES_SESSION_USER_NAME#@}"
```

Re-run this guard on every message, including while a batch is open. A previous
turn's identity, `config.yaml`, `MM_ADMIN_USERS` order, and
`team-mapping.yaml` are never evidence of who is speaking. An empty
`HERMES_SESSION_USER_NAME` means a scheduled/service run, not a manager.

**`MM_ADMIN_USERS` is the sole authority.** A `role: admin` field in
`team-mapping.yaml` is descriptive and grants nothing.

- **Listed in `MM_ADMIN_USERS`** — continue. A manager decision is private and
  is delivered by DM; never post it in a team channel.
- **Anyone else** — reply once: "این اقدام فقط توسط ادمین انجام می شود؛ از یک
  ادمین بخواهید درباره اش تصمیم بگیرد." Then stop. Do not run `dedup decide`, do not read another
  developer's Draft, and do not reveal candidate details.

The helper re-checks `MM_ADMIN_USERS` under the lock and refuses an `--actor`
that differs from `HERMES_SESSION_USER_NAME` (`UNAUTHORIZED`,
`details.reason: actor_mismatch`). Your guard is the user experience, not the
enforcement. Self-decision exclusion and the two-admin deadlock are enforced for
peer decisions now; the review and carry flows add their own checks in later
tickets.

## Commands

Helper: `python3 /workspace/vault/00_Agent_System/skills/task-approval/helper.py`

Always pass `--vault /workspace/vault` unless the container provides
`VAULT_PATH`. Read the one JSON envelope on stdout; logs stay on stderr.

| Intent | Command |
|---|---|
| Read the feature switch and where it came from | `feature show --vault /workspace/vault` |
| Read which path owns one sprint | `feature guard --sprint "<Sprint name or number>" --vault /workspace/vault` |
| Change the feature switch (admin, audited) | `feature mode --mode <off\|dry_run\|live> --actor <admin> [--cutover-sprint-number <N>] [--reason "<why>"] [--dry-run]` |
| Read one task's dedup state and history | `dedup show --sprint "<Sprint name>" --developer <developer> --task-id <id> --actor <admin>` |
| Decide an escalated or candidate task | `dedup decide --sprint "<Sprint name>" --admin <admin> --task-id <id> --choice <new\|update\|cancel> [--key <KEY>] [--override] [--rationale "<why>"]` |
| Send the primary or a supplemental manager report | `review open --sprint "<Sprint name>" --actor <admin> [--developer <dev>] [--now <ISO>] [--send\|--no-send] [--dry-run]` |
| Open one developer's ad-hoc (mid-sprint) review | `review open --kind adhoc --sprint "<Sprint name>" --developer <dev> --actor <admin> [--now <ISO>] [--send\|--no-send]` |
| Accept one developer's batch | `review accept --sprint "<Sprint name>" --admin <admin> --developer <dev> [--now <ISO>] [--base-revision <n>]` |
| Accept every open batch | `review accept-all --sprint "<Sprint name>" --admin <admin>` |
| Edit one task's content in the open batch | `review edit --sprint "<Sprint name>" --admin <admin> --task-id <id> --field <title\|cause\|proposed_solution\|acceptance_criteria\|hours_needed> --value "<new>"` |
| Send a whole batch back for refinement | `review send-back --sprint "<Sprint name>" --admin <admin> --developer <dev> --note "<what to fix>"` |
| Withdraw one task from the open batch | `review cancel-task --sprint "<Sprint name>" --admin <admin> --task-id <id> --reason "<why>"` |
| Edit a written task after approval | `tasks post-approve --sprint "<Sprint name>" --admin <admin> --task-id <id> --field <title\|cause\|proposed_solution\|acceptance_criteria\|hours_needed> --value "<new>"` |
| Cancel a written task after approval | `tasks cancel --sprint "<Sprint name>" --admin <admin> --task-id <id> --reason "<why>"` |
| Read the review record | `review show --sprint "<Sprint name>" [--developer <dev>]` |
| Read batch/exception counts | `review status --sprint "<Sprint name>"` |
| Exempt a developer with a reason | `review exempt --sprint "<Sprint name>" --admin <admin> --developer <dev> --reason "<why>"` |
| Expire undecided batches at close (scheduler) | `review expire --sprint "<Sprint name>" [--now <ISO>] [--dry-run]` |
| Override a missed peer deadline | `request override --sprint "<Sprint name>" --admin <admin> --request-id <creator-Rn> --reason "<why>" [--base-revision <n>] [--dry-run]` |
| Assign work directly to a developer | `task assign --sprint "<Sprint name>" --admin <admin> --assignee <dev> --title "<title>" --cause "<why>" --proposed-solution "<how>" --criterion "<one criterion>" [--criterion "..."] --hours <n> [--now <ISO>] [--dry-run]` |
| Extend a missed peer deadline once | `request extend --sprint "<Sprint name>" --admin <admin> --request-id <creator-Rn> [--dry-run]` |
| Cancel an escalated peer request | `request cancel --sprint "<Sprint name>" --admin <admin> --request-id <creator-Rn> --reason "<why>" [--dry-run]` |
| Open the closing sprint's carry-over review | `carry open --sprint "<Sprint name>" [--now <ISO>] [--send\|--no-send]` |
| Supply a proposal for an absent developer | `carry propose --sprint "<Sprint name>" --admin <admin> --developer <dev> --task-id <id> --kind <valid\|reduced\|extend\|blocked\|scope_changed> [--hours <n>] [--note "<reason>"]` |
| Read the carry-over review | `carry status --sprint "<Sprint name>" [--now <ISO>]` |
| Decide one task's carry-over estimate | `carry decide --sprint "<Sprint name>" --admin <admin> --task-id <id> --decision <approve\|modify\|reject\|cancel> [--hours <n>] [--reason "<why>"] [--base-revision <proposal_version>]` |
| Apply approved estimates to Jira | `carry apply --sprint "<Sprint name>" --actor <admin> [--task-id <id>] [--now <ISO>] [--dry-run]` |
| Import carried tasks into the successor | `carry import --sprint "<Sprint name>" [--successor <name-or-number>] [--actor <admin>] [--now <ISO>] [--dry-run]` |
| Read one developer's metrics (admin) | `metrics show --user <username> --actor <admin> [--sprint "<Sprint name>" \| --last <n>] [--json]` |
| Read one developer's metrics (admin, alias) | `metrics user --user <username> --actor <admin> [--sprint "<Sprint name>" \| --last <n>] [--json]` |
| Read one sprint's team counters (admin) | `metrics sprint --actor <admin> [--sprint "<Sprint name>"]` |
| Read team totals and developer rows (admin) | `metrics team --actor <admin> [--sprint "<Sprint name>"]` |
| Render the daily process-metrics section (admin) | `metrics daily --actor <admin> [--sprint "<Sprint name>"] [--now <ISO>]` |
| List open fault proposals (admin) | `faults pending --actor <admin> [--now <ISO>]` |
| Record or dismiss a fault proposal (admin) | `faults decide --proposal <id> --decision <record\|dismiss> --actor <admin> [--severity <low\|medium\|high>] [--reason-code <code>] [--now <ISO>] [--dry-run]` |
| Correct or retract a recorded fault (admin) | `faults correct --proposal <id> --actor <admin> [--severity <low\|medium\|high> \| --retract] [--reason-code <code>] [--now <ISO>] [--dry-run]` |
| Read every task's write state (admin) | `tasks show --sprint "<Sprint name>" --actor <admin>` |
| Prune old metrics events (admin or scheduler) | `metrics prune --actor <scheduler\|admin> [--apply] [--now <ISO>]` |

## Feature switch

The switch is `01_Sprints/.task-feature.yaml` with `mode: off | dry_run | live`.
It is **fail-closed**: a missing, unreadable, or unknown value reads as `off`,
and every mutating task command then returns `FEATURE_DISABLED` before writing
anything. A fresh deploy is `off` on purpose; that is the inert Stage 0 of the
rollout.

**Two fields, two meanings.** `mode` gates every sprint. `cutover_sprint_number`
names the first sprint number the new task flow owns: a sprint at or above the
cutover belongs to the task flow; below it, the legacy `sprint-kickoff` path
keeps the sprint. The comparison is by the sprint's registry `number`, not its
name. `live` requires a cutover number.

**Ownership decides the Jira write, not only the label.** A sprint below the
cutover is skipped by `tasks write` and by the lifecycle tick with
`below_cutover`, so its approved tasks never reach Jira. That means `live` with
a cutover **above** the active sprint opens intake but leaves that sprint's work
unwritten: tasks can be added and accepted and still not produce an issue. If
the active sprint must work end-to-end, set the cutover to that sprint's number
and record the reason. `dry_run` executes both paths' checks but writes nothing.

**Only this command writes the switch.** Never create or edit
`.task-feature.yaml` by hand, with `echo`, or with a redirect: a hand-written
file skips the actor, reason, and history, and a bare `mode: live` without a
cutover makes the new flow claim every sprint, including completed ones. The
file is runtime-only and uncommitted (D16): it is not restored with
`git checkout`; re-run `feature mode` (or restore a backup) instead. Restarting
a container keeps it because the vault is a volume; a fresh vault clone brings
it back as `off`.

**Relaying a refusal.** When a developer is refused with `FEATURE_DISABLED`,
say the flow is not enabled and nothing was written. If the sender is an admin,
name this exact command and the cutover decision, and ask them to run it or
authorize you to run it. Do not offer shell commands that write the file.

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
reports per-batch results. If an edit left the batch paused for overload, accept
returns `OVERLOAD_CONSENT_REQUIRED` until the developer consents to the new plan
version or the hours drop within capacity.

**Edit.** `review edit` changes only content fields: `title`, `cause`,
`proposed_solution`, `acceptance_criteria`, `hours_needed`. Identity and
cross-draft fields (`id`, `assignee`, `creator`, `origin`, `phase`,
`peer_request_id`, `carry`, `jira`) are rejected with `FIELD_NOT_EDITABLE`;
reassignment is a cancel plus a new manager-assigned task. The helper takes the
draft lock, validates the open batch, applies the value, bumps the revision,
recomputes planned hours and (on an hours change) the capacity snapshot,
re-hashes the plan version, and audits `role: manager`. It returns
`data.diff` (field, from, to, plan version before/after) and
`data.developer_message` for the developer DM. **The developer does not
re-approve**: the manager's edit becomes the plan accept will verify. Relay the
diff and the `data.amendment` text into the report thread; the objection path is
a developer DM, not a second consent. If the edited hours create or preserve an
overload without a consent bound to the **new** plan version, the batch pauses
in `overload_consent_required` and accept is refused until the developer
consents or hours are reduced.

**Send-back.** `review send-back` is whole-batch: every task in the open batch
moves to `needs_refinement` with `manager_consent: sent_back`, the note and the
retained round are recorded, and `data.developer_message` carries the note and
round for the developer DM. The helper does not decide for the developer.
Refinement returns the task to `drafting`/`ready`; the next `review open` for
that developer opens the next numbered round.

**Refinement cap.** `review.refinement_rounds` is separate from `review.round`.
A send-back consumes one **refinement** (three per developer per sprint); an
ad-hoc approval moves the consent round and consumes none. The first three
send-backs are allowed. A **fourth** send-back is applied as the escalation and
returns `REFINEMENT_CAP_REACHED`: it sets `review.escalated` with
`escalation_reason: round_cap`, leaves the tasks in `needs_refinement`, records
a `round_cap` exception, and keeps the batch open for the admin's final
accept/edit/cancel. A later `review open` for that developer returns
`ROUND_CAP_REACHED`; do not retry it. Accept the escalated batch, edit it, or
cancel its tasks.

**Ad-hoc review.** Work added during an active sprint does not bypass consent.
`adhoc request` (developer) creates the task, or the manager opens the batch with
`review open --kind adhoc --developer <dev>`. The batch is per developer with
`kind: adhoc` and its own plan version, capacity snapshot hash, and task hashes;
it covers only those tasks, so a later ad-hoc task never invalidates an earlier
consent. The ad-hoc report goes to the management channel; the decision surface
is the same `accept`, `edit`, `send-back`, and `cancel-task`. If the Draft's
capacity is stale (for example after a mid-sprint edit), the gate returns
`STALE_CAPACITY`; ask the developer to run `capacity compute` and open the batch
again.

**Immediate write.** `review accept` of an ad-hoc batch records the consent and
then, in the same run, calls the one Jira writer for each accepted task when the
sprint is active and its Jira sprint exists. `data.write` reports the per-task
result (`written`, `partial`, `gated`, …). When the sprint is not active, has no
Jira sprint id, or is migrating, nothing is written: the consent stands, the
task keeps its gate reason, and the scheduler's `tasks write` writes it later.
There is no second write path.

**Cancel a task.** `review cancel-task` withdraws one task from the open batch:
the task becomes `cancelled`, planned hours and the plan version are recomputed,
the id leaves `review.open_batch`, and the manager reason is audited. If the
batch empties it closes with decision `cancelled`. This is the manager path; a
developer still cannot edit or cancel a frozen task.

## After approval — edit and cancel a written task

These two commands apply **after** the manager consent and the Jira write. They
are admin-only and use the same deterministic writer as `tasks write`; they never
open a second write path. The helper sets `jira.pending_action` and performs the
Jira call immediately.

**Post-approval edit.** `tasks post-approve` changes only the **summary** and the
**managed description block** (cause, solution, acceptance criteria, estimate,
remaining). It never changes the reporter, issue type, status, project, sprint,
or assignee. Reassignment is not an edit: cancel the task and create a new
manager-assigned task. A Done target or a missing target is `blocked`
(`update_target_done` or `update_target_missing`) and **nothing is created or
reopened**. The command returns the writer's per-task `result` and notification
payloads; relay the split and do not promise success for a blocked task.

**Post-approval cancellation.** `tasks cancel` cancels a written (or partial)
task. With a Jira key it reads the transitions and prefers
`jira.cancel_status`; otherwise it uses one Done-category transition named
`Won't Do`, `Won't Fix`, `Cancelled`, `Canceled`, or `Rejected`; otherwise it
adds exactly one `Nabat-Cancel: <reason>` comment and leaves the status alone.
Without a key the cancel is **vault-only** and makes no Jira call. It is
idempotent, never deletes an issue, and a `partial` issue is cancelled rather
than attached. `review cancel-task` remains the pre-approval withdrawal path.

`tasks write` also processes a queued `pending_action: update|cancel` on its
next run, so a crash between the manager command and the Jira call is recovered
without a second edit or cancel.

**Late consent.** `review accept` after 00:05 on the sprint start date records
`late_consent: true` with `consent_at` and `sprint_started_at`; the decision
still applies. The write trigger that consumes the flag belongs to the writer
ticket, not this skill. Before the start, the same decision is not late.

**Close-time expiry.** `review expire` is scheduler-owned. At or after the
sprint end date it cancels every undecided batch task — primary, supplemental,
or ad-hoc — with `consent_expired`, closes the batch as `expired`, audits the
expiry, writes no Jira task, and carries nothing. An undecided ad-hoc task is
never written at close and never carried. It is idempotent: a second run
returns `expired: []` and writes nothing. Never call it early; before close it
reports `skipped: before_close`.

**First decision wins.** Every mutation checks the open batch and the plan
version first. A decision against a changed plan returns `STALE_PLAN`; a second
decision on a decided batch returns `ALREADY_DECIDED` with `details.winner`.
`--dry-run` returns `DRY_RUN` and writes or sends nothing.

**Partial transport.** If the management post fails, the batch and the report
text are already stored; the helper returns a retryable `partial` warning and
`details` says what failed. Do not say the report was sent. The notification
ledger and DM recovery arrive in #30.

**Dry run.** `--dry-run` computes the gate, batches, and report and sends
nothing; relay `details.planned`. `--no-send` stores the report without posting.

## Peer escalation decisions

**When.** At the first reminder sweep at/after a peer request's deadline with no
target response, the scheduler records `state: escalated` and `escalated_at`,
and DMs every admin the request summary and the target's current capacity
snapshot. That DM is private; never post it to the team channel. A
question-only reply from the target is relayed to the creator and does not move
the deadline, so the request still escalates.

**Only an escalated request is decidable.** `request override`, `request
extend`, and `request cancel` all refuse any other state with
`REQUEST_NOT_ESCALATED` before the deadline and `ALREADY_DECIDED` after a
terminal outcome (accepted, overridden, declined, cancelled, or expired).
**First valid action wins.** A later action returns `ALREADY_DECIDED` with the
current state; never retry a different decision.

**Override.** `request override` creates a new `<target>-T<n>` in the target's
Draft **without acceptance**: `origin: peer-assigned`, `peer_override: true`,
`override_by/at/reason`, `manager_consent: approved`,
`consent_source: peer_override`, and `state: approved`. The request becomes
`overridden` with the task id and the reason. The target gets one private DM
with the content, the capacity impact, and the reason. **Overload consent is
still required:** if the task pushes the target over capacity without a consent
bound to the current plan version, the task stays approved but is gated on
`overload_consent_required` (`jira.write_status: gated`), and the DM says so.
The target's refusal is silence; a manager reduces the hours
(`task edit --field hours_needed`) or cancels (`task cancel`) the task. An
override never records overload consent for the target.

**Extend.** `request extend` moves the deadline to the close of the next working
day (skipping non-workdays, team holidays, and the target's declared full days
off), sets `extended: true`, and returns the request to `pending_target`. It is
allowed exactly once: a second attempt returns `REQUEST_ALREADY_EXTENDED`. The
sweep schedules a fresh 09:00 reminder on the new deadline day. If the new
deadline is missed too, the request escalates again and may be overridden or
cancelled, but not extended again.

**Cancel.** `request cancel` closes the request with
`cancellation_reason: manager_cancelled` and the manager's reason in `note`. No
task is created.

**Declines and other terminal states.** A declined request cannot be
overridden; `request override` returns `ALREADY_DECIDED` and the manager creates
a manager-assigned task through `task add` instead. An accepted, written,
expired, or cancelled request is likewise refused; a manager cannot revive it.

**Self-decision exclusion.** The decider is re-checked against the creator and
the target. An admin who is the creator or target is excluded when another admin
exists (`SELF_DECISION_EXCLUDED`); if they are the only admin, the helper
returns `ADMIN_DEADLOCK`, leaves the request escalated, and approves nothing
automatically. Never work around the deadlock by editing a Draft or
`MM_ADMIN_USERS`.

**Relay.** Report the winning action, the target task id and state, the gate (if
any), and the next reminder. Never post the capacity, the reason, or the
decision to a team channel; the target and admins are private audiences.


## Manager-assigned tasks

**Creating.** `task assign` is how a manager creates work for someone without a
peer negotiation. It is admin-only; the assignee must be a mapped developer
with a developer entry. Supply the whole task: title, cause, proposed solution,
at least one acceptance criterion, and hours. Incomplete content is
`TASK_INCOMPLETE`; invalid content keeps its normal field code (`INVALID_TITLE`,
`INVALID_HOURS`, ...). The helper creates `<assignee>-T<n>` in the assignee's
Draft with `origin: manager-assigned`, `state: drafting`,
`manager_consent: pending`, `self_consented: true`, `consent_source:
self_consent`, and `assignee_confirmation.state: pending`, then recomputes that
Draft's capacity snapshot.

**The assignee is asked, never forced.** One DM (inside the assignee's
`preferred_dm_hours`) carries the content, hours, projected capacity, and the
three commands: `task confirm`, `task request-change --note`, and `task decline
--reason`. The manager gets a short creation notice. Do not claim the task is
approved or written: nothing reaches Jira before the assignee confirms.

**Self-assignment.** When the assigning admin is the assignee, no confirmation
DM is sent: creation is the confirmation. The task is created `approved` with
the same self-consent and writes immediately when the sprint is active and has
a Jira sprint.

**Who may act.** Only the named assignee may confirm, request a change, or
decline. An admin who is not the assignee gets `UNAUTHORIZED` with
`details.reason: not_the_assignee`. Before confirmation only the creating admin
may edit the content (`task edit`); any other admin gets `UNAUTHORIZED` with
`details.reason: not_assigning_admin`, and the assignee is pointed at
`task request-change`. Never edit the Draft or confirm on the assignee's behalf.

**Confirmation.** `task confirm` validates the content, sets
`assignee_confirmation.state: confirmed`, completes the manager's self-consent
(`manager_consent: approved`, `consent_source: self_consent`), stores the
material hash, and moves the task to `approved`. When the sprint is active and
has a Jira sprint, the helper calls the one writer immediately; otherwise the
approval stands and the next `tasks write` picks it up. **Overload consent is
still required:** if the plan is over capacity without consent bound to the
current plan version, the task stays `approved` but `jira.write_status: gated`
with `gate_reason: overload_consent_required`; the `consent overload` command
from `task-intake` (or fewer hours) clears it. Confirmation never records
overload consent for the assignee.

**Request change.** `task request-change --note "<what should change>"` records
the proposal on the task, sets `assignee_confirmation.state: change_requested`,
keeps the task `drafting`, audits every cycle, and notifies the manager. There
is no refinement cap on this path; the manager corrects the content and the
assignee confirms again. Do not reopen a review batch or re-run `task assign`.

**Decline.** `task decline --reason "<why>"` is terminal: the task becomes
`cancelled` with `assignee_confirmation.state: declined`, and the audit records
`assignee_declined: <reason>`. The manager is notified privately. The same
content cannot be created again for that assignee in that sprint;
`task assign` returns `ASSIGNMENT_DECLINED` with the declined task id. Offer
different content or a different assignee. A decline is not overridable and is
never shown in a team channel.

## Carry-over review

**Opening.** `carry open` opens the **closing** sprint's review at 09:00 sprint
time on the second-to-last working day inside `[start, end)`. The reply deadline
is 17:00 on the last working day and the decision deadline is the 00:05 end-date
tick; only team holidays move the schedule. A sprint with one working day opens
and closes the reply on that same day; a zero-working-day sprint records
`zero_workdays` and opens nothing. Calling `carry open` again is idempotent: it
never reopens, never resends, and only refreshes the unclarified list. Before the
scheduled moment it reports `status: scheduled` and writes nothing.

**Candidates.** The helper queries the closing sprint's Jira issues with
`statusCategory != Done` (by `jira_sprint_id`, else the exact sprint name),
paged at 50, and joins each issue to the closing sprint's Drafts by
`jira.key`. Only **written, non-cancelled** vault tasks become candidates; a
never-written or cancelled task is excluded. An issue with no vault task is
`needs_vault_link`; a written task whose assignee is not mapped is
`needs_assignee`; an issue already Done at the open is `closed`. None of the
unmatched items counts in capacity or gets a proposal until an admin links it.

**The report and the DMs.** The helper renders one management-channel report
with the candidate table, the unmatched items, the deadline, and the statement
that only a reduced or extended estimate needs approval. It stores the exact
text, its hash, and the post id/permalink in
`01_Sprints/<Closing_Sprint>/planning/carry-over-review.md`. It sends **one**
clarification DM per developer, sorted by task id, with the task id, Jira key,
title, original estimate, last known remaining, Jira status category, and the
accepted reply form. Never post any of this to a team channel; the developer DM
is private and the report is admin-only.

**Admin-supplied proposals.** When a developer is absent, `carry propose`
records a proposal with `source: admin` and `supplied_by: <admin>`, audited as
`carry.proposal_supplied`. It uses the same direction rules as a developer reply
(`reduced` below, `extend` above the last known remaining; `blocked` and
`scope_changed` need `--note`; `valid` changes nothing). It still needs a
**different** admin's decision; the decision itself belongs to the next ticket.

**Status.** `carry status` is read-only. It returns the candidates, proposals,
unmatched items, report ids, the open/reply/decision deadlines, and the task ids
still unclarified. After the reply deadline, a task with no proposal is
unclarified: the last known remaining is kept and no Draft or Jira write is
made. Silence never means done, blocked, or changed.

**Decisions.** `carry decide` is per task: `approve` accepts the proposed
remaining, `modify --hours <n>` replaces it, `reject` keeps the last known
remaining and writes nothing, and `cancel` uses the post-approval cancellation
path (a `Nabat-Cancel:` transition or comment, never an estimate edit). The
first valid decision wins: a later decision returns `ALREADY_DECIDED` with
`details.winner`. A `--base-revision` that no longer matches the proposal
returns `STALE_PROPOSAL`; re-read with `carry status` and decide the current
version. `blocked` and `scope_changed` are reports, not estimate edits:
`approve`/`modify` return `CARRY_NOT_ESTIMATE`, while `cancel` is the way to
retire the work. An admin who is the task's assignee never decides their own
estimate change: with another admin present the command returns
`CARRY_SELF_DECISION`; if they are the only admin it returns `CARRY_DEADLOCK`
and reports the deadlock, never an approval.

**Jira apply.** `carry apply` re-reads each issue with `jira_get_issue` before
rewriting it. It updates only the managed description block: `Nabat-Estimate`
stays the immutable original, `Nabat-Remaining` becomes the approved remaining,
and `Nabat-Reviewed` records who decided and when. It adds exactly one comment
beginning `Nabat-Carry: <proposal_version>` with the old -> new hours and the
approver; a retry adopts an existing comment instead of adding a second. There
is no worklog, status transition, or sprint move. A closed, moved, deleted, or
marker-less issue is skipped with `data.skipped[].reason` and is never
recreated. A Jira success followed by a vault failure keeps the Jira value,
sets `vault_sync: pending`, and reports the split to the manager and the
developer only. `carry apply` is idempotent and retries a `failed` decision.

**Late and missed.** A decision after the 00:05 close tick is a **late carry
edit**: `data.late_carry_edit` is true, the proposal is flagged `late`, and the
change applies immediately to the issue now in the successor sprint. The
successor Draft task's `hours_needed` is updated, its capacity recomputed, and
`review.late_consent` / `consent_at` / `sprint_started_at` record the timing.
Never carry the task again and never duplicate it. Two working days after the
successor sprint starts, a still-undecided review is recorded
`carry.review_missed` with `decision: not_approved` and no estimate change; a
later decision returns `CARRY_CLOSED`.

**Import.** `carry import` creates each unfinished carried task in the
successor Draft with `origin: carried`, `phase: carryover`, `state: written`,
`manager_consent: approved`, `consent_source: previous_sprint`, the Jira key,
and `hours_needed` from the approved remaining (else the last known remaining).
It updates the successor overview row without duplicating it, recomputes
planned/capacity/utilization/gap, and never touches an open batch's plan
version, capacity snapshot hash, task hashes, or consent. A zero-capacity
successor with carried tasks still blocks its review. With no successor the
import is recorded `awaiting_next_sprint` and nothing is written. Running it
again skips an already-imported key.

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

## Manager metrics

`metrics user`, `metrics sprint`, `metrics team`, and `metrics daily` are the
admin-only manager surface. `metrics user` is the same read as `metrics show`.
The helper renders counters from the immutable sprint snapshot when it exists
and from the current log otherwise; it computes utilization and averages at
read time, so never add a ratio to a file. Read one developer's rows with
`metrics user`, the whole sprint with `metrics team`, and the daily report
section with `metrics daily` (team totals plus 48h movement and only the
rows whose signal crossed a threshold — no ranking).

The primary manager report carries the counter table and the admin-only
pending-proposals section. `faults pending` returns only open, unexpired
proposals with the proposal id, subject, type, severity, evidence count, and
deadline; a dismissed or expired proposal never appears there and an open
proposal never appears in the subject's `my metrics`. Never invent a proposal or
promise a pending fault. A non-manager gets `NOT_AUTHORIZED`, and a developer
asking for another user's record gets the same refusal; `my metrics` in
`task-intake` is the only self-view.

## Fault proposals and consent

A fault is a **repeated, developer-attributable pattern**, never a single missed
deadline, a blocked task, a scope change, an underestimate, a declined peer
request, leave, or any agent/operational failure. Those stay process signals or
system counters. Detection runs inside the existing 12:00 daily report through
`faults propose`; it is not a new cron.

The three types and their thresholds:

- `commitment_pattern` — at least two **consecutive** sprints with a written
  sprint-plan task that ended not Done, with no carry proposal and no accepted
  clarification. A manager-cancelled task, a never-written task, and a
  clarified-blocked task never contribute.
- `responsiveness_pattern` — at least two sprints with a required workflow DM
  unanswered after its escalation (intake day-2, carry grace, ad-hoc review).
  Notices and reminders that needed no reply are excluded.
- `peer_pattern` — at least two expired peer requests across at least two
  sprints. An explicit decline is a valid choice and never counts.

**Proposal.** `faults propose` appends one `proposed` history row to
`02_Daily_Reports/team-metrics/fault-proposals.yaml` with ids-only evidence,
sets a deadline two working days after delivery, and sends one private DM to
**every admin except the subject**. The DM respects `preferred_dm_hours`. The
ledger is manager-only, append-only at the history level, and never pruned.
There is one open proposal per subject and type. If the subject is the only
admin, the proposal expires undecided; there is no self-decision and no
auto-record.

**Decision.** `faults decide --proposal <id> --decision record|dismiss` is
admin-only and first-wins. Severity defaults to `low` at the threshold, `medium`
at three consecutive sprints, and `high` at four or more; an admin may set it
explicitly on `record`.

- `record` writes `fault.recorded` to the developer's metrics log and sends one
  neutral DM with the type, severity, evidence summary, and the correction path.
- `dismiss` writes only the ledger (a reason code is one of `not_a_fault`,
  `insufficient_evidence`, `already_addressed`, `manager_discretion`), starts a
  two-sprint cooldown, and sends **no** developer DM. A dismissed type may be
  proposed again in the third sprint.
- Silence at the deadline or sprint close expires the proposal: nothing is
  recorded and the developer is not told.

**Correction and appeal.** `faults correct` appends `fault.corrected` with a new
severity or `fault.retracted` referencing `corrects_event_id`. History is never
deleted, the latest state wins when rendering, and a closed sprint snapshot is
untouched. A retraction excludes the fault from current and future counting but
leaves the historical snapshot and ledger rows intact.

**Privacy.** The ledger and every proposal DM are admin-only and DM-only.
`fault.proposed` and `fault.dismissed` never enter the developer's log; only
`fault.recorded`, `fault.corrected`, and `fault.retracted` do. Never post a
proposal, a decision, a fault type, a severity, or an evidence id to a team
channel. The subject must not receive a proposal DM, and an admin who is the
subject cannot decide or correct it.

**No team-channel output.** Metrics, counters, snapshots, fault proposals, and
exception rows are DM/management-only. Never post a log, a counter table, a
ranking, or a fault into a team channel; team channels receive no metrics at
all. The `metrics daily` text belongs inside the management report, not the
team channel.

A metrics append failure never invalidates a transition that already committed.
The scheduler's `metrics sync` replays the missing event from the audit; do not
ask an admin to retry the transition or edit the log.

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
- `UNAUTHORIZED` — the sender is not in `MM_ADMIN_USERS`, or the command named
  an actor that differs from `HERMES_SESSION_USER_NAME`
  (`details.reason: actor_mismatch`). Give one refusal; for a mismatch, re-run
  Step 0 and use the authenticated sender, never the mismatched name.
- `NOT_AUTHORIZED` — a manager metrics query, `metrics show`, or `metrics sync`
  was attempted by a non-admin/non-scheduler; give one refusal and do not retry.
- `SNAPSHOT_ALREADY_WRITTEN` — the sprint snapshot is immutable and already
  written by the close tick. Nothing changed; read it with `metrics team`.
- `FAULT_PROPOSAL_NOT_FOUND` — no proposal has that id. Run `faults pending`;
  do not invent one.
- `FAULT_PROPOSAL_EXPIRED` — the deadline passed or the sprint closed. Nothing
  was recorded and no developer DM was sent; do not retry.
- `FAULT_ALREADY_DECIDED` — another admin decided first. Relay the stored state;
  the first valid decision wins.
- `FAULT_SELF_DECISION` — the admin is the subject. Exclude them; another admin
  must decide, and if there is none the proposal expires.
- `FAULT_COOLDOWN` — the dismissed type is still inside its two-sprint cooldown.
  It may be proposed again in the third sprint.
- `FAULT_INVALID_SEVERITY` — use `low`, `medium`, or `high`; nothing was written.
- `FAULT_INVALID_REASON_CODE` — use `not_a_fault`, `insufficient_evidence`,
  `already_addressed`, or `manager_discretion`.
- `FAULT_CORRECTION_INVALID` — only a recorded or corrected fault can be
  corrected or retracted, and its recorded event must resolve in the log.
- `FAULT_LEDGER_INVALID` — the manager-only ledger is unreadable. Nothing was
  appended and the proposal DM was not sent; escalate to an operator.
- `PRUNE_RETENTION_INVALID` — the retention window is not a non-negative
  integer; no log was pruned.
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
- `STALE_PLAN` — the plan changed after the report. Nothing was approved or
  edited; the batch must be reviewed again.
- `FIELD_NOT_EDITABLE` — the field is identity or cross-draft state. Reassign by
  cancelling the task and creating a new manager-assigned task.
- `OVERLOAD_CONSENT_REQUIRED` — the batch is paused because the new plan version
  is over capacity without matching consent. Ask the developer to consent or
  reduce the hours.
- `ROUND_CAP_REACHED` — the developer is escalated at the refinement cap. Do not
  reopen; accept, edit, or cancel the escalated batch.
- `REFINEMENT_CAP_REACHED` — the fourth send-back *was* applied as the
  escalation. The tasks are in refinement and the batch needs your final accept,
  edit, or cancel; never try a fifth send-back.
- `ADHOC_NOT_OPEN` — the sprint is still inside the day-1 sprint-start window or
  is completed, so an ad-hoc review cannot open. Work before the deadline goes
  through `task add` and the normal review.
- `ALREADY_DECIDED` — name the winner from `details.winner`; never apply a second
  decision to the same batch.
- `REQUEST_NOT_ESCALATED` — the peer request has not missed its deadline yet, or
  it is still waiting on the target/counter. Do not override, extend, or cancel
  it before the sweep escalates it.
- `REQUEST_ALREADY_EXTENDED` — a peer deadline is extended exactly once. Decide
  override or cancel instead; never edit `deadline_at` by hand.
- `SELF_DECISION_EXCLUDED` — the admin is the creator or target of the peer
  request. Another admin must decide it; do not retry as the same person.
- `ADMIN_DEADLOCK` — the only admin is the creator or target. Leave the request
  escalated and tell management; never auto-approve or edit `MM_ADMIN_USERS`.
- `CONSENT_STALE` — the stored bundle no longer matches the current plan.
- `CARRY_NOT_FOUND` — no carry-over review exists for the closing sprint yet.
  Run `carry open` on the scheduled working day; do not create the file by hand.
- `CARRY_CLOSED` — the review is closed; a late change is a late carry edit in
  the next ticket, not a new proposal.
- `CARRY_AMBIGUOUS` — the reply names a task that is not a candidate, or the
  helper cannot attribute the line without guessing. Relay `details.errors` or
  `details.unknown_tasks`; nothing was recorded.
- `CARRY_REPLY_INVALID` — the reply form, hours, or direction is invalid, or the
  developer has no candidate. Relay `details.errors` and the accepted form.
- `CARRY_JIRA_UNAVAILABLE` — Jira could not be read. No candidate and no report
  was recorded; retry on the next run, do not invent candidates.
- `STALE_PROPOSAL` — the proposal changed after the admin read it. Re-read
  `carry status` and decide the current `proposal_version`; nothing changed.
- `CARRY_NOT_ESTIMATE` — a blocked or scope-changed proposal is report-only.
  Do not approve or modify it; cancel it if the work should not carry.
- `CARRY_SELF_DECISION` — the admin is the assignee. Ask another admin from
  `details.other_admins` to decide; do not route around the exclusion.
- `CARRY_DEADLOCK` — the assignee is the only admin. Report the deadlock to the
  management channel and add another admin; never auto-approve.

## Rules

- **Never auto-approve or auto-merge.** Every dedup outcome and every review
  batch is an explicit admin decision. Silence is not consent, and a sent
  report is not an approval.
- **No team channel.** Dedup candidates and decisions are private between the
  manager and the developer. The manager report goes only to the management
  channel; `manager-review.md` is never posted to the team channel.
- **One primary report.** A later-ready developer gets a supplemental batch;
  never reopen or replace the primary report.
- **An edit is the approval.** A content edit re-hashes the plan and the
  developer sees the diff; the developer does not re-approve, but an objection
  is forwarded. An edit-introduced overload waits for fresh consent.
- **Three refinements, then escalate.** Never reopen a developer after the
  fourth send-back; the batch needs a final admin accept, edit, or cancel. An
  ad-hoc approval moves the consent round and consumes no refinement.
- **Ad-hoc work writes on consent, through the same writer.** `review accept`
  of an ad-hoc batch invokes the one writer immediately when the sprint is
  active; otherwise the consent stands and the scheduler writes it later. An
  undecided ad-hoc task expires at close with no write and no carry.
- **One write path.** `dedup decide` and `review accept` record the handoff; the
  single writer performs any create or update. `tasks post-approve` and
  `tasks cancel` call that same writer; never call Jira directly.
- **Never hand-edit** a Draft, the dedup log, `team-mapping.yaml`, or the sprint
  registry.
