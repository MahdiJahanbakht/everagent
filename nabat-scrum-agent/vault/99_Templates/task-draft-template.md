---
template: task-draft
template_version: 1
schema_version: 1
applies_to: "01_Sprints/<Sprint_Name>/drafts/<mattermost_username>.md"
canonical: frontmatter
writer: draft helper
audience: admin, agent
---

# Artifact contract — Task Draft

> **This is an artifact contract, not a fill-in form.** The deterministic draft helper
> creates and rewrites the live file. Humans talk to the agent in Mattermost; they do not
> hand-edit this file. The Markdown body is rendered from the frontmatter on every write.

## Purpose

One developer's plan for one sprint, and the complete state of their intake, capacity,
peer-request, review, carry-over, and write interactions. The file must survive a
container restart with no session memory: `pending` plus the task states are the state.

## Relationship to the live file

| Item | Value |
|---|---|
| Live path | `01_Sprints/<Sprint_Name>/drafts/<mattermost_username>.md` |
| Canonical data | YAML frontmatter |
| Generated data | Markdown body |
| Written by | `draft` helper only, under the per-developer lock |
| Read by | owner, admins, agent; never other developers |
| Related live files | `planning/manager-review.md`, `planning/carry-over-review.md`, `planning/dedup-log.md`, `02_Daily_Reports/team-metrics/<user>.yaml` |
| Related input template | `99_Templates/sprint-input-template.md` (human fill-in, parsed by intake; **not** an artifact contract) |

The template fixes the field names, the derived-state table, and the body headings. It is
never copied verbatim: the helper renders the body from the frontmatter using the skeleton
below. A hand edit to the body is overwritten; a hand edit to the frontmatter is rejected by
the revision/actor checks unless it came through a helper command.

## Canonical frontmatter

```yaml
schema_version: 1
template_version: 1

sprint: "Sprint-12"                 # registry name, or the admin-supplied provisional name
sprint_number: 12                   # null while provisional
sprint_registered: true

developer: "jane.doe"               # Mattermost username, stable key
display_name: "Jane Doe"

state: "manager_review"             # derived; see Derived draft state
state_reason: "2 tasks awaiting manager consent"

capacity_hours: 63                  # null while capacity_status: pending
capacity_status: "computed"         # pending | computed | stale
capacity_basis:
  workdays: 8
  ceremony_days: 1
  hours_per_day: 9
  declared_off_hours: 0
  holiday_hours: 0
  formula: "hours_per_day * (workdays - ceremony_days) - declared_off_hours - holiday_hours"
planned_hours: 43
utilization_pct: 68.3               # null when capacity_hours is 0 or null

declared_days_off:                  # confirmed personal declarations
  - date: "2026-12-03"
    hours: 4.5
    kind: "partial"                 # full | partial
    reason: "appointment"
    source: "self"                  # self | admin

overload_consent:
  consented: false
  consented_by: null
  consented_at: null
  gap_hours: 0
  plan_version: null                # must equal review.plan_version when consented
  note: null

review:
  round: 1
  refinement_rounds: 0             # send-backs only; ad-hoc approvals do not count
  plan_version: null               # null until the first reviewable batch
  open_batch: []                   # task ids in the current batch
  last_decision: null              # null | accepted | edited | sent_back | escalated | cancelled | expired | self_consented
  last_reviewed_by: null
  last_reviewed_at: null
  escalated: false
  escalation_reason: null          # round_cap | null
  late_consent: false
  report_sent_at: null

pending:                           # at most one; developer DM flow only
  action: null                     # null | intake_question | capacity_consent | confirm_submit
  task_id: null
  field: null                      # field under discussion, when applicable
  question: null
  proposal:                        # unconfirmed values; never canonical task fields
    title: null
    cause: null
    proposed_solution: null
    acceptance_criteria: []
    hours_needed: null
  attempts: 0
  asked_at: null
  expires_at: null                 # asked_at + 24h by default

deferred: []                       # changes requested while the draft was frozen
requests: []                       # peer requests created by this developer
tasks: []                          # tasks owned by this developer
audit: []                          # append-only; see Audit entry

created_at: "2026-11-20T09:00:00+03:30"
updated_at: "2026-11-27T14:12:00+03:30"
updated_by: "jane.doe"
revision: 7                        # optimistic token; increments on every write
```

### Task object

