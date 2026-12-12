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

> **This is an artifact contract, not a fill-in form.** `review open` creates the
> file, appends one batch section per consent cycle, and `review accept` records
> the decision. The Markdown body is rendered from the frontmatter; the exact
> report text sent to Mattermost is stored in `report_log` verbatim.

## Purpose

One append-only consent record per sprint: the primary manager report, every
per-developer review batch (primary, supplemental, ad-hoc, late), the exact
report text, exceptions, and the consent bundle that binds a decision to a plan
version, capacity snapshot, and task hashes. It is admin-only and is never
posted to the team channel.

A supplemental batch never reopens the primary. A second primary report for the
same sprint is refused.

## Relationship to the live file

| Item | Value |
|---|---|
| Live path | `01_Sprints/<Sprint_Name>/planning/manager-review.md` |
| Canonical data | YAML frontmatter |
| Generated data | Markdown body; `report_log` text is rendered verbatim, never rewritten |
| Written by | `review open`, `review accept`, `review accept-all` under the record lock |
| Read by | admins, agent |
| Related live files | `drafts/<developer>.md`, `planning/exemptions.yaml`, `planning/dedup-log.md` |
| Message source of truth | the Mattermost `message_id`/`permalink`; the text copy here preserves what was sent |

## Canonical frontmatter

```yaml
schema_version: 1
template_version: 1

sprint: "Sprint-12"
sprint_number: 12
timezone: "Asia/Tehran"

primary_report:
  sent_at: "2026-11-25T09:00:00+03:30"
  send_at: "2026-11-25T09:00:00+03:30"
  message_id: "..."
  permalink: "https://mattermost.example/..."
  channel_id: "..."
  body_sha256: "sha256:..."
  exceptions:
    - developer: "priya.patel"
      kind: "not_ready"             # not_ready | zero_capacity | capacity_pending |
                                    # unregistered | dedup_escalation |
                                    # overload_missing | round_cap | late_batch |
                                    # fault_proposal
      detail: "تسک priya.patel-T1 هنوز در وضعیت drafting است"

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
        decision: "accepted"        # pending | accepted | sent_back | cancelled | expired
    report:
      sent_at: "2026-11-25T09:00:00+03:30"
      message_id: "..."
      permalink: "..."
      body_sha256: "sha256:..."
    decision: "accepted"            # null | accepted | edited | sent_back | escalated |
                                    # cancelled | expired | self_consented
    state: "closed"                 # open | overload_consent_required | escalated | closed
    decided_by: "alice.admin"
    decided_at: "2026-11-25T10:14:00+03:30"
    notes: null
    late: false
    consent_at: null                # when the decision was recorded
    sprint_started_at: null         # start date 00:05, the late-consent boundary
    edits: []
    escalation:
      at: null
      reason: null                  # round_cap | null
    consent:
      plan_version: "sha256:..."
      capacity_snapshot_hash: "sha256:..."
      task_hashes:
        "jane.doe-T1": "sha256:..."

report_log:                         # append-only; one entry per sent report
  - review_id: "Sprint-12:primary"
    at: "2026-11-25T09:00:00+03:30"
    kind: "primary_report"          # primary_report | supplemental_report | amendment |
                                    # decision_notice
    sha256: "sha256:..."
    text: |
      <exact Markdown sent to Mattermost>

created_at: "2026-11-25T09:00:00+03:30"
updated_at: "2026-11-26T11:00:00+03:30"
```

## Field rules

- `batches` is append-only at the section level. A batch is created with
  `decision: null`, `decided_by: null`, `consent: null`; a decision fills those
  fields and never rewrites a prior section.
- `capacity_snapshot` is the full computed snapshot; it is immutable once
  attached to a batch. `capacity_snapshot_hash` is the hash of the canonical
  capacity payload (no `computed_at`, `computed_by`, `per_day`, or consent
  record).
- `consent.task_hashes` covers exactly the batch's task ids. Tasks outside the
  batch are excluded by design, so a later task never invalidates an earlier
  consent.
- `report_log` is append-only. An amendment is a new entry, never an edit of the
  sent text.
- `primary_report.exceptions` mirrors the individual admin DMs; exceptions never
  appear in the team channel.
- A developer with no tasks is `ready — no tasks`: no batch and no decision row.
- `accept` approves every task in the batch and records the consent bundle.
  There is no auto-approval.

## Rendered body skeleton

````markdown
# بازبینی مدیر — {{sprint}}

> سند تأیید برای {{sprint}} ({{sprint_number}}). فقط برای ادمین؛ در کانال تیم منتشر نمی‌شود.
> از روی frontmatter ساخته شده است. آخرین به‌روزرسانی {{updated_at}}.

## خلاصه

