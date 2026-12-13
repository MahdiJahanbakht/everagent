# After approval — edit and cancel a written task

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

**Close-time expiry.** `review expire` is scheduler-owned. After the sprint end date (from 00:05 the next day) it cancels every undecided batch task — primary, supplemental,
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
