---
schema_version: 1
template_version: 1

sprint: "Sprint-11"
sprint_number: 11
timezone: "Asia/Tehran"
opened_at: "2026-11-25T09:00:00+03:30"
closed_at: "2026-11-29T00:06:00+03:30"
close_tick: "2026-11-29T00:05:00+03:30"

report:
  message_id: "nbt-carry-Sprint-11-open"
  permalink: "https://mattermost.example/nabat/pl/carry-Sprint-11"
  channel_id: "management-channel"
  opened_sha256: "sha256:057e18bae731751b6194e3be4be9f67375484e3495b633c3d43db2b696ee5794"
  decision_open_at: "2026-11-28T09:00:00+03:30"
  decision_open_message_id: "nbt-carry-Sprint-11-decisions"

candidates:
  - task_id: "jane.doe-T3"
    jira_key: "PROJ-142"
    assignee: "jane.doe"
    title: "Add SSO callback validation"
    original_hours: 6
    last_known_remaining: 4
    jira_status_category: "In Progress"
    jira_status: "In Progress"
    flags: []
    source_sprint: "Sprint-11"
  - task_id: "priya.patel-T2"
    jira_key: "PROJ-160"
    assignee: "priya.patel"
    title: "Add the invoice PDF export"
    original_hours: 6
    last_known_remaining: 5
    jira_status_category: "In Progress"
    jira_status: "In Progress"
    flags: []
    source_sprint: "Sprint-11"
  - task_id: "john.smith-T6"
    jira_key: "PROJ-151"
    assignee: "john.smith"
    title: "Add audit log retention job"
    original_hours: 12
    last_known_remaining: 12
    jira_status_category: "To Do"
    jira_status: "To Do"
    flags: []
    source_sprint: "Sprint-11"

proposals:
  - task_id: "jane.doe-T3"
    kind: "reduced"
    original_hours: 6
    last_known_remaining: 4
    proposed_remaining: 3
    progress_note: "State validation is merged; only replay tests remain."
    blocked_reason: null
    scope_note: null
    source: "developer"
    supplied_by: null
    verbatim_reply: "PROJ-142: remain 3, reduced; state validation merged, replay tests left"
    replied_at: "2026-11-25T10:12:00+03:30"
    proposal_version: "sha256:da23cc21922d202dd9eb8670052cf37e4f8285157cbeb2911d9f21950abbbd88"
    decision: "approved"
    decided_by: "alice.admin"
    decided_at: "2026-11-25T11:00:00+03:30"
    apply_status: "applied"
    applied_at: "2026-11-25T11:01:00+03:30"
    late: false
    last_error: null
  - task_id: "priya.patel-T2"
    kind: "reduced"
    original_hours: 6
    last_known_remaining: 5
    proposed_remaining: 4
    progress_note: "PDF layout is done; the email delivery path is left."
    blocked_reason: null
    scope_note: null
    source: "developer"
    supplied_by: null
    verbatim_reply: "PROJ-160: remain 4, reduced; email path left"
    replied_at: "2026-11-25T13:40:00+03:30"
    proposal_version: "sha256:6a8ec451d2b2562c592c5c3c3880737bb94fb560c633ebcb20e15710f3c7ae35"
    decision: "approved"
    decided_by: "alice.admin"
    decided_at: "2026-11-25T14:05:00+03:30"
    apply_status: "applied"
    applied_at: "2026-11-25T14:06:00+03:30"
    late: false
    last_error: null
  - task_id: "john.smith-T6"
    kind: "blocked"
    original_hours: 12
    last_known_remaining: 12
    proposed_remaining: 12
    progress_note: null
    blocked_reason: "Vendor sandbox access is still pending."
    scope_note: null
    source: "developer"
    supplied_by: null
    verbatim_reply: "PROJ-151: blocked on vendor sandbox access; no hours changed"
    replied_at: "2026-11-25T16:20:00+03:30"
    proposal_version: "sha256:856e2d4a1d1d621561c07650ee6c495ea5ce19160a0f72035649089319a3c663"
    decision: "none"
    decided_by: null
    decided_at: null
    apply_status: "skipped"
    applied_at: null
    late: false
    last_error: null

