---
template: manager-plan-review
template_version: 1
schema_version: 1
applies_to: "01_Sprints/<Sprint_Name>/planning/manager-review.md"
canonical: frontmatter
writer: review helper
audience: admin, agent
---

# Artifact contract — Manager Plan Review

> **This is an artifact contract, not a fill-in form.** The review helper creates the file,
> appends one batch section per consent cycle, and records every decision. The Markdown body
> is rendered from the frontmatter; the exact report text sent to Mattermost is stored in
> `report_log` and rendered verbatim in the body.

## Purpose

The canonical consent record for one sprint: the primary manager report, every per-developer
review batch (sprint-start, supplemental, ad-hoc, late), every edit, send-back, escalation,
and the consent bundle that binds a decision to a plan version, capacity snapshot, and task
hashes. It is admin-only and is never posted to the team channel.

## Relationship to the live file

| Item | Value |
|---|---|
| Live path | `01_Sprints/<Sprint_Name>/planning/manager-review.md` |
| Canonical data | YAML frontmatter |
| Generated data | Markdown body (`report_log` text is rendered verbatim, never rewritten) |
| Written by | `review` helper only, under `planning/.locks/manager-review.lock` |
| Read by | admins, agent |
| Related live files | `drafts/<developer>.md`, `planning/dedup-log.md`, `planning/carry-over-review.md`, `02_Daily_Reports/team-metrics/<user>.yaml` |
| Message source of truth | the Mattermost `message_id`/`permalink`; the text copy here preserves what was sent |

There is no hand-created review file and no "copy the template" path. The helper opens the
file when the readiness gate flips or at the 12:00 T-1 fallback, appends batches, and writes
the decisions.

## Canonical frontmatter

```yaml
schema_version: 1
template_version: 1

sprint: "Sprint-12"
sprint_number: 12
timezone: "Asia/Tehran"

primary_report:
  sent_at: "2026-11-25T09:00:00+03:30"
  message_id: "..."
  permalink: "https://mattermost.example/..."
  channel_id: "..."
  body_sha256: "sha256:..."
  exceptions:
    - developer: "priya.patel"
      kind: "not_ready"             # not_ready | zero_capacity | capacity_pending | unregistered | dedup_escalation | overload_missing | round_cap | late_batch | fault_proposal
      detail: "task priya.patel-T1 still drafting"
      notified_at: "2026-11-25T09:00:00+03:30"

batches:
  - review_id: "Sprint-12:jane.doe:R1"
    developer: "jane.doe"
    round: 1
    kind: "primary"                 # primary | supplemental | adhoc | late
    plan_version: "sha256:..."
    capacity_snapshot:              # full capacity contract object, immutable
      schema_version: 1
      sprint: { ... }
      calendar: { ... }
      personal_days_off: [ ... ]
      counts: { ... }
      planned: { ... }
      overload_consent: { ... }
      computed_at: "..."
      computed_by: "agent"
    capacity_snapshot_hash: "sha256:..."
    tasks:
      - id: "jane.doe-T1"
        task_hash: "sha256:..."
        decision: "accepted"        # accepted | sent_back | cancelled | expired | pending
    report:
      sent_at: "2026-11-25T09:00:00+03:30"
      message_id: "..."
      permalink: "..."
      body_sha256: "sha256:..."
    decision: "accepted"            # null | accepted | edited | sent_back | escalated | cancelled | expired | self_consented
    decided_by: "alice.admin"
    decided_at: "2026-11-25T10:14:00+03:30"
    notes: null
    late: false
    edits:
      - at: "2026-11-25T09:40:00+03:30"
        by: "alice.admin"
        task_id: "jane.doe-T1"
        field: "hours_needed"
        from: 6
        to: 4
        plan_version_after: "sha256:..."
    escalation:
      at: null
      reason: null                  # round_cap | null
    consent:
      plan_version: "sha256:..."
      capacity_snapshot_hash: "sha256:..."
      task_hashes:
        "jane.doe-T1": "sha256:..."

report_log:                         # append-only; one entry per sent report or amendment
  - review_id: "Sprint-12:jane.doe:R1"
    at: "2026-11-25T09:00:00+03:30"
    kind: "primary_report"          # primary_report | supplemental_report | amendment | decision_notice
    sha256: "sha256:..."
    text: |
      <exact Markdown sent to Mattermost>

created_at: "2026-11-25T09:00:00+03:30"
updated_at: "2026-11-26T11:00:00+03:30"
```

### Field rules

- `batches` is append-only at the section level. A batch section is created with
  `decision: null`, `decided_by: null`, `consent: null`; a decision fills those fields and
  never rewrites a prior section.
- `edits` append; the current `plan_version` and `consent` move forward after re-consent.
- `escalation` is filled at the round cap; the batch stays open for a final admin choice.
- `consent.task_hashes` covers exactly the batch's task ids; tasks outside the batch are
  excluded by design, so a later task never invalidates an earlier consent.
- `report_log` is append-only. An amendment is a new entry, never an edit of the sent text.
- `primary_report.exceptions` mirrors the individual admin DMs; it never appears in the
  team channel.
- Self-consent uses `decision: self_consented` and still records the plan version and
  capacity snapshot.

## Rendered body skeleton

````markdown
# Manager Review — {{sprint}}

> Consent record for {{sprint}} ({{sprint_number}}). Admin-only; not posted to the team channel.
> Generated from frontmatter. Updated {{updated_at}}.

## Summary

