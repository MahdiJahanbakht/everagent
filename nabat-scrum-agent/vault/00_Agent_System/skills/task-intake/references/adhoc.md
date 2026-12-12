# Mid-sprint (ad-hoc) work

A task first created after the sprint is active belongs on the ad-hoc path: the
helper classifies it `phase: mid-sprint` and, when the developer authored it,
`origin: ad-hoc`. The boundary is **23:59:59 on the sprint's first day**; work
created at that second is still sprint-start work. An existing sprint-start task
is never reclassified later, even when the review opens after the sprint starts.

**Use `adhoc request`, not `task add`.** Once the sprint is active (or its first
day has ended), an `add task` / `add to current sprint` DM is an ad-hoc request.
`adhoc request` validates the whole content in one call — title, cause, proposed
solution, at least one acceptance criterion, and positive hours in steps of 0.5
— creates the task `ready`, refreshes the capacity snapshot, and opens the
proposal's own review batch. There is no drafting conversation on this path:
when a field is missing or invalid the helper creates nothing and returns
`TASK_INCOMPLETE` or the field code; ask for the missing value and re-send the
whole command.

**The first notice is one management-channel post at commit.** The clock starts
when the task and the batch are saved, before any transport call. The helper
posts the proposal to the management channel any day and any hour, and records
the post's `message_id`, `channel_id`, `permalink` and `posted_at` in the review
record. A channel failure is a warning, never a silent success, and the admin
DMs are still attempted.

**The attention DM is window-bound but never dropped.** Every admin gets one
private DM: immediately when the recipient is inside `preferred_dm_hours`
(default `07:00-20:00`) on a working day (Sat–Wed), otherwise a `pending` ledger
row due at the next delivery slot inside that window — no later than the next
working day. No path returns `deferred` without that row. The admin who is the
proposal's developer is skipped because they already know, unless they are the
sole admin, and then the notice is recorded as `skipped: developer`. First
decision wins.

**What the helper returns.** `data.classification` shows the phase, origin,
deadline, and whether the work is ad-hoc. `data.batch` shows the review id,
round, plan version, capacity snapshot hash, and task ids. `data.notice` shows
the management post's time and permalink; `data.delivery` shows each admin as
`sent` or `queued` with the slot they are queued for. Relay both lines as they
are; do not invent a delivery state and do not claim a retry that is not
recorded.

**One batch per proposal.** Each `adhoc request` opens its own batch holding only
its task, so an earlier undecided batch never refuses a new request. The batch
freezes only the new task: tasks outside it stay editable, and an earlier
consent is not invalidated. `review accept-all` clears several proposal batches
in one action; `review accept --developer <user>` decides that developer's most
recent open proposal.

**Overload opens the batch paused.** If the new hours push the **whole plan**
past capacity, the task is saved and the batch is created in
`awaiting_consent`: both notices say the proposal waits on the developer's
overload consent, and nobody is asked to decide. The developer runs
`consent overload`; the batch then opens automatically and a short "ready to
decide" line goes to the management channel plus the matching admin DM. There
is no manual `review open --kind adhoc` step in this flow. If no consent lands,
the proposal expires at sprint close with a plain message to the developer.
Never consent for someone else.

**It is not a write.** `adhoc request` never creates a Jira issue and never
approves anything. The manager's `review accept` is the consent; the writer then
writes immediately while the sprint is active, or gates the task. The writer is
retried on every sweep (09:00, 12:00, 17:00) as well as at 00:05, so an accepted
task lands in minutes rather than the next midnight.
