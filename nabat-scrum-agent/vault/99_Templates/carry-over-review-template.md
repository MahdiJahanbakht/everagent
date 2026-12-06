---
template: carry-over-review
template_version: 1
schema_version: 1
applies_to: "01_Sprints/<Sprint_Name>/planning/carry-over-review.md"
canonical: frontmatter
writer: carry helper
audience: admin, agent
---

# Artifact contract — Carry-Over Review

> **This is an artifact contract, not a fill-in form.** The carry helper opens the file two
> working days before the close tick, records one candidate per unfinished written task, and
> renders the body from the frontmatter. The file lives in the **closing** sprint.

## Purpose

The canonical record of what happens to unfinished work: the candidate list, the per-developer
clarification replies, the estimate proposals, the admin decisions, the Jira apply result, the
unmatched items, and the import into the successor sprint's drafts. Jira carry itself is
automatic; only an estimate change needs approval.

## Relationship to the live file

| Item | Value |
|---|---|
| Live path | `01_Sprints/<Closing_Sprint>/planning/carry-over-review.md` |
| Canonical data | YAML frontmatter |
| Generated data | Markdown body (`report_log` text is rendered verbatim, never rewritten) |
| Written by | `carry` helper only, under `planning/.locks/carry-over-review.lock` |
| Read by | admins, agent; the developer sees only their own DM and the resulting draft |
| Related live files | the successor sprint's `drafts/<developer>.md`, the closing sprint's `planning/manager-review.md`, `planning/dedup-log.md`, `02_Daily_Reports/team-metrics/<user>.yaml` |
| Jira source of truth | the issue's `Nabat-Estimate` / `Nabat-Remaining` / `Nabat-Reviewed` description block |

The report is posted once at the open, amended as replies arrive, and consolidated at 09:00
on the last working day. The file is not a report generator: it records the decisions.

## Canonical frontmatter

```yaml
schema_version: 1
template_version: 1

sprint: "Sprint-11"                 # the closing sprint
sprint_number: 11
timezone: "Asia/Tehran"
opened_at: "2026-11-25T09:00:00+03:30"
closed_at: null
close_tick: "2026-11-28T00:05:00+03:30"

report:
  message_id: "..."
  permalink: "..."
  channel_id: "..."
  opened_sha256: "sha256:..."
  decision_open_at: "2026-11-27T09:00:00+03:30"
  decision_open_message_id: "..."

candidates:
  - task_id: "jane.doe-T3"
    jira_key: "PROJ-142"
    assignee: "jane.doe"
    title: "Add SSO callback validation"
    original_hours: 6
    last_known_remaining: 4
    jira_status_category: "In Progress"   # To Do | In Progress | In Review | Done | other
    jira_status: "In Progress"
    flags: []                              # needs_assignee | closed | moved_sprint | no_draft
    source_sprint: "Sprint-11"

proposals:
  - task_id: "jane.doe-T3"
    kind: "reduced"                        # valid | reduced | extend | blocked | scope_changed
    original_hours: 6
    last_known_remaining: 4
    proposed_remaining: 3
    progress_note: "state validation merged"
    blocked_reason: null
    scope_note: null
    source: "developer"                    # developer | admin
    supplied_by: null
    verbatim_reply: "jane.doe-T3: remain 3 reduced; done state validation merged"
    replied_at: "2026-11-25T10:12:00+03:30"
    proposal_version: "sha256:..."
    decision: "approved"                   # approved | modified | rejected | cancelled | not_approved | none
    decided_by: "alice.admin"
    decided_at: "2026-11-25T11:00:00+03:30"
    apply_status: "applied"                # none | pending | applied | failed | skipped
    applied_at: "2026-11-25T11:01:00+03:30"
    late: false
    last_error: null

unmatched:
  - jira_key: "PROJ-177"
    summary: "Legacy import cleanup"
    reason: "needs_vault_link"             # needs_vault_link | needs_assignee | closed | moved_sprint
    flagged_at: "2026-11-25T09:00:00+03:30"

imports:                                   # one entry per successor-sprint import pass
  - sprint: "Sprint-12"
    imported_at: "2026-11-28T00:08:00+03:30"
    tasks:
      - task_id: "jane.doe-T4"             # new id in the successor draft
        old_task_id: "jane.doe-T3"
        jira_key: "PROJ-142"
        status: "imported"                 # imported | deferred | failed | skipped
        carry_status: "applied"

report_log:                                # append-only; exact Mattermost text
  - at: "2026-11-25T09:00:00+03:30"
    kind: "opened"                         # opened | amendment | decision_open | closed
    sha256: "sha256:..."
    text: |
      <exact Markdown sent to the management channel>

audit: []                                  # seq, at, by, role, action, task_id, detail

created_at: "2026-11-25T09:00:00+03:30"
updated_at: "2026-11-28T00:08:00+03:30"
```

### Field rules

- A candidate exists for every written task that is not Done at the open. A task that closes
  before the decision is marked `closed` and is not carried.
- A developer with no reply keeps `last_known_remaining`; the proposal stays `unclarified` or
  is absent, never invented.
- `original_hours` is immutable. Only `proposed_remaining` changes.
- `kind: blocked` changes no hours. `kind: scope_changed` is routed to cancel + fresh intake,
  never applied as an estimate edit.
- `decision` is per task; `approve <developer>` and `approve all` are shortcuts that still
  record one row per task.
- `late: true` when a decision lands after the close tick; it is applied as a late carry edit.
- `unmatched` items are manager-only until an admin links them; they are not counted in
  anyone's capacity.
