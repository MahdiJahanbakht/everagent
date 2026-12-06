---
schema_version: 1
template_version: 1

sprint: "Sprint-12"
sprint_number: 12
sprint_registered: true

developer: "jane.doe"
display_name: "Jane Doe"

state: "approved"
state_reason: "4 tasks approved; waiting for the sprint-start writer"

capacity_hours: 63
capacity_status: "computed"
capacity_basis:
  workdays: 8
  ceremony_days: 1
  hours_per_day: 9
  declared_off_hours: 0
  holiday_hours: 0
  formula: "hours_per_day * (workdays - ceremony_days) - declared_off_hours - holiday_hours"
planned_hours: 43
utilization_pct: 68.3

declared_days_off: []

overload_consent:
  consented: false
  consented_by: null
  consented_at: null
  gap_hours: 0
  plan_version: null
  note: null

review:
  round: 1
  refinement_rounds: 0
  plan_version: "sha256:90268da4ff729dc3c3c9f7034d3e0d6ca284983169895e7bbb848177ed4c761d"
  open_batch: []
  last_decision: "accepted"
  last_reviewed_by: "alice.admin"
  last_reviewed_at: "2026-11-25T10:14:00+03:30"
  escalated: false
  escalation_reason: null
  late_consent: false
  report_sent_at: "2026-11-25T09:00:00+03:30"

pending:
  action: null
  task_id: null
  field: null
  question: null
  proposal:
    title: null
    cause: null
    proposed_solution: null
    acceptance_criteria: []
    hours_needed: null
  attempts: 0
  asked_at: null
  expires_at: null

deferred: []

requests:
  - id: "jane.doe-R1"
    target: "priya.patel"
    state: "pending_target"
    task_id: null
    title: "Refresh the onboarding screenshots"
    hours_needed: 3
    cause: "The screenshots still show the old login flow."
    proposed_solution: "Retake the five onboarding screenshots and update the docs page."
    acceptance_criteria:
      - "All five screenshots show the current flow."
      - "The docs page links to the new images."
    phase_at_acceptance: null
    sprint: "Sprint-12"
    sprint_number: 12
    sent_at: "2026-11-26T09:10:00+03:30"
    deadline_at: "2026-11-28T17:00:00+03:30"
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
      reason_code: null
      note: null
    manager_consent: "not_requested"
    manager_consent_by: null
    manager_consent_at: null
    cancellation_reason: null
    note: null
    created_at: "2026-11-26T09:10:00+03:30"
    updated_at: "2026-11-26T09:10:00+03:30"

