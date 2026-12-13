---
template: team-metrics
template_version: 1
schema_version: 1
applies_to:
  - "02_Daily_Reports/team-metrics/<mattermost_username>.yaml"
  - "01_Sprints/<Sprint_Name>/planning/metrics-snapshot.yaml"
  - "01_Sprints/<Sprint_Name>/planning/team-digest.yaml"
  - "02_Daily_Reports/team-metrics/fault-proposals.yaml"
canonical: yaml
writer: metrics helper
audience: admin, agent
---

# Artifact contract — Team Metrics

> **This is an artifact contract, not a fill-in form.** The deterministic metrics helper owns
> all three files. Developers never write here; managers read through queries and reports.
> Town-square receives a fixed, totals-only digest from the same read — never a row, a name,
> or a vault reference. Every value is an enum, a number, a boolean, an ISO timestamp, or a
> list of ids — never free text.

## Purpose

The private, per-developer process record, the immutable per-sprint snapshot, and the
manager-only fault proposal ledger. Together they back the manager report table, the daily
management report, the developer self-view, and the manager queries. They are not a
performance score, a ranking, or a surveillance log.

## Relationship to the live files

| Artifact | Path | Canonical? | Written |
|---|---|---|---|
| Per-user metrics log | `02_Daily_Reports/team-metrics/<user>.yaml` | yes, semantically append-only | at each workflow transition, same lock/commit as the draft audit; the series section once per close |
| Sprint snapshot | `01_Sprints/<Sprint>/planning/metrics-snapshot.yaml` | yes, immutable once written | once by the 00:05 close tick |
| Team-digest ledger | `01_Sprints/<Sprint>/planning/team-digest.yaml` | yes, append-only deliveries | once per 12:00 digest attempt: sent, failed or adopted; a dry run writes nothing |
| Fault proposal ledger | `02_Daily_Reports/team-metrics/fault-proposals.yaml` | yes, append-only history | at proposal, decision, correction, or retraction |

Related live files: `drafts/<developer>.md` (audit is the replay source), `planning/manager-review.md`,
`planning/carry-over-review.md`, `planning/notifications.yaml`.

This template is a **contract**, not a seed file: there is no "copy and fill" path. The helper
recomputes the shapes below and validates them before writing.

## Per-user metrics log

Path: `02_Daily_Reports/team-metrics/<mattermost_username>.yaml`

```yaml
schema_version: 1
template_version: 1
developer: "jane.doe"
display_name: "Jane Doe"
aliases: []                      # previous usernames, oldest first
created_at: "2026-12-01T00:07:12+03:30"
updated_at: "2026-12-08T00:07:12+03:30"
events:
  - event_id: "Sprint-12:jane.doe:review.accepted:1"
    event: "review.accepted"
    at: "2026-12-02T10:14:00+03:30"   # transition time, never append time
    sprint: "Sprint-12"
    sprint_number: 12
    subject: "jane.doe"
    actor: "alice.admin"
    actor_role: "manager"             # developer | peer | manager | agent | scheduler | system
    task_id: null                     # set when task-scoped
    pair_id: null                     # links the two sides of a peer event
    payload:
      review_id: "Sprint-12:jane.doe:R1"
      round: 1
      decision: "accepted"
      late: false
      consent_wait_hours: 3.2
```

Rules:

- `events` is semantically append-only. The helper rewrites the file atomically under
  `02_Daily_Reports/team-metrics/.locks/<user>.lock`; an append is idempotent by `event_id`.
- `event_id` is deterministic: `<sprint>:<subject-or-team>:<event>:<occurrence-key>`.
  A duplicate `event_id` is a silent no-op.
- One file per current Mattermost username. A rename migrates the file and appends the old
  name to `aliases`; a departed developer's file is frozen.
- `payload` values are enums, integers, booleans, ISO timestamps, or lists of ids.
- No titles, notes, blocker reasons, scope notes, or error strings.

## Per-person series

Path: the same per-user log, in the optional top-level `series` list.

```yaml
series:
  - point_id: "Sprint-12:jane.doe:12"   # deterministic: <sprint>:<developer>:<number>
    sprint: "Sprint-12"
    sprint_number: 12
    closed_at: "2026-12-08T00:07:12+03:30"
    tasks_planned: 7
    tasks_done: 4
    committed_hours: 58
    delivered_hours: 32.5
    merged_mrs: 2                       # null when no close-time GitLab read exists
    self_decisions: 1
    refusals: 0
```

Rules:

- One point per person per sprint, written at close right after the snapshot. The id is
  deterministic, so a re-run is a silent no-op; a duplicate `point_id` is refused.
- Counts and sums only. Never a ratio, a percentage, an average, a trend or a comparison;
  ratios are computed at render time from the counts.