| عنوان | مقدار |
|---|---|
| اسپرینت | {{sprint}} ({{sprint_number}}) |
| گزارش اصلی | {{primary_report.sent_at}} · [thread]({{primary_report.permalink}}) |
| توسعه‌دهندگان در گزارش | {{developer_count}} |
| دسته‌ها | {{batch_count}} ({{accepted_count}} تأییدشده، {{sent_back_count}} بازگشتی، {{open_count}} باز) |
| استثناها | {{exception_count}} |
| تأییدهای دیرهنگام | {{late_count}} |

## دسته‌ها

### {{batch.review_id}} — {{batch.developer}} — {{batch.decision}}

| عنوان | مقدار |
|---|---|
| نوع / دور | {{batch.kind}} / {{batch.round}} |
| نسخه برنامه | {{batch.plan_version}} |
| ظرفیت | {{batch.capacity_snapshot.counts.capacity_hours}}h · برنامه‌ریزی‌شده {{batch.capacity_snapshot.planned.hours}}h · فاصله {{batch.capacity_snapshot.planned.gap_hours}}h |
| تأیید اضافه‌بار | {{batch.capacity_snapshot.overload_consent.consented}} |
| تصمیم | {{batch.decision}} · {{batch.decided_by}} · {{batch.decided_at}} |
| دیرهنگام | {{batch.late}} |

#### تسک‌ها

| تسک | ساعت | هش تسک | تصمیم |
|---|---|---|---|

#### ویرایش‌ها

| زمان | توسط | تسک | فیلد | از | به | نسخه برنامه پس از ویرایش |
|---|---|---|---|---|---|---|

#### تأیید

```yaml
{{batch.consent as YAML}}
```

## گزارش ارسال

### {{entry.kind}} — {{entry.at}} — {{entry.review_id}}

```text
{{entry.text}}
```

## متریک‌های ثبت‌شده

- خانواده‌های ثبت‌شده در این سند: `review.*`، `notify.*`، `task.updated`، `task.cancelled`.
- هر تصمیم رویداد خود را از مسیر متریک ثبت می‌کند؛ این فایل هیچ متریکی ذخیره نمی‌کند.
````

## Report shape sent to the management channel

1. Header: sprint, dates, method, report time, developer count, task/hour/
   capacity totals, overload and not-ready counts.
2. Per-developer block: capacity snapshot line, consent status and round, the
   task table (id/title/hours/origin/dedup/flags), and one decision line.
3. Flags: `overload`, `dedup`, `late_intake`, `carried`, `self_consented`,
   `fault_proposal`.
4. Exceptions: one line per not-ready developer, naming the individual admin DM.
5. The six decision commands and the sprint-start consent deadline:
   `accept <developer>` · `accept all` · `edit <task-id> <field> <value>` ·
   `send-back <developer> <note>` · `cancel <task-id> <reason>` · `status`.

## Send moment

- The last active developer becomes ready: post immediately when the sprint-local
  time is 08:00–19:00; otherwise the stored `send_at` is 09:00 the next day and
  nothing is posted early.
- Fallback: 12:00 on the last working day before sprint start, with the ready
  subset. Every not-ready developer becomes an exception and gets an individual
  admin DM.
- If nobody is ready, a short notice is posted and no batch opens.

## Update and append rules

1. **Open**: append a batch with `decision: null`, the computed `plan_version`,
   the full `capacity_snapshot`, its hash, task hashes, and the report metadata;
   append the exact report text to `report_log`.
2. **Accept**: verify the stored bundle; fill `decision: accepted`,
   `decided_by`, `decided_at`, `consent`; approve every batch task and clear the
   Draft's `review.open_batch` in the same transaction.
3. **Supplemental**: a new `review_id` and batch section; never reopen the primary.
4. **No second primary**: `review open` refuses a second primary report for the
   sprint. A later-ready developer gets a supplemental batch.
5. **Commit**: with the sprint's planning files at each batch open and each
   decision. Never post this file to the team channel.
6. **Append-only**: never rewrite a prior batch, a prior `edits` row, or a
   `report_log` text.

## Validation

1. Frontmatter parses; enums for `kind`, `decision`, `task.decision`.
2. Exactly one `primary_report` per sprint; `report_log` has one matching
   `primary_report` entry.
3. Recompute `plan_version` over the batch's material tasks plus the capacity
   payload; recompute `capacity_snapshot_hash` over that canonical capacity
   payload (the same value `plan.consent_bundle` returns as `capacity_hash`);
   recompute every `task_hash`.
4. Every `tasks[].id` exists in the developer's Draft and its state is
   consistent with the decision (`manager_review` before a decision, `approved`
   after accept).
5. A consent mismatch is `CONSENT_STALE` (`STALE_PLAN` at the command layer);
   nothing is approved and the reviewer must re-run `review open`.
6. `report_log` text matches its `sha256`.
7. Append-only: `batches` and `report_log` prefixes are unchanged.

## Template change rules

- Bump `template_version` for any field, enum, heading, or report-block change.
- Bump `schema_version` only for an incompatible meaning change, with a
  migration note.
