---
template: dedup-log
template_version: 1
schema_version: 1
applies_to: "01_Sprints/<Sprint_Name>/planning/dedup-log.md"
canonical: frontmatter
writer: dedup helper
audience: admin, agent
---

# Artifact contract — Dedup Log

> **Supporting contract.** The ticket names the live `dedup-log.md` but not a template file
> for it; the live artifact still needs a field contract, so this file supplies one. Merge it
> into the template set only if the review keeps the split.

## Purpose

The append-only audit of every dedup decision in one sprint: one entry per task, including
"no candidates". It is the evidence behind a task's `dedup_status`, `dedup_resolution`, and
`dedup_log_ref`, and the record a manager reads when a flag looks wrong. It never merges work
and never creates a Jira issue.

## Relationship to the live file

| Item | Value |
|---|---|
| Live path | `01_Sprints/<Sprint_Name>/planning/dedup-log.md` |
| Canonical data | YAML frontmatter (`entries` list) |
| Generated data | Markdown body (compact one-liners and full blocks) |
| Written by | `dedup` helper only, under `planning/.locks/dedup-log.lock` |
| Read by | admins, agent |
| Related live files | `drafts/<developer>.md` (`dedup_log_ref`), `planning/manager-review.md` (dedup flags) |
| Never | posted to the team channel; edited in place; used to auto-merge |

## Canonical frontmatter

```yaml
schema_version: 1
template_version: 1

sprint: "Sprint-12"
sprint_number: 12
next_log_id: "D-0005"              # per-sprint monotonic

entries:
  - log_id: "D-0002"               # next_log_id at allocation
    mode: "full"                   # compact | full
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
        source: "jira"             # jira | draft | request
        task_id: null              # set for draft/request
        status: "To Do"
        assignee: "unassigned"
        sprint: "Backlog"
        score: 0.88
        why: "shares billing, retry, documentation"
        label: "likely duplicate"
    decision: "update_existing"    # new | update_existing | cancel | escalated
    decided_by: "jane.doe"
    decided_at: "2026-11-24T15:20:00+03:30"
    rationale: "Same gap; update the open backlog issue."
    escalation:
      triggered: false
      reason: null                 # hard_collision | cross_draft | update_done | other
      manager: null
      manager_decision: null       # new | update_existing | cancel
    resulting_jira_key: "PROJ-118"
    prev_hash: "sha256:..."        # previous entry_hash, or GENESIS
    entry_hash: "sha256:..."       # hash of the canonical entry without entry_hash

created_at: "2026-11-20T10:04:00+03:30"
updated_at: "2026-11-24T15:20:00+03:30"
```

Fields:

- `mode: compact` stores `query: null`, `candidates: []`, `rationale: null`,
  `escalation.triggered: false`; `mode: full` stores all of them.
- A compact entry still carries the counts, the decision, the actor, the timestamp, and both
  hashes; nothing that affects validation is omitted.
- `decision: escalated` is valid only with `escalation.triggered: true`; an admin override
  records `manager_decision` and keeps the `decision` as `escalated` for history, while the
  task stores the applied `dedup_resolution`.
- `resulting_jira_key` is set for `update_existing` and for a `new` decision that later
  becomes a written issue; it is `null` before the write.
- `prev_hash`/`entry_hash` make the log tamper-evident. The helper serialises the entry
  without `entry_hash`, sorts keys, hashes UTF-8 with SHA-256, and chains from `GENESIS`.

## Rendered body skeleton

````markdown
# Dedup Log — {{sprint}}

> Append-only. Corrections are new entries, never edits. Admin-only.
> One entry per task, including "no candidates". Generated from frontmatter by the dedup helper.

## Entries

### {{entry.log_id}} · {{entry.task_id}} · {{entry.decision}}

{{compact line or fenced full block}}

## Metrics captured

- This log is audit data, not a metrics store. It feeds `intake.dedup_clarified` and
  `intake.dedup_escalated` on the task's metrics log.
- No titles, candidate summaries, or rationale text enter the metrics log; only ids, counts,
  decision enums, and timestamps.
````

The compact line is exactly:

```text
D-0007 | jane.doe-T3 | no candidates | jira 0 · drafts 14 · requests 1 | clear | jane.doe | <timestamp>
```

The decision token is the same enum as `decision`; `no candidates` is literal. A full entry
renders the canonical fields as a fenced `yaml` block, excluding `entry_hash` from the visible
copy only if the body would otherwise duplicate the frontmatter; the sample renders both for
review.

## Placeholders and example rows

- `{{...}}` are render placeholders; never stored.
- The sample `01_Sprints/Sprint-12/planning/dedup-log.md` has three compact entries and one
  full entry with a Jira candidate.

## Metrics captured

| Event | Emitted when | Payload |
|---|---|---|
| `intake.dedup_clarified` | a resolution is recorded | task id, decision, candidate count, source mix |
| `intake.dedup_escalated` | a hard collision is escalated | task id, reason, candidate count |
| `intake.dedup_override` | an admin override is applied (if the catalogue adds it) | task id, manager, decision |

The log itself stores no metrics; the draft audit carries the event.

## Update and append rules

1. Every task gets exactly one entry when its dedup decision is recorded. A retry reuses the
   same `log_id` and `entry_hash`; the helper is idempotent by `log_id`.
2. `log_id` is allocated from `next_log_id`, increments monotonically, is never reused, and
   `next_log_id` advances in the same write.
3. The entry is appended in the same helper transaction that writes the task's
   `dedup_status`, `dedup_resolution`, `dedup_resolution_key`, `dedup_override`, and
   `dedup_log_ref`; a failure leaves neither half.
4. Append-only: an existing entry is never edited. A correction is a new entry that names the
   original in `rationale` and is linked from the task; the old entry remains.
5. A post-freeze dedup change is not a log edit: it requires a send-back or an admin edit, and
   the new entry records that source.
6. The file is committed with the sprint's planning files; a push failure never blocks the
   decision (the local file is authoritative and the next checkpoint retries).

## Validation

The helper validates before and after every write:

1. Frontmatter parses; strict schema; `mode` and `decision` are known enums; compact entries
   have empty candidate/query fields.
2. `log_id` values are unique and strictly increasing in allocation order; `next_log_id` is
   greater than every `log_id`.
3. Hash chain: `entry_hash` recomputes canonically; each `prev_hash` equals the previous
   `entry_hash` (or `GENESIS`); a broken link is an integrity error.
4. Cross-file: every `entries[].task_id` exists in the sprint's drafts; every draft task with
   `dedup_status` set has exactly one entry and a matching `dedup_log_ref`; a
   `decision: update_existing` has `resulting_jira_key == dedup_resolution_key`.
5. `decision: escalated` has `escalation.triggered: true` and a manager decision or an open
   escalation; `decision: new|update_existing|cancel` has no open escalation.
6. Body headings present in order; each entry renders once; the body's entry count equals the
   frontmatter count.
7. `template_version` equals the installed template.

## Template change rules

- Bump `template_version` for any field, enum, heading, or compact-line change.
- Bump `schema_version` only for an incompatible meaning change, with a migration note.
- The hash chain is part of the schema: changing the canonical entry shape requires a
  migration that recomputes every chain from the first entry.
