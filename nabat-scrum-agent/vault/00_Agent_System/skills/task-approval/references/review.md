# Manager review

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

**Self-consent.** Own work is the batch the admin develops or a task assigned to
them; being the creator alone no longer excludes or marks a decision, so an
admin who assigned a task to someone else approves it as an ordinary decision.
On the admin's own batch `review accept` succeeds explicitly — never
automatically, and nothing is approved at `submit` — and the consent is marked:
each task carries `self_consented: true` and `consent_source: self_consent` with
a `consent_hash`, the batch carries `self_consented` and `self_consent_roles`, a
distinct `review.self_consented` audit entry names the admin and the batch, and
the daily digest gets one line. `accept-all` includes the admin's own batch
instead of failing wholesale; a manager-assigned task still needs the assignee's
confirmation. `review edit`, `send-back`, `cancel-task` and `carry decide` on
own work are allowed by the same rule, and an admin's own fault stays
undecidable by them.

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
`adhoc request` (developer) creates the task *and* the proposal's own batch in
one step. The batch is per proposal with `kind: adhoc` and its own plan version,
capacity snapshot hash, and task hashes; it covers only that task, so a later
ad-hoc task never invalidates an earlier consent and an earlier undecided batch
never refuses the new one. `review accept --developer <dev>` decides that
developer's most recent open proposal; `review accept-all` clears several in one
action. If the Draft's capacity is stale (for example after a mid-sprint edit),
the gate returns `STALE_CAPACITY`; ask the developer to run `capacity compute`
and open the batch again. `review open --kind adhoc` still exists for an admin
to open a ready ad-hoc task by hand, but the request path never needs it.

**Overload gate.** When the whole plan is over capacity, the batch is created
paused (`state: awaiting_consent`): both notices say it waits on the developer's
overload consent and no decision is expected yet. `review accept` refuses with
`OVERLOAD_CONSENT_REQUIRED`. `consent overload` by the developer opens the batch
automatically and sends the "ready to decide" line to the management channel
plus the admin DM; no manual reopen. If the consent never lands, the proposal
expires at sprint close.

**Proposal notices.** The first notice is one management-channel post at commit,
any day and any hour; its id, channel, permalink, and time are recorded in the
review record inside the batch lock. Each admin then gets one private DM inside
their `preferred_dm_hours` (default `07:00-20:00`) on a working day, or a
`pending` ledger row due at the next delivery slot. `review show` carries a
`notified` section: the channel post time, then each admin's DM state. Use it to
prove who was told when; never claim a delivery the ledger does not show.

**Nudges and expiry.** While a proposal is undecided, the sweep sends ledgered
DMs at 09:00 and 17:00 on each working day and the daily report lists one line
per proposal. After one full working day the report marks it escalated and the
next DM names it. There is no artificial decision deadline: sprint close is the
only terminal. On the last working day at 09:00 (window-adjusted) each developer
with an undecided batch or an overload-gated proposal gets one warning listing
the items and the close date; the overload variant says `consent overload`. At
close, the developer gets one plain message: nothing was written to Jira, and
nothing was carried.

**Immediate write.** `review accept` of an ad-hoc batch records the consent and
then, in the same run, calls the one Jira writer for each accepted task when the
sprint is active and its Jira sprint exists. `data.write` reports the per-task
result (`written`, `partial`, `gated`, …). When the sprint is not active, has no
Jira sprint id, or is migrating, nothing is written: the consent stands, the
task keeps its gate reason, and the next sweep or tick retries the writer. There
is no second write path.

**Cancel a task.** `review cancel-task` withdraws one task from the open batch:
the task becomes `cancelled`, planned hours and the plan version are recomputed,
the id leaves `review.open_batch`, and the manager reason is audited. If the
batch empties it closes with decision `cancelled`. This is the manager path; a
developer still cannot edit or cancel a frozen task.

**Decision notices.** Every decision reaches the developer as one private
Persian DM through the notification ledger, kind `review_decision` (flow
`review`, audience `developer`): `accept` (primary, supplemental, and each ad-hoc
proposal), every `edit`, `send-back`, `cancel-task`, and the close-time expiry.
`dry_run`, `show`, `status` and `exempt` notify nobody. The command builds the
text and sends it; the ledger row stores no body, only the event and its payload,
so a deferred or crash-recovered notice is rebuilt by the sweep. One row per
event, keyed `<review_id>:<action>[:<task_id>]:<short hash of (at, body)>` — a
retry cannot duplicate and a second edit the same day is a distinct event;
expiry is keyed `<review_id>:expired` and a task-level cancel adds the task id.

The accept DM is truthful per task, composed **after** the immediate write
attempt: `در Jira ثبت شد (<KEY>)` only when the writer returned that key,
`هنوز در Jira ثبت نشده؛ تلاش دوباره انجام می شود`, `ثبت در Jira ناموفق بود؛
تلاش دوباره انجام می شود`, `ثبت در Jira به جریان آغاز اسپرینت واگذار شد`, or
`ثبت در Jira طبق زمان بندی انجام می شود` when no immediate write is due. Never
print a Jira key the writer did not return.

The send-back DM carries the note, the refinement round and cap, and the exact
next step (`submit`); the cap variant drops the fraction and says the admin now
decides. The cancel DM names the reason and whether the batch stays open; a
cancel that empties the batch says it closed. An edit shows old → new for title
and hours and the new value only for long text, and an edit that pauses the batch
tells the developer to run `consent overload`. The expiry DM is grouped per
developer, covers undecided batches and pending assignee confirmations, and says
nothing was written to Jira and nothing was carried.

**Timing.** Inside the recipient's `preferred_dm_hours` the notice is sent at the
decision — an off-day midday message is allowed inside quiet hours. Outside the
window a `pending` row is due at the next eligible slot and the command returns
`data.notice.status: deferred` with the real `due_at`; the deadline is the end of
the next working day, so the first eligible window is never skipped. The 00:05
close tick always defers the expiry DM to the next window. `data.notice` carries
`{status, key, due_at, sent_at, message_id}` (one per result for `accept-all`);
expiry returns a `data.notices` list. A failed notice is a warning, never a
command failure: the decision and consent stand and the sweep retries the same
row. A self-decision (the deciding admin is the batch's developer or assignee)
sends nothing and records a `skipped` row; the digest line replaces it, and
`accept-all` skips only the decider's own batch. `review show` joins the record
with the ledger in its `notified` section (the channel post, each admin DM, then
each decision DM); `review status` lists rows still unsent after the sweep as
`unsent_notices`, which the daily report carries under Agent Operational
Blockers.