tasks:
  - id: "jane.doe-T1"
    title: "Add SSO callback validation"
    creator: "jane.doe"
    assignee: "jane.doe"
    cause: "The SSO callback accepts unsigned state and can be replayed."
    proposed_solution: "Validate state and nonce, reject replays, and add tests."
    acceptance_criteria:
      - "State and nonce are validated on every callback."
      - "Replay attempts are rejected with a test."
      - "Existing login flows still pass."
    hours_needed: 6
    origin: "sprint-plan"
    phase: "sprint-start"
    state: "approved"
    dedup_status: "clear"
    dedup_reason: null
    dedup_candidates: []
    dedup_resolution: "new"
    dedup_resolution_key: null
    dedup_override: false
    dedup_resolved_by: "jane.doe"
    dedup_resolved_at: "2026-11-20T10:04:00+03:30"
    dedup_log_ref: "D-0001"
    manager_consent: "approved"
    manager_consent_by: "alice.admin"
    manager_consent_at: "2026-11-25T10:14:00+03:30"
    manager_consent_round: 1
    consent_source: "review"
    self_consented: false
    assignee_confirmation:
      state: "not_required"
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
      reporter: "jane.doe"
      reporter_source: "creator"
      write_status: "pending"
      pending_action: "create"
      gate_reason: "sprint_not_active"
      cancel_mode: null
      written_at: null
      last_error: null
      attempts: 0
    carry:
      from_sprint: null
      original_hours: null
      last_known_remaining: null
      proposed_remaining: null
      kind: null
      progress_note: null
      blocked_reason: null
      scope_note: null
      source: null
      supplied_by: null
      proposal_id: null
      proposal_version: null
      replied_at: null
      status: null
      reviewed_by: null
      reviewed_at: null
      apply_status: "none"
      applied_at: null
      last_error: null
    created_at: "2026-11-20T10:00:00+03:30"
    updated_at: "2026-11-25T10:14:00+03:30"
    updated_by: "alice.admin"

  - id: "jane.doe-T2"
    title: "Document billing webhook retry policy"
    creator: "john.smith"
    assignee: "jane.doe"
    cause: "Support cannot explain retry behaviour to customers."
    proposed_solution: "Write the policy and link it from the runbook."
    acceptance_criteria:
      - "The policy covers retries, idempotency, and dead-letter handling."
      - "The runbook links to the policy."
    hours_needed: 4
    origin: "peer-assigned"
    phase: "sprint-start"
    state: "approved"
    dedup_status: "clear"
    dedup_reason: null
    dedup_candidates:
      - key: "PROJ-118"
        summary: "Billing retry documentation is missing"
        source: "jira"
        task_id: null
        status: "To Do"
        assignee: "unassigned"
        sprint: "Backlog"
        score: 0.88
        why: "shares billing, retry, documentation"
        label: "likely duplicate"
    dedup_resolution: "update_existing"
    dedup_resolution_key: "PROJ-118"
    dedup_override: false
    dedup_resolved_by: "jane.doe"
    dedup_resolved_at: "2026-11-24T15:20:00+03:30"
    dedup_log_ref: "D-0002"
    manager_consent: "approved"
    manager_consent_by: "alice.admin"
    manager_consent_at: "2026-11-25T10:14:00+03:30"
    manager_consent_round: 1
    consent_source: "review"
    self_consented: false
    assignee_confirmation:
      state: "not_required"
      at: null
      note: null
    peer_request_id: "john.smith-R2"
    peer_accepted_by: "jane.doe"
    peer_accepted_at: "2026-11-24T15:05:00+03:30"
    peer_override: false
    override_by: null
    override_at: null
    override_reason: null
    jira:
      key: "PROJ-118"
      sprint_id: null
      issue_type: "Task"
      reporter: "john.smith"
      reporter_source: "creator"
      write_status: "pending"
      pending_action: "update"
      gate_reason: "sprint_not_active"
      cancel_mode: null
      written_at: null
      last_error: null
      attempts: 0
    carry:
      from_sprint: null
      original_hours: null
      last_known_remaining: null
      proposed_remaining: null
      kind: null
      progress_note: null
      blocked_reason: null
      scope_note: null
      source: null
      supplied_by: null
      proposal_id: null
      proposal_version: null
      replied_at: null
      status: null
      reviewed_by: null
      reviewed_at: null
      apply_status: "none"
      applied_at: null
      last_error: null
    created_at: "2026-11-24T15:05:00+03:30"
    updated_at: "2026-11-25T10:14:00+03:30"
    updated_by: "alice.admin"

  - id: "jane.doe-T3"
    title: "Fix flaky checkout tests"
    creator: "jane.doe"
    assignee: "jane.doe"
    cause: "The checkout suite fails roughly one run in five on CI."
    proposed_solution: "Remove shared state between cases and add a retry-safe fixture."
    acceptance_criteria:
      - "Twenty consecutive CI runs pass."
      - "No test is skipped or quarantined."
    hours_needed: 9
    origin: "sprint-plan"
    phase: "sprint-start"
    state: "approved"
    dedup_status: "clear"
    dedup_reason: null
    dedup_candidates: []
    dedup_resolution: "new"
    dedup_resolution_key: null
    dedup_override: false
    dedup_resolved_by: "jane.doe"
    dedup_resolved_at: "2026-11-20T10:20:00+03:30"
    dedup_log_ref: "D-0003"
    manager_consent: "approved"
    manager_consent_by: "alice.admin"
    manager_consent_at: "2026-11-25T10:14:00+03:30"
    manager_consent_round: 1
    consent_source: "review"
    self_consented: false
    assignee_confirmation:
      state: "not_required"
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
      reporter: "jane.doe"
      reporter_source: "creator"
      write_status: "pending"
      pending_action: "create"
      gate_reason: "sprint_not_active"
      cancel_mode: null
      written_at: null
      last_error: null
      attempts: 0
    carry:
      from_sprint: null
      original_hours: null
      last_known_remaining: null
      proposed_remaining: null
      kind: null
      progress_note: null
      blocked_reason: null
      scope_note: null
      source: null
      supplied_by: null
      proposal_id: null
      proposal_version: null
      replied_at: null
      status: null
      reviewed_by: null
      reviewed_at: null
      apply_status: "none"
      applied_at: null
      last_error: null
    created_at: "2026-11-20T10:18:00+03:30"
    updated_at: "2026-11-25T10:14:00+03:30"
    updated_by: "alice.admin"

  - id: "jane.doe-T4"
    title: "Migrate the session store to Redis"
    creator: "jane.doe"
    assignee: "jane.doe"
    cause: "Session writes are the top source of database contention at peak."
    proposed_solution: "Move session data to Redis with a dual-write cutover and a rollback flag."
    acceptance_criteria:
      - "Sessions survive a rolling deploy."
      - "The rollback flag restores the database path."
      - "Peak database write volume drops by at least 30%."
    hours_needed: 24
    origin: "sprint-plan"
    phase: "sprint-start"
    state: "approved"
    dedup_status: "clear"
    dedup_reason: null
    dedup_candidates: []
    dedup_resolution: "new"
    dedup_resolution_key: null
    dedup_override: false
    dedup_resolved_by: "jane.doe"
    dedup_resolved_at: "2026-11-20T10:31:00+03:30"
    dedup_log_ref: "D-0004"
    manager_consent: "approved"
    manager_consent_by: "alice.admin"
    manager_consent_at: "2026-11-25T10:14:00+03:30"
    manager_consent_round: 1
    consent_source: "review"
    self_consented: false
    assignee_confirmation:
      state: "not_required"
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
      reporter: "jane.doe"
      reporter_source: "creator"
      write_status: "pending"
      pending_action: "create"
      gate_reason: "sprint_not_active"
      cancel_mode: null
      written_at: null
      last_error: null
      attempts: 0
    carry:
      from_sprint: null
      original_hours: null
      last_known_remaining: null
      proposed_remaining: null
      kind: null
      progress_note: null
      blocked_reason: null
      scope_note: null
      source: null
      supplied_by: null
      proposal_id: null
      proposal_version: null
      replied_at: null
      status: null
      reviewed_by: null
      reviewed_at: null
      apply_status: "none"
      applied_at: null
      last_error: null
    created_at: "2026-11-20T10:29:00+03:30"
    updated_at: "2026-11-25T10:14:00+03:30"
    updated_by: "alice.admin"