unmatched:
  - jira_key: "PROJ-177"
    summary: "Legacy import cleanup"
    reason: "needs_vault_link"
    flagged_at: "2026-11-25T09:00:00+03:30"

imports:
  - sprint: "Sprint-12"
    imported_at: "2026-11-29T00:08:00+03:30"
    tasks:
      - task_id: "jane.doe-T5"
        old_task_id: "jane.doe-T3"
        jira_key: "PROJ-142"
        status: "imported"
        carry_status: "applied"
      - task_id: "priya.patel-T2"
        old_task_id: "priya.patel-T2"
        jira_key: "PROJ-160"
        status: "imported"
        carry_status: "applied"
      - task_id: "john.smith-T1"
        old_task_id: "john.smith-T6"
        jira_key: "PROJ-151"
        status: "imported"
        carry_status: "none"

report_log:
  - at: "2026-11-25T09:00:00+03:30"
    kind: "opened"
    sha256: "sha256:057e18bae731751b6194e3be4be9f67375484e3495b633c3d43db2b696ee5794"
    text: |
      # Sprint-11 carry-over review

      Sprint: Sprint-11 · close tick 2026-11-29 00:05 · candidates 3 · developers 3
      Unmatched: 1

      | Developer | Task | Jira | Original | Last known | Status |
      |---|---|---|---|---|---|
      | jane.doe | jane.doe-T3 Add SSO callback validation | PROJ-142 | 6h | 4h | In Progress |
      | priya.patel | priya.patel-T2 Add the invoice PDF export | PROJ-160 | 6h | 5h | In Progress |
      | john.smith | john.smith-T6 Add audit log retention job | PROJ-151 | 12h | 12h | To Do |

      Each developer has been asked for progress, remaining hours, and validity.
      Unmatched: PROJ-177 needs a vault link.

      Jira carry is automatic. Only a reduced or extended estimate needs approval.

  - at: "2026-11-28T09:00:00+03:30"
    kind: "decision_open"
    sha256: "sha256:e9a6d5b2934d28019c5405e4b57534df5a81b0854cb8896f54b2370c95bb8ffa"
    text: |
      # Sprint-11 carry-over — decisions open

      Decidable proposals: 3
      Unclarified: 0
      Unmatched: 1 (PROJ-177)

      | Task | Kind | Original | Last known | Proposed | Source | Decision |
      |---|---|---|---|---|---|---|
      | jane.doe-T3 | reduced | 6h | 4h | 3h | developer | approve · modify · reject |
      | priya.patel-T2 | reduced | 6h | 5h | 4h | developer | approve · modify · reject |
      | john.smith-T6 | blocked | 12h | 12h | 12h | developer | report-only; cancel if needed |

      Commands: `approve <task-id>` · `modify <task-id> <hours>` ·
      `reject <task-id> <reason>` · `cancel <task-id> <reason>` · `status`

      No decision by 2026-11-29 00:05 keeps the last known remaining and writes nothing.

  - at: "2026-11-29T00:06:00+03:30"
    kind: "closed"
    sha256: "sha256:3b201c681dda5257017db2233acd7e90119ff08cc4507e0c3e438850240fe80c"
    text: |
      # Sprint-11 carry-over — closed

      Approved changes applied: 2 (jane.doe-T3 4h → 3h, priya.patel-T2 5h → 4h)
      Report-only: 1 (john.smith-T6 blocked)
      Not approved: 0
      Unmatched: 1 (PROJ-177)

      Carry imported into Sprint-12: 3 tasks. Late edits are still possible and are flagged.