```yaml
tasks:
  - id: "jane.doe-T3"              # <assignee>-T<n>; never reused
    title: "Add SSO callback validation"
    creator: "jane.doe"
    assignee: "jane.doe"
    cause: "The SSO callback accepts unsigned state and can be replayed."
    proposed_solution: "Validate state and nonce, reject replays, add tests."
    acceptance_criteria:
      - "State and nonce are validated on every callback."
      - "Replay attempts are rejected with a test."
      - "Existing login flows still pass."
    hours_needed: 6                # positive, 0.5 steps
    origin: "sprint-plan"          # sprint-plan | ad-hoc | manager-assigned | peer-assigned | carried
    phase: "sprint-start"          # sprint-start | mid-sprint | carryover
    state: "approved"              # drafting | ready | manager_review | approved | writing | written | needs_refinement | cancelled
    dedup_status: "clear"          # clear | needs_clarification | escalated
    dedup_reason: null             # null | jira_unavailable | hard_collision
    dedup_candidates: []           # [{key, summary, source, task_id, status, assignee, sprint, score, why, label}]
    dedup_resolution: null         # null | new | update_existing | cancel
    dedup_resolution_key: null     # Jira key when update_existing
    dedup_override: false          # true only after an admin override
    dedup_resolved_by: null
    dedup_resolved_at: null
    dedup_log_ref: null            # e.g. D-0007 in planning/dedup-log.md
    manager_consent: "approved"    # not_requested | pending | approved | sent_back
    manager_consent_by: null
    manager_consent_at: null
    manager_consent_round: 1
    consent_source: "review"       # review | peer_override | self_consent | previous_sprint
    self_consented: false          # true only for an admin-created manager task
    assignee_confirmation:         # manager-assigned tasks only
      state: "not_required"        # not_required | pending | confirmed | change_requested | declined
      at: null
      note: null
    peer_request_id: null
    peer_accepted_by: null
    peer_accepted_at: null
    peer_override: false
    override_by: null
    override_at: null
    override_reason: null
    jira:
      key: null
      sprint_id: null
      issue_type: "Task"
      reporter: null
      reporter_source: null        # creator | service
      write_status: "pending"      # pending | writing | written | failed | partial | gated | blocked | cancelled
      pending_action: null         # null | create | update | cancel | attach
      gate_reason: null
      cancel_mode: null            # transition | comment_only
      written_at: null
      last_error: null
      attempts: 0
    carry:
      from_sprint: null
      original_hours: null
      last_known_remaining: null
      proposed_remaining: null
      kind: null                   # valid | reduced | extend | blocked | scope_changed
      progress_note: null          # manager-visible free text, archived
      blocked_reason: null
      scope_note: null
      source: null                 # developer | admin
      supplied_by: null
      proposal_id: null
      proposal_version: null
      replied_at: null
      status: null                 # pending_clarification | proposed | approved | rejected | applied | unclarified | not_approved | skipped
      reviewed_by: null
      reviewed_at: null
      apply_status: "none"         # none | pending | applied | failed | skipped
      applied_at: null
      last_error: null
    created_at: "2026-11-25T10:00:00+03:30"
    updated_at: "2026-11-27T14:12:00+03:30"
    updated_by: "jane.doe"
```

### Peer request object

```yaml
requests:
  - id: "jane.doe-R1"              # <creator>-R<n>; never reused
    target: "john.smith"
    state: "pending_target"        # pending_target | target_accepted | target_countered | target_declined | manager_pending | approved | written | cancelled | escalated | overridden
    task_id: null                  # set when the task lands in the target's draft
    title: "Document the billing webhook retry policy"
    hours_needed: 4
    cause: "Support cannot explain retry behaviour to customers."
    proposed_solution: "Write the policy and link it from the runbook."
    acceptance_criteria:
      - "The policy covers retries, idempotency, and dead-letter handling."
    phase_at_acceptance: null      # sprint-start | mid-sprint
    sprint: "Sprint-12"
    sprint_number: 12
    sent_at: null
    deadline_at: null
    reminder_sent_at: null
    escalated_at: null
    extended: false
    target_responded_at: null
    counter:
      at: null
      hours_needed: null
      scope_note: null
      accepted_at: null
      deadline_at: null
    override:
      by: null
      at: null
      reason: null
    decline:
      at: null
      reason_code: null            # capacity | scope | skills | other
      note: null                   # manager-visible only
    manager_consent: "not_requested"
    manager_consent_by: null
    manager_consent_at: null
    cancellation_reason: null      # creator_withdrawn | creator_no_response | no_response | sprint_closed | target_unavailable | task_cancelled | manager_cancelled
    note: null
    created_at: "2026-11-26T09:00:00+03:30"
    updated_at: "2026-11-26T09:00:00+03:30"
```

