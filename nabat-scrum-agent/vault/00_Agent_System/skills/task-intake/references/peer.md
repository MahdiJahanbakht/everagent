# Peer requests

A **peer request** is a proposal from one person to another to own one unit of
work. It is not a Task: it lives in the creator's Draft under `requests`, it
adds nothing to the creator's planned hours, and it adds nothing to the
target's capacity until the target accepts. Never call `task add` with another
person's name to hand work over; that is refused. Use `request create`.

**Creating.** Any mapped person may target any other mapped, non-exempt person
with a developer entry for the same sprint. Self-targeting, an unknown target,
an exempt target, a Draft from another sprint, and a request after the sprint
end date are all refused; relay the code and the next action, never retry with
a guessed name. The content is validated exactly like a task: title, cause,
proposed solution, at least one acceptance criterion, and positive hours in
steps of 0.5. A missing field returns `TASK_INCOMPLETE` with
`details.missing_fields`; ask one field at a time and re-send `request create`.

**Dedup at creation.** `request create` searches Jira, the current-sprint
Drafts, and their requests. A pending request is itself a candidate, so a
second identical request returns `DEDUP_REQUIRED` with the candidates and
creates nothing. The creator must choose explicitly: re-run with `--dedup new`
to keep it, or `--dedup cancel` to abandon it. A hard collision stays
`DEDUP_REQUIRED`; do not decide it for the creator. Nothing unresolved is ever
sent. Every search and decision is appended to the sprint's dedup log.

**Delivery.** Inside the target's `preferred_dm_hours` the helper sends one
private DM with the title, cause, solution, criteria, hours, the target's
projected capacity (planned, capacity, utilization, gap), the deadline, the
three commands, and a `ref:` line. Outside that window the request records the
next window's `sent_at` and deadline and sends nothing yet; say when it is due.
The deadline is the close of the next working day's window after delivery,
skipping non-workdays, team holidays, and the target's declared full days off.
The creator never sees the target's capacity data, only the outcome.

**Target: accept, counter, decline.** Only the target may answer.
- `request accept` creates a new `<target>-T<n>` in the target's Draft with
  `origin: peer-assigned`, `peer_request_id`, the accepted content, and
  `state: ready`, then recomputes the target's capacity. It is idempotent by
  request id: a retry or a crash between the two Draft writes adopts the
  existing task and never duplicates it. Acceptance never implies overload
  consent; a gap is shown and needs the target's own `consent overload` later.
  If the target has an open review batch, the accepted task stays outside the
  batch and unfrozen.
- `request counter` is allowed once and changes hours and/or adds a scope note.
  The creator has one working day to `request accept-counter` (the task uses
  the countered fields) or `request withdraw`; a creator timeout cancels the
  request with `creator_no_response`.
- `request decline` is terminal and needs a catalogued `--reason-code`
  (`capacity`, `conflict`, `skills`, `scope_unclear`, `other`) plus an optional
  `--note`. A missing code returns `REQUEST_DECLINE_REASON_REQUIRED`; an unknown
  one returns `REQUEST_DECLINE_REASON_UNKNOWN` listing the accepted codes. The
  exact code and note are written only to the target's own Draft
  (`peer_declines[]`); the creator's Draft records only the coarse band
  (`capacity`/`conflict` → `not_now`, `skills`/`scope_unclear`/`other` →
  `wrong_ask`) and a one-working-day `contest_deadline` capped at sprint close.
  Never repeat the exact code or the note to the creator, to a team channel, or
  to anyone else; a decline written before the deploy reads as `unspecified`
  and is never re-rendered. The same content cannot be sent to that target
  again in the same sprint (`REQUEST_DECLINED_BEFORE`); a materially revised
  ask is a new request and is allowed.
- `request contest --reason "<why>"` reopens the declined request as a
  `declined`-sourced escalation, privately and only inside the window. The
  creator may contest, and so may any admin on the creator's behalf; the target
  has no standing and the target is never told. After the deadline it returns
  `REQUEST_CONTEST_WINDOW_CLOSED`; a request that is not a fresh banded decline
  returns `REQUEST_NOT_CONTESTABLE`. One contest only. The next sweep DMs every
  admin the request, the target's capacity snapshot, the exact code and note,
  and the deadline; there is no second mechanism.
- `request question` relays a question-only reply to the creator, privately and
  with the deadline unchanged. It is not an answer: the request stays
  `pending_target` (or `target_countered`) and still escalates if the deadline
  passes. Never treat a question as accept, counter, or decline, and never move
  the deadline yourself.

**Deadline and escalation.** The deadline is the close of the next working
day's window after delivery. The scheduler sends one target reminder at 09:00 on
the deadline day; at the first sweep at/after a missed deadline the request
becomes `escalated` and every admin is DMed privately with the request and the
target's capacity snapshot. Managers then override, extend once, or cancel in
`task-approval`; the target does not act on an escalated request. On an
override the task appears approved in the target's Draft with manager consent,
but overload consent is still the target's own decision. An escalation reached
by a contest (`escalation_source: declined`) is decided only by `request
override` in the `not_now` band or by `request uphold`; extending a decline is
refused with `REQUEST_NOT_EXTENDABLE_AFTER_DECLINE`.

**Withdraw and cancellation.** The creator may `request withdraw` while the
request is pending, countered, or escalated and no task exists. After
acceptance it returns `REQUEST_ALREADY_ACCEPTED`. A creator who opened a contest
may withdraw it the same way: the contest outcome becomes `withdrawn`, the
request returns to `target_declined`, and the decline stands. `request status`
reads one request and lazily cancels open ones when the sprint closed or
switched to Kanban, the target was exempted or removed, or a counter deadline
passed; it also refuses a Kanban sprint for every other peer command. A contest
still open at sprint close expires as `expired`, and the decline keeps its band.

**The refusal ledger.** Every decline — peer request or manager-assigned
`task decline` — is remembered once per person per sprint in
`01_Sprints/<Sprint>/planning/refusals.yaml`, keyed by the normalised content
(title, cause, solution, criteria, hours). Never re-send the same content to the
same person through the other door; change the content materially or choose
another person. A declined request is excluded from the dedup prompt, so a
revised ask raises no `DEDUP_REQUIRED` against it.

**Not in scope here.** Reminder delivery, escalation state changes, and the
manager override/extend/cancel/uphold decisions belong to the scheduler and
approval skills. Never invent those commands, and never send a reminder
yourself.