audit:
  - seq: 1
    at: "2026-11-25T09:00:00+03:30"
    by: "agent"
    role: "agent"
    action: "carry.review_opened"
    task_id: null
    detail: "candidates=3; developers=3"
  - seq: 2
    at: "2026-11-25T10:12:00+03:30"
    by: "jane.doe"
    role: "developer"
    action: "carry.clarification_received"
    task_id: "jane.doe-T3"
    detail: "kind=reduced; remaining=3"
  - seq: 3
    at: "2026-11-25T11:01:00+03:30"
    by: "alice.admin"
    role: "manager"
    action: "carry.applied"
    task_id: "jane.doe-T3"
    detail: "4h->3h; PROJ-142"
  - seq: 4
    at: "2026-11-25T13:40:00+03:30"
    by: "priya.patel"
    role: "developer"
    action: "carry.clarification_received"
    task_id: "priya.patel-T2"
    detail: "kind=reduced; remaining=4"
  - seq: 5
    at: "2026-11-25T14:06:00+03:30"
    by: "alice.admin"
    role: "manager"
    action: "carry.applied"
    task_id: "priya.patel-T2"
    detail: "5h->4h; PROJ-160"
  - seq: 6
    at: "2026-11-25T16:20:00+03:30"
    by: "john.smith"
    role: "developer"
    action: "carry.clarification_received"
    task_id: "john.smith-T6"
    detail: "kind=blocked"
  - seq: 7
    at: "2026-11-29T00:08:00+03:30"
    by: "agent"
    role: "agent"
    action: "task.carried_in"
    task_id: "jane.doe-T5"
    detail: "from Sprint-11 jane.doe-T3; PROJ-142; 3h"

created_at: "2026-11-25T09:00:00+03:30"
updated_at: "2026-11-29T00:08:00+03:30"
---

# Carry-Over Review — Sprint-11

> Closing sprint Sprint-11 (11). Opened 2026-11-25T09:00:00+03:30; close tick 2026-11-29T00:05:00+03:30.
> Admin-only; never posted to the team channel.

## Summary

| Field | Value |
|---|---|
| Candidates | 3 |
| Awaiting clarification | 0 |
| Decidable proposals | 3 |
| Approved changes | 2 |
| Unmatched | 1 |
| Imported into | Sprint-12 |

## Candidates

| Task | Jira | Assignee | Original | Last known | Status | Flags |
|---|---|---|---|---|---|---|
| jane.doe-T3 Add SSO callback validation | PROJ-142 | jane.doe | 6h | 4h | In Progress | — |
| priya.patel-T2 Add the invoice PDF export | PROJ-160 | priya.patel | 6h | 5h | In Progress | — |
| john.smith-T6 Add audit log retention job | PROJ-151 | john.smith | 12h | 12h | To Do | — |

## Proposals

| Task | Kind | Original | Last known | Proposed | Source | Replied | Decision | Apply |
|---|---|---|---|---|---|---|---|---|
| jane.doe-T3 | reduced | 6h | 4h | 3h | developer | 2026-11-25T10:12 | approved | applied |
| priya.patel-T2 | reduced | 6h | 5h | 4h | developer | 2026-11-25T13:40 | approved | applied |
| john.smith-T6 | blocked | 12h | 12h | 12h | developer | 2026-11-25T16:20 | none | skipped |

### Progress notes

**jane.doe-T3** — State validation is merged; only replay tests remain.  
Blocked: — · Scope: —

**priya.patel-T2** — PDF layout is done; the email delivery path is left.  
Blocked: — · Scope: —

**john.smith-T6** — _No progress note._  
Blocked: Vendor sandbox access is still pending. · Scope: —

## Unmatched

| Jira | Summary | Reason | Flagged |
|---|---|---|---|
| PROJ-177 | Legacy import cleanup | needs_vault_link | 2026-11-25T09:00:00+03:30 |

## Imports

