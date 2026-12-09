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
