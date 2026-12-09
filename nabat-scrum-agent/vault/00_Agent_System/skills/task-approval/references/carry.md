# Carry-over review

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