| Successor | Imported at | Old task | New task | Jira | Status |
|---|---|---|---|---|---|
| Sprint-12 | 2026-11-29T00:08:00+03:30 | jane.doe-T3 | jane.doe-T5 | PROJ-142 | imported |
| Sprint-12 | 2026-11-29T00:08:00+03:30 | priya.patel-T2 | priya.patel-T2 | PROJ-160 | imported |
| Sprint-12 | 2026-11-29T00:08:00+03:30 | john.smith-T6 | john.smith-T1 | PROJ-151 | imported |

## Report log

### opened — 2026-11-25T09:00:00+03:30

```text
# Sprint-11 carry-over review

Sprint: Sprint-11 · close tick 2026-11-29 00:05 · candidates 3 · developers 3
Unmatched: 1

| Developer | Task | Jira | Original | Last known | Status |
|---|---|---|---|---|---|
| jane.doe | jane.doe-T3 Add SSO callback validation | PROJ-142 | 6h | 4h | In Progress |
| priya.patel | priya.patel-T2 Add the invoice PDF export | PROJ-160 | 6h | 5h | In Progress |
| john.smith | john.smith-T6 Add audit log retention job | PROJ-151 | 12h | 12h | To Do |

Each developer has been asked for progress, remaining hours, and validity.
Unmatched: PROJ-177 needs a vault link.

Jira carry is automatic. Only a reduced or extended estimate needs approval.
```

### decision_open — 2026-11-28T09:00:00+03:30

```text
# Sprint-11 carry-over — decisions open

Decidable proposals: 3
Unclarified: 0
Unmatched: 1 (PROJ-177)

| Task | Kind | Original | Last known | Proposed | Source | Decision |
|---|---|---|---|---|---|---|
| jane.doe-T3 | reduced | 6h | 4h | 3h | developer | approve · modify · reject |
| priya.patel-T2 | reduced | 6h | 5h | 4h | developer | approve · modify · reject |
| john.smith-T6 | blocked | 12h | 12h | 12h | developer | report-only; cancel if needed |

Commands: `approve <task-id>` · `modify <task-id> <hours>` ·
`reject <task-id> <reason>` · `cancel <task-id> <reason>` · `status`

No decision by 2026-11-29 00:05 keeps the last known remaining and writes nothing.
```

### closed — 2026-11-29T00:06:00+03:30

```text
# Sprint-11 carry-over — closed

Approved changes applied: 2 (jane.doe-T3 4h → 3h, priya.patel-T2 5h → 4h)
Report-only: 1 (john.smith-T6 blocked)
Not approved: 0
Unmatched: 1 (PROJ-177)

Carry imported into Sprint-12: 3 tasks. Late edits are still possible and are flagged.
```

## Audit

| Seq | At | By | Role | Action | Task | Detail |
|---|---|---|---|---|---|---|
| 1 | 2026-11-25T09:00:00+03:30 | agent | agent | carry.review_opened | — | candidates=3; developers=3 |
| 2 | 2026-11-25T10:12:00+03:30 | jane.doe | developer | carry.clarification_received | jane.doe-T3 | kind=reduced; remaining=3 |
| 3 | 2026-11-25T11:01:00+03:30 | alice.admin | manager | carry.applied | jane.doe-T3 | 4h->3h; PROJ-142 |
| 4 | 2026-11-25T13:40:00+03:30 | priya.patel | developer | carry.clarification_received | priya.patel-T2 | kind=reduced; remaining=4 |
| 5 | 2026-11-25T14:06:00+03:30 | alice.admin | manager | carry.applied | priya.patel-T2 | 5h->4h; PROJ-160 |
| 6 | 2026-11-25T16:20:00+03:30 | john.smith | developer | carry.clarification_received | john.smith-T6 | kind=blocked |
| 7 | 2026-11-29T00:08:00+03:30 | agent | agent | task.carried_in | jane.doe-T5 | from Sprint-11 jane.doe-T3; PROJ-142; 3h |

## Metrics captured

- Families emitted by this record: `carry.*`, `task.carried_in`, `task.carried_out`,
  `jira.write.*`, `notify.*`.
- The record stores no metrics; the metrics log is appended by the helper at each transition.
