# Envelopes to relay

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
- `TEAM_CHANNEL_UNAVAILABLE` — the team digest or a team announcement could not
  be posted because `MM_TEAM_CHANNEL` is missing or unreachable. The helper wrote
  a ledger row, DMed the admins the channel and the fix, and retried on the next
  run; it never substituted the management channel. Do not re-post team copy by
  hand.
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
- `REQUEST_NOT_EXTENDABLE_AFTER_DECLINE` — the request was declined, or the
  escalation was sourced from a decline. Extending a "no" is meaningless; a
  materially revised ask is a new request.
- `REQUEST_OVERRIDE_NOT_ALLOWED_FOR_REASON` — the target's decline band is
  `wrong_ask` (`details.reason_band`), so override is refused. Use
  `request uphold` or tell the creator to revise the ask.
- `REQUEST_NOT_CONTESTABLE` — no fresh, banded decline with an open window is
  waiting, or its one contest already has an outcome. Read `request status`.
- `REQUEST_CONTEST_WINDOW_CLOSED` — the one-working-day contest window passed;
  the decline is final and unappealable.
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