audit:
  - seq: 1
    at: "2026-11-20T10:00:00+03:30"
    by: "jane.doe"
    role: "developer"
    action: "intake.started"
    task_id: null
    detail: "draft created for Sprint-12"
  - seq: 2
    at: "2026-11-20T10:04:00+03:30"
    by: "jane.doe"
    role: "developer"
    action: "intake.task_added"
    task_id: "jane.doe-T1"
    detail: "state=ready; hours=6"
  - seq: 3
    at: "2026-11-20T10:20:00+03:30"
    by: "jane.doe"
    role: "developer"
    action: "intake.task_added"
    task_id: "jane.doe-T3"
    detail: "state=ready; hours=9"
  - seq: 4
    at: "2026-11-20T10:31:00+03:30"
    by: "jane.doe"
    role: "developer"
    action: "intake.task_added"
    task_id: "jane.doe-T4"
    detail: "state=ready; hours=24"
  - seq: 5
    at: "2026-11-24T15:05:00+03:30"
    by: "jane.doe"
    role: "peer"
    action: "peer_request.accepted"
    task_id: "jane.doe-T2"
    detail: "request=john.smith-R2; hours=4"
  - seq: 6
    at: "2026-11-24T15:20:00+03:30"
    by: "jane.doe"
    role: "developer"
    action: "intake.dedup_clarified"
    task_id: "jane.doe-T2"
    detail: "resolution=update_existing; key=PROJ-118"
  - seq: 7
    at: "2026-11-25T08:55:00+03:30"
    by: "jane.doe"
    role: "developer"
    action: "intake.submitted"
    task_id: null
    detail: "tasks=4; hours=43"
  - seq: 8
    at: "2026-11-25T09:00:00+03:30"
    by: "agent"
    role: "agent"
    action: "review.batch_opened"
    task_id: null
    detail: "review_id=Sprint-12:jane.doe:R1; round=1"
  - seq: 9
    at: "2026-11-25T10:14:00+03:30"
    by: "alice.admin"
    role: "manager"
    action: "review.accepted"
    task_id: null
    detail: "review_id=Sprint-12:jane.doe:R1; round=1"
  - seq: 10
    at: "2026-11-26T09:10:00+03:30"
    by: "jane.doe"
    role: "peer"
    action: "peer_request.created"
    task_id: null
    detail: "request=jane.doe-R1; target=priya.patel"

