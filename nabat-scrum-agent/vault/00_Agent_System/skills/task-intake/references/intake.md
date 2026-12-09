# The intake conversation

Entry points are a DM with `plan sprint`, `plan <sprint>`, `add task`, `add to
current sprint`, a reply to a reminder, or clear prose. `add task` always needs
one sprint name before the helper runs: when the sender names none, resolve it
against the registry (the next future sprint; "current" means the active sprint)
and ask once when that is ambiguous. A named sprint must match the registry;
when it does not, relay the candidate list and ask once. A Kanban sprint is
refused. When the registry is empty, a provisional Draft is allowed
(`sprint_registered: false`), and `submit` reports that registration is still
outstanding.

**One question at a time.** The helper owns the open question in the Draft's
`pending` block. The order is title → assignee (omitted for self intake) →
cause → proposed solution → acceptance criteria → hours. Never ask for a field
the helper did not name, never ask two questions, and never carry a question in
session memory: every turn starts with `pending show` (or the `pending` block in
any envelope) so a restart resumes the same question from disk.

**Confirmed and unconfirmed values.** A value the developer states is sent with
`--confirm`: the helper validates it and writes it to the task. A value you
inferred, or one the developer is still unsure about, is sent without
`--confirm`: it waits in `pending.proposal` and never becomes a task field. Then
say "این چیزی است که فهمیدم — تأیید یا اصلاح کنید", and confirm with
`pending answer --confirm` (no `--value` re-confirms the stored proposal).

**Rejections.** A rejected answer keeps every captured field and the question
stays open. Relay the helper's message shape and nothing more: what failed, the
accepted form, and the one next action. Do not retry the same value, and do not
rephrase the field into a different one.

**Parking.** After two invalid answers the helper parks the task: `pending` has
no action, the question is not asked again, and the task and proposal are kept.
Say plainly that the task is saved and that they can continue with `task edit`
when ready. Never nag.

**Expiry.** `pending.expires_at` is 24 hours after the ask. On the next answer
the helper re-asks once, without blame, and records it; a second expiry of the
same question is not re-asked in a loop. If `pending show` reports `expired:
true`, call `pending answer` once without `--value` (the resume turn), relay the
re-asked question in the same friendly voice, and do not scold.

**A reply that is not an answer.** If the sender asks for something else while a
question is open, treat the reply as a new instruction (for example `task
edit`, `task list`, or `cancel`), keep the pending question untouched, and
answer the new request first. Only call `pending answer` when the reply actually
answers the open field.

**Edit and cancel before review.** `task edit` changes one field by its schema
name: `title`, `assignee`, `cause`, `proposed_solution`,
`acceptance_criteria`, or `hours_needed`. Criteria sent to `--value` are split
on newlines or `;`. `task cancel` needs a reason. Both work while a task is
`drafting`, `ready`, or `needs_refinement`; a cancelled task cannot be edited. A
task inside an open review batch is frozen for the developer: the helper
returns `DRAFT_FROZEN` and records the requested change in `deferred`. Never
tell the sender it was applied.

**Submit.** `submit` validates the whole Draft, clears the open question,
records `intake.submitted`, and returns `ready` plus `outstanding` issues. It is
the readiness signal for the review gate: it never opens a review batch and
never sends a report. The review flow sends the manager report when the last
active developer is ready, or at the T-1 12:00 fallback. Relay the outstanding
issues and the next action; do not promise a manager decision or a Jira issue.

**Checkpoints.** The helper commits the vault (best effort) when a task becomes
ready, a task is cancelled, declarations are confirmed, and on `submit`. Never
run Git yourself; any checkpoint warning is plain information, because the
Draft on disk is authoritative and the next checkpoint retries.