### Audit entry

```yaml
audit:
  - seq: 1                         # monotonic; validator rejects gaps or rewrites
    at: "2026-11-25T10:00:00+03:30"
    by: "jane.doe"
    role: "developer"              # developer | peer | manager | agent | scheduler
    action: "task.created"         # event name from the catalogue
    task_id: "jane.doe-T3"
    detail: "state=drafting"
```

## Derived draft state

Evaluated top to bottom after every mutation; the helper writes the result to `state` and
rejects a hand-set mismatch.

| # | Condition | Draft state |
|---|---|---|
| 1 | No tasks | `drafting` |
| 2 | All tasks are `cancelled` | `cancelled` |
| 3 | Any task is `needs_refinement` | `needs_refinement` |
| 4 | Any task is `manager_review` | `manager_review` |
| 5 | Any task is `writing` | `writing` |
| 6 | Any task is `drafting` | `drafting` |
| 7 | Any task is `ready` | `ready` |
| 8 | Any task is `approved` | `approved` |
| 9 | All non-cancelled tasks are `written` | `written` |

## Rendered body skeleton

Required headings, in order. The helper regenerates the whole body; sections with no rows
render a single `_None._` line so the shape is stable.

```markdown
# Draft — {{display_name}} · {{sprint}}

> Generated from frontmatter by the draft helper. Edit through Mattermost only.
> Revision {{revision}} · updated {{updated_at}} by {{updated_by}}.

## Summary

| Field | Value |
|---|---|
| State | {{state}} — {{state_reason}} |
| Sprint | {{sprint}} ({{sprint_number}}) |
| Registered | {{sprint_registered}} |
| Tasks | {{task_count}} ({{written_count}} written, {{cancelled_count}} cancelled) |
| Planned / capacity | {{planned_hours}}h / {{capacity_hours}}h |
| Utilization | {{utilization_pct}}% |
| Review | round {{review.round}} · {{review.last_decision}} · plan {{review.plan_version}} |

## Capacity

| Workdays | Ceremony days | Declared off | Holidays | Capacity | Planned | Headroom | Overload consent |
|---|---|---|---|---|---|---|---|
| {{capacity_basis.workdays}} | {{capacity_basis.ceremony_days}} | {{capacity_basis.declared_off_hours}}h | {{capacity_basis.holiday_hours}}h | {{capacity_hours}}h | {{planned_hours}}h | {{headroom_hours}}h | {{overload_consent.consented}} |

### Declared days off

| Date | Hours | Kind | Reason | Source |
|---|---|---|---|---|

## Tasks

### {{task.id}} · {{task.title}} — {{task.state}}

| Field | Value |
|---|---|
| Assignee | {{task.assignee}} |
| Origin / phase | {{task.origin}} / {{task.phase}} |
| Hours | {{task.hours_needed}}h |
| Dedup | {{task.dedup_status}} · {{task.dedup_resolution}} · ref {{task.dedup_log_ref}} |
| Manager consent | {{task.manager_consent}} · round {{task.manager_consent_round}} · {{task.consent_source}} |
| Jira | {{task.jira.key}} · {{task.jira.write_status}} · action {{task.jira.pending_action}} |
| Carry | {{task.carry.status}} · {{task.carry.last_known_remaining}}h → {{task.carry.proposed_remaining}}h |

**Cause**

{{task.cause}}

**Proposed solution**

{{task.proposed_solution}}

**Acceptance criteria**

- {{criterion}}

**Flags** — {{task_flags}}

## Peer requests

### {{request.id}} · → {{request.target}} — {{request.state}}

| Field | Value |
|---|---|
| Task | {{request.task_id}} |
| Hours | {{request.hours_needed}}h |
| Deadline | {{request.deadline_at}} |
| Manager consent | {{request.manager_consent}} |

## Deferred changes

| At | By | Task | Field | Requested value | Reason |
|---|---|---|---|---|---|

## Audit

| Seq | At | By | Role | Action | Task | Detail |
|---|---|---|---|---|---|---|

## Metrics captured

- This artifact is not a metrics store. Every transition above emits one event to
  `02_Daily_Reports/team-metrics/<developer>.yaml` through the audit event catalogue.
- Families: `intake.*`, `review.*`, `task.*`, `peer.*`, `adhoc.*`, `carry.*`, `jira.write.*`.
- Free text (`progress_note`, `deferred.reason`) never enters the metrics log.
```