- `merged_mrs` is `null` until a close-time GitLab read supplies it; the row renders `—`.
  `tasks_done` and `delivered_hours` are `null` when the close-time Jira read failed, exactly
  like the snapshot's `tasks_done_from_jira`.
- `prune` removes events but never a point. The series is **not** subject to
  `metrics.retention_sprints`: the growth ladder must be derivable after the 12-sprint
  event retention has rolled over.
- Optional on read: a log written before the series existed reads as `series: []` and gains
  the section on its next write. Nothing is recalculated and no historical point is
  backfilled. The additive section does not bump `template_version`, because an absent
  section is a valid empty state rather than a migration.

## Sprint snapshot

Path: `01_Sprints/<Sprint_Name>/planning/metrics-snapshot.yaml`

```yaml
schema_version: 1
template_version: 1
sprint: "Sprint-12"
sprint_number: 12
start_date: "2026-11-28"
end_date: "2026-12-08"
method: "scrum"
timezone: "Asia/Tehran"
generated_at: "2026-12-08T00:07:12+03:30"
generated_by: "nabat-scrum-agent"
event_count: 412
jira_read: "ok"                  # ok | failed
gitlab_read: "ok"                # ok | failed | skipped
team:
  developers: 5
  capacity_hours: 315
  planned_hours: 301
  tasks_planned: 34
  tasks_written: 31
  tasks_cancelled: 2
  tasks_carried_in: 7
  tasks_carried_out: 9
  tasks_done_from_jira: 18
  delivered_hours: 118
  merged_mrs: 6
  self_decisions: 1
  intake_late: 1
  intake_deadline_missed: 1
  intake_reminders: 12
  review_rounds: 6
  review_send_backs: 2
  review_edits: 3
  review_escalations: 0
  review_late_consents: 1
  review_consent_wait_hours_total: 41.5
  peer_created: 4
  peer_accepted: 3
  peer_countered: 1
  peer_declined: 0
  peer_expired: 0
  peer_overridden: 0
  peer_response_hours_total: 19.0
  adhoc_created: 2
  adhoc_approved: 2
  adhoc_sent_back: 0
  adhoc_cancelled: 0
  carry_candidates: 11
  carry_unclarified: 2
  carry_changes_approved: 3
  carry_review_missed: false
  write_succeeded: 31
  write_failed: 2
  write_partial: 0
  write_stuck: 0
  write_gated: 0
  notify_sent: 40
  notify_failed: 1
  notify_skipped: 3
  faults_recorded: 0
  system:
    late_ticks: 0
    catchups: 0
    permission_denials: 0
    write_failures: 2
    metrics_sync_failures: 0
developers:
  - developer: "jane.doe"
    display_name: "Jane Doe"
    capacity_hours: 63
    planned_hours: 58
    tasks_planned: 7
    tasks_written: 6
    tasks_cancelled: 0
    tasks_carried_in: 1
    tasks_carried_out: 1
    tasks_done_from_jira: 4
    delivered_hours: 26
    merged_mrs: 2
    self_decisions: 0
    intake_submitted_at: "2026-11-27T14:10:00+03:30"
    intake_lead_hours: 33.8
    intake_late: false
    intake_reminders: 1
    intake_deadline_missed: false
    review_rounds: 2
    review_send_backs: 1
    review_edits: 0
    review_escalations: 0
    review_late_consents: 0
    review_consent_wait_hours_total: 6.4
    peer_created: 1
    peer_accepted: 1
    peer_countered: 0
    peer_declined: 0
    peer_expired: 0
    peer_overridden: 0
    peer_response_hours_total: 3.0
    adhoc_created: 0
    adhoc_approved: 0
    adhoc_sent_back: 0
    adhoc_cancelled: 0
    carry_candidates: 3
    carry_unclarified: 1
    carry_changes_approved: 1
    carry_review_missed: false
    write_succeeded: 6
    write_failed: 0
    write_partial: 0
    write_stuck: 0
    write_gated: 0
    notify_sent: 8
    notify_failed: 0
    notify_skipped: 1
    faults_recorded: 0
    source_events:
      count: 84
      first_event_id: "Sprint-12:jane.doe:intake.started:1"
      last_event_id: "Sprint-12:jane.doe:task.done:jane.doe-T3"
```

Rules:

- Written once by the close tick, after the registry completes the sprint and before the
  tick's single commit. Immutable once written; a second write returns
  `SNAPSHOT_ALREADY_WRITTEN`. A sprint with zero events writes no snapshot.
- Stores counts and sums only; ratios (utilization, averages) are computed at render time.
- `delivered_hours` is the sum of the estimates of the tasks the close-time Jira read marked
  done; `merged_mrs` is the close-time GitLab read of MRs authored by the developer and
  merged inside the sprint window, and is `null` when the read was skipped or failed.