- `imports` records the successor-draft split so a deferred import is visible, not silent.

## Rendered body skeleton

````markdown
# Carry-Over Review — {{sprint}}

> Closing sprint {{sprint}} ({{sprint_number}}). Opened {{opened_at}}; close tick {{close_tick}}.
> Admin-only; never posted to the team channel.

## Summary

| Field | Value |
|---|---|
| Candidates | {{candidate_count}} |
| Awaiting clarification | {{unclarified_count}} |
| Decidable proposals | {{proposed_count}} |
| Approved changes | {{approved_count}} |
| Unmatched | {{unmatched_count}} |
| Imported into | {{imported_sprint}} |

## Candidates

| Task | Jira | Assignee | Original | Last known | Status | Flags |
|---|---|---|---|---|---|---|

## Proposals

| Task | Kind | Original | Last known | Proposed | Source | Replied | Decision | Apply |
|---|---|---|---|---|---|---|---|---|

### Progress notes

**{{task_id}}** — {{progress_note}}  
Blocked: {{blocked_reason}} · Scope: {{scope_note}}

## Unmatched

| Jira | Summary | Reason | Flagged |
|---|---|---|---|

## Imports

| Successor | Imported at | Old task | New task | Jira | Status |
|---|---|---|---|---|---|

## Report log

### {{entry.kind}} — {{entry.at}}

```text
{{entry.text}}
```

## Audit

| Seq | At | By | Role | Action | Task | Detail |
|---|---|---|---|---|---|---|

## Metrics captured

- Families emitted by this record: `carry.*`, `task.carried_in`, `task.carried_out`,
  `jira.write.*`, `notify.*`.
- The record stores no metrics; the metrics log is appended by the helper at each transition.
````

## Placeholders and example rows

- `{{...}}` are render placeholders resolved from frontmatter; never stored.
- `_None._` renders for an empty section; a candidate without a proposal renders `—` in the
  proposal table.
- The sample `01_Sprints/Sprint-11/planning/carry-over-review.md` is the reference rendering
  with one applied reduction, one rejected/blocked item, one unclarified item, and one
  unmatched issue.

## Metrics captured

| Event | Emitted when | Payload |
|---|---|---|
| `task.carried_out` | close tick finds a written task not Done | task id, origin, hours |
| `task.carried_in` | a carried task is imported into the successor draft | old/new task id, Jira key, hours |
| `carry.review_opened` | the file opens and the report is sent | candidate count, developer count |
| `carry.clarification_received` | a developer reply is recorded | task id, kind, source |
| `carry.unclarified` | the reply deadline passes | task id, last known hours |
| `carry.proposal_decided` | an admin decision is recorded | task id, decision, late |
| `carry.applied` / `carry.apply_failed` | the Jira update returns | task id, Jira key, attempt |
| `carry.cancelled` | a blocked/scope change is cancelled | task id, reason class |
| `notify.sent` / `notify.failed` | a carry DM or report | ledger key, kind |

Free text (`progress_note`, `blocked_reason`, `scope_note`) is archived here and shown to the
manager, but never enters the metrics log.

## Update and append rules

1. **Open**: create the file, record every candidate, post the report, append the `opened`
   `report_log` entry, append `carry.review_opened`.
2. **Reply**: append or update that task's proposal, then append an `amendment` report_log
   entry. A reply that only asks a question is relayed and changes nothing.
3. **Decision open**: at 09:00 on the last working day, append the consolidated block; it
   lists every decidable proposal, every unclarified task, and every unmatched candidate.
4. **Decision**: fill `decision`, `decided_by`, `decided_at`; for `approve`/`modify`, apply
   the Jira update immediately (description block + `Nabat-Carry:` comment), then set
   `apply_status`; for `reject`, keep the last known remaining.
5. **Late decision**: after the close tick, apply as a late carry edit, set `late: true`, and
   record the flag.
6. **Import**: once the successor exists, append an `imports` entry and write the carried task
   into the successor draft. A missing successor leaves `status: deferred` with
   `awaiting_next_sprint`.
7. **Close**: at the close tick, `closed_at` is set; undecided proposals become
   `not_approved`; the report log gets a `closed` entry.
8. **Append-only**: candidates, proposals, imports, audit, and report text are never rewritten
   after the fact; corrections are new audit entries.

## Validation

The helper validates before and after every write:

1. Frontmatter parses; strict schema; enums for `kind`, `decision`, `apply_status`,
   `source`, `reason`.
2. `proposal_version` recomputes from `task_id`, `jira_key`, `last_known_remaining`, `kind`,
   `proposed_remaining`, and `source`; a mismatch blocks the decision with `STALE_PROPOSAL`.
3. `report_log[].sha256` matches the stored text.
4. Append-only prefixes of `proposals`, `imports`, `audit`, and `report_log` are unchanged.
5. Cross-file:
   - every `candidates[].task_id` exists in the closing sprint's draft and is `written`;
   - every applied proposal has a matching `carry.*` audit entry and a Jira description block;
   - every imported task exists in the successor draft with `origin: carried` and the same
     Jira key;
   - no proposal is applied twice (`apply_status: applied` is terminal).
6. No `scope_changed` is applied as an estimate edit; it must point to a cancellation.
7. `template_version` equals the installed template.

## Template change rules

- Bump `template_version` for any field, enum, heading, or report-block change.
- Bump `schema_version` only for an incompatible meaning change, with a migration note.
- The closing sprint's record is immutable after the sprint completes; a later correction is a
  new audit entry or a separate post-approval edit, never a rewrite.