| Field | Value |
|---|---|
| Sprint | {{sprint}} ({{sprint_number}}) |
| Primary report | {{primary_report.sent_at}} · [thread]({{primary_report.permalink}}) |
| Developers in report | {{developer_count}} |
| Batches | {{batch_count}} ({{accepted_count}} accepted, {{sent_back_count}} sent back, {{open_count}} open) |
| Exceptions | {{exception_count}} |
| Late consents | {{late_count}} |

## Batches

### {{batch.review_id}} — {{batch.developer}} — {{batch.decision}}

| Field | Value |
|---|---|
| Kind / round | {{batch.kind}} / {{batch.round}} |
| Plan version | {{batch.plan_version}} |
| Capacity | {{batch.capacity_snapshot.counts.capacity_hours}}h · planned {{batch.capacity_snapshot.planned.hours}}h · gap {{batch.capacity_snapshot.planned.gap_hours}}h |
| Overload consent | {{batch.capacity_snapshot.overload_consent.consented}} |
| Decision | {{batch.decision}} · {{batch.decided_by}} · {{batch.decided_at}} |
| Late | {{batch.late}} |

#### Tasks

| Task | Hours | Task hash | Decision |
|---|---|---|---|

#### Edits

| At | By | Task | Field | From | To | Plan version after |
|---|---|---|---|---|---|---|

#### Consent

```yaml
{{batch.consent as YAML}}
```

## Report log

### {{entry.kind}} — {{entry.at}} — {{entry.review_id}}

```text
{{entry.text}}
```

## Metrics captured

- Families emitted by this record: `review.*`, `notify.*`, `task.updated`, `task.cancelled`.
- Every decision appends its event through the metrics contract; this file stores no metrics.
````

## Placeholders and example rows

- `{{...}}` are render placeholders resolved from frontmatter; never stored.
- A batch with `decision: null` renders `_Awaiting decision._` in the header and decision row.
- `report_log` text is rendered inside a fenced block, byte-for-byte.
- The sample file `01_Sprints/Sprint-12/planning/manager-review.md` is the reference rendering
  with one accepted batch, one sent-back batch, and one supplemental accepted batch.

## Metrics captured

| Event | Emitted when | Payload |
|---|---|---|
| `review.batch_opened` | a batch section is appended | `review_id`, round, task count, planned hours |
| `review.report_sent` | Mattermost returns a post id | `review_id`, kind, message id |
| `review.accepted` | decision recorded | `review_id`, round, `late`, `consent_wait_hours` |
| `review.edited` | an admin edit is applied | `review_id`, task id, field, old/new hours |
| `review.sent_back` | a send-back is recorded | `review_id`, round, task count |
| `review.escalated` | round cap reached | `review_id`, round, reason |
| `review.expired` | close tick finds an open batch | `review_id`, round |
| `review.late_consent` | decision after sprint start | `review_id`, consent time |
| `review.self_consented` | admin self-consent | `review_id`, developer |
| `task.updated` | edit changes material content | task id, field, plan version |
| `notify.sent` / `notify.failed` | report or nudge DM | ledger key, kind |

## Update and append rules

1. **Open**: append a batch with `decision: null`, the computed `plan_version`, the full
   `capacity_snapshot`, its hash, task hashes, and the report metadata; append the exact
   report text to `report_log`; append `review.batch_opened`.
2. **Edit**: validate the task is in the open batch and the field is a content field; apply,
   increment the draft revision, recompute planned/capacity/plan version, append an `edits`
   row, append an `amendment` report_log entry, bump the batch's current `plan_version`.
3. **Decision**: fill `decision`, `decided_by`, `decided_at`, `notes`, `consent`; set each
   task's decision and draft consent fields in the same transaction; append the decision
   notice to `report_log`.
4. **Send-back**: all batch tasks become `needs_refinement`; `review.refinement_rounds`
   increments; the next batch for the same developer uses round `n+1`.
5. **Supplemental**: a new `review_id` and batch section; never reopen the primary batch.
6. **Expiry**: at the close tick, open batches become `expired`; tasks become `cancelled`
   with `consent_expired`; no consent is fabricated.
7. **Commit**: with the sprint's planning files at each batch open and each decision batch.
   Never post the file to the team channel.
8. **Append-only**: never rewrite a prior batch, a prior `edits` row, or a `report_log` text.

## Validation

The helper validates before and after every write:

1. Frontmatter parses; strict schema; enums for `kind`, `decision`, `task.decision`, `late`.
2. Exactly one `primary_report` entry per sprint; `report_log` has one matching
   `primary_report` entry.
3. Recompute from the draft:
   - `plan_version` over the batch's material tasks plus the capacity payload;
   - `capacity_snapshot_hash` over the canonical snapshot without `computed_at`/`computed_by`;
   - each `task_hash` over the material task object;
   - each `report_log[].sha256` over the stored `text`.
4. Every `tasks[].id` exists in the developer's draft and its state is consistent with the
   decision (`manager_review` before a decision, `approved` after accept, `needs_refinement`
   after send-back, `cancelled` after cancel).
5. `consent.plan_version`, `consent.capacity_snapshot_hash`, and every
   `consent.task_hashes` value match the recomputed values; otherwise `CONSENT_STALE`.
6. Append-only: `batches` and `report_log` prefixes are unchanged; a rewritten prefix is an
   integrity error.
7. Body headings present in order; `report_log` blocks render byte-for-byte.
8. `template_version` equals the installed template.
9. Cross-file: every `dedup_log_ref` in the batch's tasks resolves; every decision has a
   matching draft audit entry; no `late: false` decision has `consent_at` after sprint start.

## Template change rules

- Bump `template_version` for any field, enum, heading, or report-block change.
- Bump `schema_version` only for an incompatible meaning change, with a migration note.
- Existing live files are migrated by `templates migrate`; the helper never silently accepts
  an old shape.