- `gitlab_read` records that read: `skipped` when no project scope is configured (no
  network call), `failed` when GitLab was unavailable (the snapshot is still written and the
  count is `null`), and `ok` when the count is real — zero merged MRs then renders `0`, never
  `—`.
- `tasks_done_from_jira` is the single Jira read at close. If Jira is unavailable,
  `jira_read: failed`, the field is `null`, no `task.done` events are emitted, and the
  snapshot is still written.
- Team totals are stored even though they are summable, so historical reports render
  identically after a prune.

## Fault proposal ledger

Path: `02_Daily_Reports/team-metrics/fault-proposals.yaml` — manager-only; never pruned.

```yaml
schema_version: 1
template_version: 1
proposals:
  - proposal_id: "Sprint-12:jane.doe:commitment_pattern"
    subject: "jane.doe"
    type: "commitment_pattern"     # commitment_pattern | responsiveness_pattern | peer_pattern
    proposed_at: "2026-12-02T12:00:00+03:30"
    deadline_at: "2026-12-04T12:00:00+03:30"
    current_state: "recorded"      # proposed | recorded | dismissed | expired | corrected | retracted
    current_severity: "low"        # low | medium | high
    cooldown_until_sprint: null
    evidence:
      consecutive_sprints: 2
      sprint_ids: ["Sprint-11", "Sprint-12"]
      occurrence_count: 2
      task_ids: ["jane.doe-T3", "jane.doe-T7"]
      reminder_keys: []
      peer_request_ids: []
    history:
      - { at: "2026-12-02T12:00:00+03:30", state: "proposed", by: "agent" }
      - { at: "2026-12-02T15:41:00+03:30", state: "recorded", by: "alice.admin", severity: "low", reason_code: null }
      - { at: "2026-12-05T09:20:00+03:30", state: "corrected", by: "bob.admin", severity: "low", reason_code: null, corrects_event_id: "Sprint-12:jane.doe:fault.recorded:1" }
```

Rules:

- `current_state` and `current_severity` are derived from the latest `history` entry.
- A dismissal `reason_code` is `not_a_fault | insufficient_evidence | already_addressed | manager_discretion`.
- If the ledger cannot be written, the proposal DM is not sent; the next daily run retries.
- `fault.recorded` and `fault.corrected`/`fault.retracted` are mirrored into the subject's
  metrics log; `fault.proposed` and `fault.dismissed` never are.
- The only admin who is also the subject expires the proposal; there is no self-decision.

## Event envelope

Every event has exactly these top-level fields:

`schema_version`, `event_id`, `event`, `at`, `sprint`, `sprint_number`, `subject`, `actor`,
`actor_role`, `task_id`, `pair_id`, `payload`.

Families: `sprint.*`, `intake.*`, `review.*`, `task.*`, `peer.*`, `adhoc.*`, `carry.*`,
`jira.write.*`, `notify.*`, `fault.*`, `system.*`, `metrics.*`. The names and payloads are
fixed by the owning ticket; this template adds none.

## Metrics captured

| Artifact | Captures | Read by |
|---|---|---|
| Per-user log | every transition listed in the event catalogue: `intake.*`, `review.*`, `task.*`, `peer.*`, `adhoc.*`, `carry.*`, `jira.write.*`, `notify.*`, `fault.recorded/corrected/retracted`, `system.*`; plus one series point per closed sprint | manager queries, daily report, self-view, the growth ladder |
| Sprint snapshot | per-developer and team roll-ups of the above, once per closed sprint | historical reports, trend counts |
| Fault ledger | proposals, decisions, corrections, retractions, evidence | admins only |

Rendering rules:

- Manager review primary report: counter table plus an admin-only pending-proposals section.
- Leadership digest (`metrics daily`): team totals, the full per-developer table ordered by
  username (planned, done, committed hours, delivered hours, merged MRs), crossed signals,
  and count-level self-consent/refusal lines. No delta, ranking, trend or "who improved".
- Town-square digest (`metrics digest`): aggregate team totals only, above a floor of three
  active developers (anyone with a Draft or a metrics event in the sprint), with no name,
  per-person count, ranking, average, adjective, sub-group count or vault reference; skipped
  on a non-working day, when empty, or below the floor. The team renderer is never handed the
  per-person rows.
- `my metrics`: the caller's own counters and recorded faults; dismissed proposals never appear.
- Manager queries: DM only.
- A failed team post is a ledgered failure, DMed to the admins with the channel and the fix,
  and retried. There is no management-channel fallback.

## Rendered bodies (Persian)

The person-facing renders are fixed Persian templates owned by the helper; the
model composes none of them. Names, numbers and enum values stay Latin inside
them, and the team renderer is never handed a per-person row.

