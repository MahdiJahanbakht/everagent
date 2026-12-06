---
schema_version: 1
template_version: 1

sprint: "Sprint-12"
sprint_number: 12
next_log_id: "D-0005"

entries:
  - log_id: "D-0001"
    mode: "compact"
    at: "2026-11-20T10:04:00+03:30"
    developer: "jane.doe"
    task_id: "jane.doe-T1"
    task_title: "Add SSO callback validation"
    query: null
    corpus:
      jira_results: 0
      draft_tasks: 3
      requests: 0
    candidates: []
    decision: "new"
    decided_by: "jane.doe"
    decided_at: "2026-11-20T10:04:00+03:30"
    rationale: null
    escalation:
      triggered: false
      reason: null
      manager: null
      manager_decision: null
    resulting_jira_key: null
    prev_hash: "GENESIS"
    entry_hash: "sha256:886188565955f71e040f856f7985509b994b092e75bd9bd2702f42ed882ca5b5"

  - log_id: "D-0002"
    mode: "full"
    at: "2026-11-24T15:20:00+03:30"
    developer: "jane.doe"
    task_id: "jane.doe-T2"
    task_title: "Document billing webhook retry policy"
    query: 'project = PROJ AND (summary ~ "billing" OR summary ~ "retry")'
    corpus:
      jira_results: 1
      draft_tasks: 3
      requests: 0
    candidates:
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
    decision: "update_existing"
    decided_by: "jane.doe"
    decided_at: "2026-11-24T15:20:00+03:30"
    rationale: "Same gap; the backlog issue is still open, so update it instead of creating a second task."
    escalation:
      triggered: false
      reason: null
      manager: null
      manager_decision: null
    resulting_jira_key: "PROJ-118"
    prev_hash: "sha256:886188565955f71e040f856f7985509b994b092e75bd9bd2702f42ed882ca5b5"
    entry_hash: "sha256:1904caa293ddc224c7dc830ac1f5f3e2f4becf816f8c1698ee0b978af8a947fe"

  - log_id: "D-0003"
    mode: "compact"
    at: "2026-11-20T10:20:00+03:30"
    developer: "jane.doe"
    task_id: "jane.doe-T3"
    task_title: "Fix flaky checkout tests"
    query: null
    corpus:
      jira_results: 0
      draft_tasks: 3
      requests: 0
    candidates: []
    decision: "new"
    decided_by: "jane.doe"
    decided_at: "2026-11-20T10:20:00+03:30"
    rationale: null
    escalation:
      triggered: false
      reason: null
      manager: null
      manager_decision: null
    resulting_jira_key: null
    prev_hash: "sha256:1904caa293ddc224c7dc830ac1f5f3e2f4becf816f8c1698ee0b978af8a947fe"
    entry_hash: "sha256:6557fac5e84d0c5ef98c819df9818604590b4e2af1fbaa4bcf1c2bffd66d5816"

  - log_id: "D-0004"
    mode: "compact"
    at: "2026-11-20T10:31:00+03:30"
    developer: "jane.doe"
    task_id: "jane.doe-T4"
    task_title: "Migrate the session store to Redis"
    query: null
    corpus:
      jira_results: 0
      draft_tasks: 3
      requests: 0
    candidates: []
    decision: "new"
    decided_by: "jane.doe"
    decided_at: "2026-11-20T10:31:00+03:30"
    rationale: null
    escalation:
      triggered: false
      reason: null
      manager: null
      manager_decision: null
    resulting_jira_key: null
    prev_hash: "sha256:6557fac5e84d0c5ef98c819df9818604590b4e2af1fbaa4bcf1c2bffd66d5816"
    entry_hash: "sha256:a35298ff7b507265343955fc4f10aaf9d2d2701cdb1a390e32912efed7b27777"

created_at: "2026-11-20T10:04:00+03:30"
updated_at: "2026-11-24T15:20:00+03:30"
---

# Dedup Log — Sprint-12

> Append-only. Corrections are new entries, never edits. Admin-only.
> One entry per task, including "no candidates". Generated from frontmatter by the dedup helper.

## Entries

### D-0001 · jane.doe-T1 · new

`D-0001 | jane.doe-T1 | no candidates | jira 0 · drafts 3 · requests 0 | new | jane.doe | 2026-11-20T10:04:00+03:30`

### D-0002 · jane.doe-T2 · update_existing

```yaml
log_id: "D-0002"
at: "2026-11-24T15:20:00+03:30"
developer: "jane.doe"
task_id: "jane.doe-T2"
task_title: "Document billing webhook retry policy"
query: 'project = PROJ AND (summary ~ "billing" OR summary ~ "retry")'
corpus: { jira_results: 1, draft_tasks: 3, requests: 0 }
candidates:
  - key: "PROJ-118"
    summary: "Billing retry documentation is missing"
    source: "jira"
    status: "To Do"
    assignee: "unassigned"
    sprint: "Backlog"
    score: 0.88
    why: "shares billing, retry, documentation"
    label: "likely duplicate"
decision: "update_existing"
decided_by: "jane.doe"
decided_at: "2026-11-24T15:20:00+03:30"
resulting_jira_key: "PROJ-118"
prev_hash: "sha256:886188565955f71e040f856f7985509b994b092e75bd9bd2702f42ed882ca5b5"
entry_hash: "sha256:1904caa293ddc224c7dc830ac1f5f3e2f4becf816f8c1698ee0b978af8a947fe"
```

### D-0003 · jane.doe-T3 · new

`D-0003 | jane.doe-T3 | no candidates | jira 0 · drafts 3 · requests 0 | new | jane.doe | 2026-11-20T10:20:00+03:30`

### D-0004 · jane.doe-T4 · new

`D-0004 | jane.doe-T4 | no candidates | jira 0 · drafts 3 · requests 0 | new | jane.doe | 2026-11-20T10:31:00+03:30`

## Metrics captured

- This log is audit data, not a metrics store. It feeds `intake.dedup_clarified` and
  `intake.dedup_escalated` on the task's metrics log.
- No titles, candidate summaries, or rationale text enter the metrics log; only ids, counts,
  decision enums, and timestamps.
