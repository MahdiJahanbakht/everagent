# Manager-assigned tasks

**Creating.** `task assign` is how a manager creates work for someone without a
peer negotiation. It is admin-only; the assignee must be a mapped developer
with a developer entry. Supply the whole task: title, cause, proposed solution,
at least one acceptance criterion, and hours. Incomplete content is
`TASK_INCOMPLETE`; invalid content keeps its normal field code (`INVALID_TITLE`,
`INVALID_HOURS`, ...). The helper creates `<assignee>-T<n>` in the assignee's
Draft with `origin: manager-assigned`, `state: drafting`,
`manager_consent: pending`, `self_consented: true`, `consent_source:
self_consent`, and `assignee_confirmation.state: pending`, then recomputes that
Draft's capacity snapshot.

**The assignee is asked, never forced.** One DM (inside the assignee's
`preferred_dm_hours`) carries the content, hours, projected capacity, and the
three commands: `task confirm`, `task request-change --note`, and `task decline
--reason`. The manager gets a short creation notice. Do not claim the task is
approved or written: nothing reaches Jira before the assignee confirms.

**Self-assignment.** When the assigning admin is the assignee, no confirmation
DM is sent: creation is the confirmation. The task is created `approved` with
the same self-consent and writes immediately when the sprint is active and has
a Jira sprint.

**Who may act.** Only the named assignee may confirm, request a change, or
decline. An admin who is not the assignee gets `UNAUTHORIZED` with
`details.reason: not_the_assignee`. Before confirmation only the creating admin
may edit the content (`task edit`); any other admin gets `UNAUTHORIZED` with
`details.reason: not_assigning_admin`, and the assignee is pointed at
`task request-change`. Never edit the Draft or confirm on the assignee's behalf.

**Confirmation.** `task confirm` validates the content, sets
`assignee_confirmation.state: confirmed`, completes the manager's self-consent
(`manager_consent: approved`, `consent_source: self_consent`), stores the
material hash, and moves the task to `approved`. When the sprint is active and
has a Jira sprint, the helper calls the one writer immediately; otherwise the
approval stands and the next `tasks write` picks it up. **Overload consent is
still required:** if the plan is over capacity without consent bound to the
current plan version, the task stays `approved` but `jira.write_status: gated`
with `gate_reason: overload_consent_required`; the `consent overload` command
from `task-intake` (or fewer hours) clears it. Confirmation never records
overload consent for the assignee.

**Request change.** `task request-change --note "<what should change>"` records
the proposal on the task, sets `assignee_confirmation.state: change_requested`,
keeps the task `drafting`, audits every cycle, and notifies the manager. There
is no refinement cap on this path; the manager corrects the content and the
assignee confirms again. Do not reopen a review batch or re-run `task assign`.

**Decline.** `task decline --reason "<why>"` is terminal: the task becomes
`cancelled` with `assignee_confirmation.state: declined`, and the audit records
`assignee_declined: <reason>`. The manager is notified privately. The same
content cannot be created again for that assignee in that sprint, through
either door: the refusal is written to the sprint's one refusal ledger
(`planning/refusals.yaml`) by normalised content, so `task assign` returns
`ASSIGNMENT_DECLINED` and a peer `request create` returns
`REQUEST_DECLINED_BEFORE`. Offer different content or a different assignee. A
task decline is not overridable and is never shown in a team channel.