created_at: "2026-11-20T09:00:00+03:30"
updated_at: "2026-11-26T09:10:00+03:30"
updated_by: "jane.doe"
revision: 10
---

# Draft — Jane Doe · Sprint-12

> Generated from frontmatter by the draft helper. Edit through Mattermost only.
> Revision 10 · updated 2026-11-26T09:10:00+03:30 by jane.doe.

## Summary

| Field | Value |
|---|---|
| State | approved — 4 tasks approved; waiting for the sprint-start writer |
| Sprint | Sprint-12 (12) |
| Registered | true |
| Tasks | 4 (0 written, 0 cancelled) |
| Planned / capacity | 43h / 63h |
| Utilization | 68.3% |
| Review | round 1 · accepted · plan sha256:90268da4ff729dc3c3c9f7034d3e0d6ca284983169895e7bbb848177ed4c761d |

## Capacity

| Workdays | Ceremony days | Declared off | Holidays | Capacity | Planned | Headroom | Overload consent |
|---|---|---|---|---|---|---|---|
| 8 | 1 | 0h | 0h | 63h | 43h | 20h | false |

### Declared days off

_None._

## Tasks

### jane.doe-T1 · Add SSO callback validation — approved

| Field | Value |
|---|---|
| Assignee | jane.doe |
| Origin / phase | sprint-plan / sprint-start |
| Hours | 6h |
| Dedup | clear · new · ref D-0001 |
| Manager consent | approved · round 1 · review |
| Jira | — · pending · action create |
| Carry | — · —h → —h |

**Cause**

The SSO callback accepts unsigned state and can be replayed.

**Proposed solution**

Validate state and nonce, reject replays, and add tests.

**Acceptance criteria**

- State and nonce are validated on every callback.
- Replay attempts are rejected with a test.
- Existing login flows still pass.

**Flags** — `write_gated`

### jane.doe-T2 · Document billing webhook retry policy — approved

| Field | Value |
|---|---|
| Assignee | jane.doe |
| Origin / phase | peer-assigned / sprint-start |
| Hours | 4h |
| Dedup | clear · update_existing · ref D-0002 |
| Manager consent | approved · round 1 · review |
| Jira | PROJ-118 · pending · action update |
| Carry | — · —h → —h |

**Cause**

Support cannot explain retry behaviour to customers.

**Proposed solution**

Write the policy and link it from the runbook.