Town-square (`metrics digest`) — aggregate totals only, above the floor:

```text
🌱 **{sprint} · روز {day} از {days} · {days_remaining} روز باقی‌مانده**
تعهد: {committed_tasks} تسک · انجام‌شده: {done_tasks} تسک
ساعت تعهد: {committed_hours} · ساعت تحویل‌شده: {delivered_hours} · ساعت باقی‌مانده: {remaining_hours}
افزوده‌شده: {added_tasks} · منتقل‌شده: {carried_tasks}
جمع تیمی برای {active_developers} توسعه‌دهنده فعال؛ هیچ عدد فردی در این کانال منتشر نمی‌شود.
```

Leadership digest (`metrics daily`) — the full per-developer table, unranked:

```text
## متریک‌های تیم (مدیریتی)

اسپرینت {sprint} · {active_developers} توسعه‌دهنده · مرتب بر اساس نام کاربری؛ بدون رتبه‌بندی، بدون مقایسه و بدون روند.

| نام کاربری | برنامه‌ریزی‌شده | انجام‌شده | ساعت تعهد | ساعت تحویل | MR ادغام‌شده |
|---|---|---|---|---|---|
جمع تیم: {committed_tasks} تسک تعهد · {done_tasks} تسک انجام‌شده · ساعت باقی‌مانده {remaining_hours}
```

Pending fault proposals (manager review, admin-only):

```text
## پیشنهادهای ایراد در انتظار

_فقط ادمین._

| پیشنهاد | موضوع | نوع | شدت | شواهد | مهلت |
|---|---|---|---|---|---|
```

An empty section renders `—`; human prose writes «هیچ». The renderer, not this
document, owns the words; this block records only the shape the team sees.

## Update and append rules

1. **Append at transition**: the helper writes the metrics event in the same lock/commit as
   the workflow transition and its audit entry. A metrics failure never rolls back the
   transition; `metrics sync` replays the audit event exactly once.
2. **Idempotent append**: retries and catch-up ticks reuse the same deterministic `event_id`;
   a duplicate is a no-op.
3. **Snapshot once**: the close tick writes the snapshot after all close events; a second
   write is refused. No edits after close.
4. **Series once**: the same close appends one point per developer row. The deterministic
   `point_id` makes a re-run a no-op; the series is never rewritten and never backfilled.
5. **Ledger append**: proposal, decision, correction, and retraction append `history` rows;
   `current_*` fields move forward. The ledger is never pruned.
6. **Prune**: `metrics prune` keeps the current sprint plus the last 12 closed sprints of
   events. It never touches snapshots, the series or the ledger, and never backfills history.
7. **Corrections** are new events with `corrects_event_id`; the latest correction wins at
   render time. A recorded fault is disclosed once to the subject with its correction path.

## Validation

The helper validates before and after every write:

1. YAML parses; strict schema; `schema_version`/`template_version` present and supported.
2. Envelope: exactly the listed top-level fields; `event` is in the catalogue; `actor_role`
   is a known role; `payload` has only enum/number/boolean/timestamp/id-list values.
3. `event_id` matches `<sprint>:<subject-or-team>:<event>:<occurrence-key>` and is unique in
   the file.
4. No free text: reject strings outside the enum tables, except ids and timestamps.
5. Snapshot: every developer row exists in the roll-up, every counter is a non-negative
   integer or a sum, `jira_read: failed` implies `tasks_done_from_jira: null`, a
   `gitlab_read` of `failed` or `skipped` implies `merged_mrs: null`, and the snapshot is
   byte-identical on a re-read.
6. Series: exactly the series fields, deterministic `point_id`, an ISO `closed_at`, counts and
   sums only (no ratio key), nullable `delivered_hours`/`merged_mrs`, one point per
   sprint/developer, and its `sprint` resolves.
7. Ledger: `current_state`/`current_severity` equal the latest history row; evidence ids
   resolve in the metrics logs and drafts; no proposal about the sole admin is `recorded`.
8. Cross-file: every `review.*` event resolves to a batch in `manager-review.md`; every
   `carry.*` event resolves to a proposal; every `task.*` event resolves to a draft audit;
   every `fault.recorded` has one ledger row and one DM.
9. `template_version` equals the installed template; older files migrate through `templates
   migrate` before any append.

## Template change rules

- Bump `template_version` for any field, enum, event family, or heading change that an older
  reader could misread.
- An **additive optional section** that an absent file reads as empty (like `series`) does not
  bump the version: requiring a migration for a section the helper fills on the next write
  would break the slice contract's "no mandatory vault migration". The reader and the strict
  verifier accept both shapes.
- Bump `schema_version` only for an incompatible meaning change, with a migration note.
- A snapshot's `template_version` is frozen with it: never migrate a closed snapshot, render
  it with its recorded version.