## Placeholders and example rows

- `{{...}}` are render placeholders, never stored. The helper resolves them from frontmatter.
- A task table row in the body is one `###` block per task; the sample draft in this
  prototype (`01_Sprints/Sprint-12/drafts/jane.doe.md`) is the reference rendering.
- Nulls render as `—` in tables; empty lists render `_None._`.
- A carried task always renders its `carry.*` row; a non-carried task renders `—`.
- `flags` is generated, not stored: `overload`, `dedup_escalated`, `frozen`, `late_consent`,
  `self_consented`, `carry_unclarified`, `write_failed`, `write_gated`.

## Metrics captured

| Event | Emitted when | Payload source |
|---|---|---|
| `intake.started` | first accepted intake turn | draft, sprint |
| `intake.question_asked` | `pending` set or changed | `pending.field`, task id |
| `intake.task_added` | a task reaches `ready` | task id, hours, origin |
| `intake.dedup_clarified` | `dedup_resolution` recorded | task id, resolution, candidate count |
| `intake.dedup_escalated` | `dedup_status: escalated` | task id, candidate count |
| `intake.submitted` | `submit` accepted | task count, hours, signed lead hours |
| `review.batch_opened` | task moves to `manager_review` | round, batch size |
| `review.accepted` / `edited` / `sent_back` | decision recorded | round, decision, consent wait |
| `peer.*`, `adhoc.*`, `carry.*`, `jira.write.*` | their own transition | see the owning contract |

`fault.*` and `metrics.*` never originate here. The draft stores no metrics data of its own.

## Update and append rules

1. **Every mutation** takes `drafts/.locks/<user>.lock` (exclusive, 10s timeout), checks
   `--base-revision`, applies the change, increments `revision`, sets `updated_at`/
   `updated_by`, recomputes `planned_hours`, capacity status when inputs changed, and the
   derived state, appends one `audit` entry, then writes a temp file and `os.replace`s it.
2. **Reads** are lock-free. A partial file is never visible.
3. **Audit** is append-only: `seq` increases by one; existing entries are never edited.
4. **Freeze**: while a task is in `review.open_batch`, developer-originated edits are
   rejected with `DRAFT_FROZEN`; the helper appends a `deferred` entry instead. Admin edits
   are allowed, bump the plan version, and are audited.
5. **Pending**: at most one; cleared or advanced on the next confirmed turn; expiry re-asks
   once and never cancels the draft.
6. **Requests** are excluded from the plan hash; creating or withdrawing one during a freeze
   is allowed.
7. **Git**: commit at checkpoints (task ready, task cancelled, capacity confirmed, submit,
   day boundary), not per turn. The atomic write is the durability guarantee.

## Validation

The helper validates before and after every write:

1. Parse the frontmatter; unknown top-level keys are errors (strict schema).
2. Required keys and types; enums from this template; `hours_needed` positive and 0.5-step.
3. Invariants:
   - `state` equals the derived-state table result;
   - `planned_hours` equals the sum of non-cancelled tasks;
   - `utilization_pct` and headroom match the capacity snapshot;
   - `review.plan_version` is null only before the first batch; after a decision it
     retains the consented version even when `review.open_batch` is empty;
   - every `review.open_batch` id exists and is `manager_review`;
   - `overload_consent.plan_version` equals `review.plan_version` when consented;
   - every `requests[].task_id`, when set, exists in the target's draft with
     `peer_request_id` pointing back (cross-file check, read-only);
   - every `dedup_log_ref` resolves to an entry in `planning/dedup-log.md`.
4. Body: required headings present in order; generator output equals the stored body
   (a mismatch is regenerated, and a hand-edited body is reported).
5. `template_version` must equal the installed template; older → `TEMPLATE_OUTDATED`, newer →
   `TEMPLATE_TOO_NEW`. Both block writes; `templates migrate` handles the upgrade.
6. `audit.seq` has no gaps, duplicates, or rewritten prefix.

## Template change rules

- Bump `template_version` for any field, enum, or heading change; bump `schema_version` only
  for an incompatible meaning change.
- Add a migration note in the commit and a row to the migration table in the map.
- Never rename a field in place: add the new one, migrate, then remove in a later version.
