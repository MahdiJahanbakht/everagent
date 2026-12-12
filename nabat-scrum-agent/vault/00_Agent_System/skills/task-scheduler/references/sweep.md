# Job 3 — the reminder sweep

| Intent | Command |
|---|---|
| Run the scheduled sweep | `scheduler sweep` |
| Rehearse without sending or writing | `scheduler sweep --dry-run` |
| Sweep at a fixed clock (tests/ops) | `scheduler sweep --now 2026-12-02T09:00:00+03:30` |
| Read the ledger summary | `scheduler status` |

`--now` is an ISO date-time. Without it the helper uses the real clock in the
sprint timezone.

### The sweep is remind-only

The sweep sends, retries, adopts, and records. It never:

- approves, rejects, sends back, or cancels a plan or a task;
- records overload consent or any other developer consent;
- opens or closes a review batch, or writes a Jira issue;
- expires a task or edits a Draft field — its only Draft write is marking a
  missed peer deadline `escalated` with `escalated_at`;
- decides a dedup, peer, or carry question; escalation is not a decision.

If the sweep reports a failed send, it is retryable: the next cron run retries
it. Report the failure to an operator; never retry by hand from a DM, and never
"help" a developer by approving on their behalf.

### Catalogue

- **Intake reminders** at 09:00 on T-2, T-1, and day 1. T-2 and T-1 are working
  days before the sprint start, so a Saturday start with a Sat–Wed workweek
  reminds on Tuesday, Wednesday, and Saturday. Team holidays are skipped, not
  reminded.
- **Pending expiry re-ask** when the Draft's one open question expired.
- **Awaiting-consent nudges** to admins at 00:05 and 09:00 while a review batch
  is open. The 00:05 nudge is the only message allowed outside a preferred
  window.
- **Day-2 escalation** at 09:00 on the second sprint day: one private DM to each
  admin separating "no submission" from "awaiting consent".
- **Provisional-sprint nudge** to admins while Drafts target a sprint that is not
  in the registry.
- **Carry-over open** at 09:00 on the second-to-last working day inside the
  closing sprint's `[start, end)`: one private DM per developer listing their
  unfinished written tasks. Opening the review is `carry open` in
  `task-approval`; this sweep only delivers the reminder.
- **Carry reply reminder** at 09:00 on the last working day, to each developer
  who still has an unclarified task.
- **Carry decision-open** at 09:00 on the last working day, to admins, naming
  the proposals and the still-unclarified tasks.
- **Peer target deadline** at 09:00 on the request's deadline day, to the
  target, only while the request is still `pending_target`. It names the work,
  the hours, the deadline, and accept / counter / decline; a question does not
  move the deadline.
- **Peer creator counter deadline** at 09:00 on the creator's counter reply
  deadline day, only while the request is `target_countered`: accept the
  counter or withdraw.
- **Peer escalation** at the first sweep at/after a missed target deadline: the
  request becomes `escalated` (recording `escalated_at`) and every admin gets
  one private DM with the request and the target's current capacity snapshot.
  It is not a decision; the admin chooses override, extend once, or cancel in
  `task-approval`. A closed sprint is not escalated.
- **Contested decline** at the first sweep after a contest: the request is
  already `escalated` with `escalation_source: declined`, and every admin gets
  one private DM with the request, the target's capacity snapshot, the exact
  decline code and note (read from the target's own Draft), and the contest
  deadline. The target is never told; nothing reaches a team channel. The
  manager replies with `request override` (only in the `not_now` band) or
  `request uphold`; `request extend` is refused.
- **Contest expiry at close** as part of the close tick: a contest still open at
  sprint close becomes `contest.outcome: expired` and the request returns to
  `target_declined`; the creator is told and the decline keeps its band. The
  decline's reason code and note are never rewritten.

The carry-over kinds are named in the helper catalogue (`notify.CARRY_KINDS`);
the lifecycle tick that triggers them, and the carry decision, are later
tickets. Ad-hoc reminders are a later ticket too: the sweep must not invent a
kind, a decision, or a carry write.

### Ad-hoc consent expiry at close

An ad-hoc (mid-sprint) task that is still undecided at close is **not** written
and **not** carried. The close tick runs `review expire --sprint <name>`, which
cancels every undecided batch task with `consent_expired`, records the expiry,
and leaves `jira.pending_action` empty and `carry.apply_status: none`. Expiry is
not an approval and this skill never approves in its place. `review expire` is
declared in `task-approval`; the 00:05 tick that calls it is a later ticket, so
until it lands an operator runs the same command at close. `review expire` is
idempotent: a second run returns `expired: []` and writes nothing.

### Delivery rules the helper enforces

- **Window-first.** A reminder is delivered at the first sweep at/after its
  logical due time, inside `preferred_dm_hours`, on a working day. Non-working
  due dates roll to 09:00 the next working day.
- **Never late.** A reminder whose own deadline passed is recorded as
  `skipped: deadline_passed` and is not sent.
- **No backfill.** A missed reminder is not replayed on a later day.
- **One message per flow per recipient per sweep.** Due items of the same flow
  are consolidated.
- **One global job.** No per-user jobs and no team channel. Every reminder is a
  private DM.

### The ledger

`01_Sprints/<Sprint>/planning/notifications.yaml` is append-only, keyed
`<sprint>:<recipient>:<kind>:<due-date>:<sequence>`. `sent` means the Mattermost
send returned a post id; a message id, channel id, and time are stored. `sending`
is written before the send. A `sending` entry older than ten minutes is
recovered: the helper searches the recipient's DM for the `ref:` footer and
adopts the existing post instead of sending a duplicate. If the ledger cannot be
written, nothing is sent.

The sweep runs under one global lock. If another sweep holds it, the helper
exits without sending and waits for the next cron run; that is normal, not an
error to escalate.