**Acceptance criteria**

- The policy covers retries, idempotency, and dead-letter handling.
- The runbook links to the policy.

**Flags** — `peer_assigned`, `write_gated`

### jane.doe-T3 · Fix flaky checkout tests — approved

| Field | Value |
|---|---|
| Assignee | jane.doe |
| Origin / phase | sprint-plan / sprint-start |
| Hours | 9h |
| Dedup | clear · new · ref D-0003 |
| Manager consent | approved · round 1 · review |
| Jira | — · pending · action create |
| Carry | — · —h → —h |

**Cause**

The checkout suite fails roughly one run in five on CI.

**Proposed solution**

Remove shared state between cases and add a retry-safe fixture.

**Acceptance criteria**

- Twenty consecutive CI runs pass.
- No test is skipped or quarantined.

**Flags** — `write_gated`

### jane.doe-T4 · Migrate the session store to Redis — approved

| Field | Value |
|---|---|
| Assignee | jane.doe |
| Origin / phase | sprint-plan / sprint-start |
| Hours | 24h |
| Dedup | clear · new · ref D-0004 |
| Manager consent | approved · round 1 · review |
| Jira | — · pending · action create |
| Carry | — · —h → —h |

**Cause**

Session writes are the top source of database contention at peak.

**Proposed solution**

Move session data to Redis with a dual-write cutover and a rollback flag.

**Acceptance criteria**

- Sessions survive a rolling deploy.
- The rollback flag restores the database path.
- Peak database write volume drops by at least 30%.

**Flags** — `write_gated`

## Peer requests

### jane.doe-R1 · → priya.patel — pending_target

| Field | Value |
|---|---|
| Task | — |
| Hours | 3h |
| Deadline | 2026-11-28T17:00:00+03:30 |
| Manager consent | not_requested |

## Deferred changes

_None._

## Audit

| Seq | At | By | Role | Action | Task | Detail |
|---|---|---|---|---|---|---|
| 1 | 2026-11-20T10:00:00+03:30 | jane.doe | developer | intake.started | — | draft created for Sprint-12 |
| 2 | 2026-11-20T10:04:00+03:30 | jane.doe | developer | intake.task_added | jane.doe-T1 | state=ready; hours=6 |
| 3 | 2026-11-20T10:20:00+03:30 | jane.doe | developer | intake.task_added | jane.doe-T3 | state=ready; hours=9 |
| 4 | 2026-11-20T10:31:00+03:30 | jane.doe | developer | intake.task_added | jane.doe-T4 | state=ready; hours=24 |
| 5 | 2026-11-24T15:05:00+03:30 | jane.doe | peer | peer_request.accepted | jane.doe-T2 | request=john.smith-R2; hours=4 |
| 6 | 2026-11-24T15:20:00+03:30 | jane.doe | developer | intake.dedup_clarified | jane.doe-T2 | resolution=update_existing; key=PROJ-118 |
| 7 | 2026-11-25T08:55:00+03:30 | jane.doe | developer | intake.submitted | — | tasks=4; hours=43 |
| 8 | 2026-11-25T09:00:00+03:30 | agent | agent | review.batch_opened | — | review_id=Sprint-12:jane.doe:R1; round=1 |
| 9 | 2026-11-25T10:14:00+03:30 | alice.admin | manager | review.accepted | — | review_id=Sprint-12:jane.doe:R1; round=1 |
| 10 | 2026-11-26T09:10:00+03:30 | jane.doe | peer | peer_request.created | — | request=jane.doe-R1; target=priya.patel |

## Metrics captured

- This artifact is not a metrics store. Every transition above emits one event to
  `02_Daily_Reports/team-metrics/jane.doe.yaml` through the audit event catalogue.
- Families: `intake.*`, `review.*`, `task.*`, `peer.*`, `adhoc.*`, `carry.*`, `jira.write.*`.
- Free text (`progress_note`, `deferred.reason`) never enters the metrics log.
