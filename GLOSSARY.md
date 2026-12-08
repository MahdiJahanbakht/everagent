# Nabat-Scrum-Agent

The domain language for the AI scrum master that coordinates developer planning, manager consent, and Jira writes on Mattermost and a Git-synced Obsidian vault.

## Language

**Draft**:
A developer's plan for one sprint, holding their tasks and the state of their interaction with the agent.
_Avoid_: plan file, task list

**Intake**:
The DM or template conversation that turns a developer's intent into validated tasks in their Draft; its state lives in the Draft and its pending question, not in a separate session.
_Avoid_: onboarding, interview

**Intake proposal**:
Unconfirmed field values held by an active intake question, waiting for the developer to confirm or correct them; not yet canonical task fields.
_Avoid_: draft values, suggestion

**Template ingestion**:
The admin bulk intake path that parses task blocks into per-assignee Drafts and asks each assignee to confirm their tasks.
_Avoid_: bulk upload, import

**Task**:
One unit of planned work with one assignee and one estimate.

**Peer request**:
A proposal from one person to another to own a unit of work; it is not a Task and has no capacity until accepted.
_Avoid_: assignment, handoff

**Peer acceptance**:
The target's explicit agreement to own a peer request's task, attesting to its content and estimate; distinct from manager consent and from overload consent.
_Avoid_: approval, sign-off

**Counter-offer**:
A target's structured proposal to change a peer request's hours or scope before accepting; at most one round per request.
_Avoid_: negotiation, haggling

**Peer escalation**:
The point where a peer request gets no response by its deadline and a manager must override, extend, or cancel it.
_Avoid_: timeout, expiry

**Manager override**:
A manager's decision to assign an escalated peer request anyway, bypassing peer acceptance but not the assignee's overload consent.
_Avoid_: forced assignment, auto-assign

**Ad-hoc task**:
Work that enters a sprint after it is active; the only post-start Jira write path.
_Avoid_: unplanned work, extra task

**Ad-hoc review**:
A per-developer manager-consent batch for work added during an active sprint, separate from the sprint-start review.
_Avoid_: re-review, second report

**Assignee confirmation**:
A manager-assigned task's target explicitly confirming its content and estimate; distinct from peer acceptance because the manager, not a peer, created the task.
_Avoid_: acceptance, sign-off

**Refinement round**:
One send-back cycle counted against the three-round cap; an ad-hoc approval does not consume one.
_Avoid_: review round, iteration

**Dedup candidate**:
An existing Jira issue, or a task or peer request in a current-sprint Draft, that may describe the same work as a new task.
_Avoid_: duplicate, match

**Dedup resolution**:
The human decision to treat a candidate as different work, update the existing issue, or cancel the new task.
_Avoid_: merge, auto-match

**Hard collision**:
A duplicate signal a developer cannot clear alone: a Jira key already referenced by another Draft task, or a strong cross-developer Draft-only match.
_Avoid_: conflict

**Review batch**:
The set of one developer's tasks submitted together for manager consent; the unit of freeze, versioning, and consent.
_Avoid_: submission, package

**Review round**:
One consent cycle for one developer in one sprint, beginning with a submission and ending with a decision.

**Readiness gate**:
The condition that every active developer's plan for the sprint is reviewable.

**Primary report**:
The single batched manager report for a sprint, containing one block per ready developer.
_Avoid_: digest, daily report

**Supplemental review**:
A later, per-developer review for someone who was not ready when the primary report was sent.
_Avoid_: second report, addendum

**Plan version**:
A hash of the material content of a review batch and its capacity snapshot; consent attaches to this value.
_Avoid_: revision, checksum

**Capacity snapshot**:
The immutable record of a developer's available hours and the inputs that produced them for one review round.
_Avoid_: capacity estimate, availability

**Send-back**:
A manager decision returning a developer's whole open batch for refinement, with notes.
_Avoid_: rejection, decline

**Escalation**:
The point where automatic handling stops and a human decision is required; qualified by flow, such as review escalation, dedup escalation, or peer escalation.
_Avoid_: timeout, auto-reject

**Late consent**:
Manager consent recorded after the sprint has started.
_Avoid_: retroactive approval

**Self-consent**:
Manager consent implied by an admin creating or owning a task; it skips manager review but not the assignee's content confirmation.
_Avoid_: auto-approval

**Consent record**:
The append-only record binding a manager decision to one developer, one round, one plan version, and one capacity snapshot.
_Avoid_: approval log, sign-off

**Manager**:
A person authorized to consent to plans; in this system the manager and admin roles are the same people.
_Avoid_: approver, reviewer

**Carry-over review**:
The closing sprint's per-developer review of unfinished work, collecting remaining hours and a validity signal before the successor sprint.
_Avoid_: rollover, backlog review

**Carry proposal**:
One developer's structured reply about one carried task (`valid`, `reduced`, `extend`, `blocked`, or `scope changed`), and the manager decision it awaits.
_Avoid_: carry note, status update

**Remaining hours**:
The last known estimate left on a carried task, never inferred from Jira; silence keeps this value.
_Avoid_: leftover, burn-down

**Consent bundle**:
The plan version, capacity snapshot hash, and per-task hashes that together prove what a manager approved.
_Avoid_: approval package, snapshot

**Overload consent**:
A developer's explicit agreement to plan more hours than their capacity, bound to one plan version.
_Avoid_: approval, waiver

**Write marker**:
The `Nabat-Draft-ID` line at the start of a Nabat-managed Jira description; it is the idempotency key the writer searches before creating.
_Avoid_: tag, label

**Pending action**:
A queued writer operation recorded in the Draft (`attach`, `update`, `verify`, `cancel`) for the single writer to perform later.
_Avoid_: retry, TODO

**Notification ledger**:
The per-sprint append-only record of every reminder and its delivery state; `sent` means Mattermost returned a post id.
_Avoid_: send log, outbox

**Reminder**:
One scheduled private DM and its ledger entry: a catalogued `kind`, a recipient, a due moment, and the recipient's preferred window.
_Avoid_: ping, nudge

**Reminder sweep**:
The single global cron job that collects every due reminder, groups them by flow and recipient, and sends at most one message per group per run.
_Avoid_: reminder job, cron fan-out

**Feature switch**:
The vault file that sets `off`, `dry_run`, or `live`, read by every mutation and fail-closed on a missing or unreadable value.
_Avoid_: flag, toggle

**Cutover**:
The first sprint number owned by the new task flow; earlier or already-active sprints keep `sprint-kickoff` for registration and scaffolding only, because Scrum task planning always belongs to `task-intake`.
_Avoid_: migration, switchover

**Exemption**:
An admin's recorded decision that a developer is outside the active review set for one sprint, with a reason.
_Avoid_: opt-out, skip

**Provisional Draft**:
A Draft opened for a sprint that is not registered yet; it becomes canonical when the sprint is registered.
_Avoid_: temporary plan, unlinked draft

**Sprint snapshot**:
The immutable close-time record of one sprint's counts and sums, including the single Jira done-read.
_Avoid_: report, summary

**Metrics log**:
The private per-developer append-only event log at `02_Daily_Reports/team-metrics/<username>.yaml`.
_Avoid_: analytics, dashboard

**Fault**:
A repeated process pattern proposed privately to managers and recorded only with their decision; never a public call-out.
_Avoid_: warning, strike

**Deadlock**:
The reported outcome when self-decision exclusion leaves no eligible admin; nothing is approved automatically.
_Avoid_: impasse, timeout
