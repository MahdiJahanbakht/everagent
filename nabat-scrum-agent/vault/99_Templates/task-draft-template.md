---
template: task-draft
template_version: 1
schema_version: 1
applies_to: "01_Sprints/<Sprint_Name>/drafts/<mattermost_username>.md"
canonical: frontmatter
writer: draft helper (tasklib)
audience: owner, admins, agent
---

# Artifact contract — Task Draft

> **This is an artifact contract, not a fill-in form.** The deterministic draft
> helper creates and rewrites the live file. People talk to the agent in
> Mattermost; they do not hand-edit this file. The Markdown body is rendered
> from the frontmatter on every write, so a hand-edited body is overwritten.

## Purpose

One developer's plan for one sprint and the complete state of their intake,
capacity, peer-request, review, carry-over, and write interactions. The file must
survive a container restart with no session memory: `pending` plus the task
states are the state.

This contract installs the Draft shape and the `draft init`, `draft show`,
`draft validate`, `task add`, `task list`, `task edit`, `task cancel`,
`pending show`, `pending answer`, `submit`, `capacity compute`,
`capacity declare`, and `capacity remove` commands. Deduplication, template
ingestion, manager review, peer requests, carry-over, and Jira writes are later
commands. Their fields are present below so those commands add behaviour without
changing the contract.

## Relationship to the live file

| Item | Value |
|---|---|
| Live path | `01_Sprints/<Sprint_Name>/drafts/<mattermost_username>.md` |
| Canonical data | YAML frontmatter |
| Generated data | Markdown body |
| Written by | `tasklib draft init` (and later draft commands) only |
| Read by | owner, admins, agent; never other developers |
| Record lock | `<draft path>.lock`, exclusive, taken by every mutation |
| Related live files | `planning/manager-review.md`, `planning/carry-over-review.md`, `planning/dedup-log.md`, `02_Daily_Reports/team-metrics/<user>.yaml` |
| Related input template | `99_Templates/sprint-input-template.md` (human fill-in, parsed by intake; **not** an artifact contract) |

The template fixes the field names, the derived-state table, and the body
headings. The helper renders the body from the frontmatter using the skeleton
below. A hand edit to the body is overwritten on the next write; a hand edit to
the frontmatter is rejected by the revision and validation checks unless it came
through a helper command.

## Identity and creation

- `draft init --sprint <name> --actor <mattermost username>` creates the caller's
  own Draft. The caller must appear under `developers[].mattermost_username` in
  `00_Agent_System/team-mapping.yaml`; otherwise the helper returns
  `UNAUTHORIZED` with `reason: unknown_sender` and writes nothing.
- `MM_ADMIN_USERS` is the admin authority. An admin may pass `--developer
  <username>` to initialize or read another mapped developer's Draft, and is
  recorded in the audit with role `manager`. An admin who is not in the team
  mapping cannot own a Draft (`reason: admin_not_mapped`).
- A sprint name present in `01_Sprints/sprint-registry.yaml` supplies
  `sprint_number` and sets `sprint_registered: true`. When the registry is empty
  the Draft is provisional (`sprint_number: null`, `sprint_registered: false`).
  An unknown name against a non-empty registry returns `UNKNOWN_SPRINT` unless
  `--provisional` is passed.
- `--sprint` and the developer username are single path segments. A slash,
  backslash, `..`, empty value, or control character is a `USAGE_ERROR`; a write
  can never escape `01_Sprints/`.
- `draft init` is idempotent: an existing Draft is returned unchanged
  (`created: false`, same `revision`). `--base-revision` is the CAS token; a
  mismatch returns `STALE_REVISION` with the current revision.
- Every mutation requires the feature switch (`01_Sprints/.task-feature.yaml`)
  to be `dry_run` or `live`; otherwise it returns `FEATURE_DISABLED` and writes
  nothing. A `dry_run` switch or `--dry-run` returns `DRY_RUN` with the planned
  write and creates no file and no lock file.

## Canonical frontmatter

The key order below is the canonical order. Unknown top-level keys are a
validation error; unknown nested keys are reported as warnings so a later
command can add a field before the contract is bumped.

```yaml
schema_version: 1
template_version: 1

sprint: "Sprint-12"                 # registry name, or a provisional name
sprint_number: 12                   # null while provisional
sprint_registered: true

developer: "jane.doe"               # Mattermost username, stable key
display_name: "Jane Doe"

state: "drafting"                   # derived; see Derived draft state
state_reason: "هنوز تسکی نیست"

capacity_hours: null                # null while capacity_status: pending
capacity_status: "pending"          # pending | computed | stale
capacity_basis:
  workdays: null
  ceremony_days: null
  hours_per_day: null
  estimate_hours_per_day: null
  declared_off_hours: null
  holiday_hours: null
  formula: "hours_per_day * (workdays - ceremony_days) - declared_off_hours - holiday_hours"
  snapshot: null                    # full capacity snapshot written by `capacity compute`
planned_hours: 0
utilization_pct: null               # null when capacity_hours is 0 or null

declared_days_off: []               # confirmed personal declarations
# - date: "2026-12-03"
#   hours: 4.5
#   kind: "partial"                 # full | partial
#   reason: "appointment"
#   source: "self"                  # self | admin

overload_consent:
  consented: false
  consented_by: null
  consented_at: null
  gap_hours: 0
  plan_version: null                # the plan version this consent was given for
  note: null                        # must equal review.plan_version once a batch is open

review:
  round: 1
  refinement_rounds: 0
  plan_version: null                # null until the first reviewable batch
  open_batch: []                    # task ids in the current batch
  last_decision: null               # null | accepted | edited | sent_back | escalated | cancelled | expired | self_consented
  last_reviewed_by: null
  last_reviewed_at: null
  escalated: false
  escalation_reason: null           # round_cap | null
  late_consent: false
  consent_at: null                  # when the manager decision was recorded
  sprint_started_at: null           # start date 00:05, the late-consent boundary
  report_sent_at: null

pending:                            # at most one; developer DM flow only
  action: null                      # null | intake_question | capacity_consent | confirm_submit
  task_id: null
  field: null
  question: null
  proposal:                         # unconfirmed values; never canonical task fields
    title: null
    cause: null
    proposed_solution: null
    acceptance_criteria: []
    hours_needed: null
  attempts: 0
  asked_at: null
  expires_at: null

deferred: []                        # changes requested while the draft was frozen
requests: []                        # peer requests created by this developer
peer_declines: []                   # this developer's own declines; the exact code and note live only here
tasks: []                           # tasks owned by this developer
audit: []                           # append-only; see Audit entry

created_at: "2026-11-20T09:00:00+03:30"
updated_at: "2026-11-20T09:00:00+03:30"
updated_by: "jane.doe"
revision: 1                         # optimistic token; increments on every write
```

### Task object

```yaml
tasks:
  - id: "jane.doe-T3"              # <assignee>-T<n>, max + 1, never reused
    title: "Add SSO callback validation"
    creator: "jane.doe"
    assignee: "jane.doe"           # must equal the Draft developer
    cause: "The SSO callback accepts unsigned state and can be replayed."
    proposed_solution: "Validate state and nonce, reject replays, add tests."
    acceptance_criteria:
      - "State and nonce are validated on every callback."
    hours_needed: 6                # positive, 0.5 steps, required from ready
    origin: "sprint-plan"          # sprint-plan | ad-hoc | manager-assigned | peer-assigned | carried
    phase: "sprint-start"          # sprint-start | mid-sprint | carryover
    state: "drafting"              # drafting | ready | manager_review | approved | writing | written | needs_refinement | cancelled
    dedup_status: "clear"          # clear | needs_clarification | escalated
    dedup_reason: null             # null | jira_unavailable | hard_collision
    dedup_candidates: []           # candidate maps; see the dedup log contract
    dedup_resolution: null         # null | new | update_existing | cancel
    dedup_resolution_key: null
    dedup_override: false
    dedup_resolved_by: null
    dedup_resolved_at: null
    dedup_log_ref: null            # e.g. D-0007 in planning/dedup-log.md
    manager_consent: "not_requested"  # not_requested | pending | approved | sent_back
    manager_consent_by: null
    manager_consent_at: null
    manager_consent_round: 1
    consent_source: "review"       # review | peer_override | peer_override_after_decline | self_consent | previous_sprint
    consent_hash: null             # sha256 over the material task for non-review consent sources
    self_consented: false
    assignee_confirmation:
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
    override_after_decline: false   # true only for a band-gated override after a contest
    jira:
      key: null
      sprint_id: null
      issue_type: "Task"
      reporter: null
      reporter_source: null        # creator | service
      write_status: "pending"      # pending | writing | written | failed | partial | gated | blocked | cancelled | verification_pending
      pending_action: null         # null | create | update | cancel | attach | verify
      gate_reason: null
      cancel_mode: null            # transition | comment_only | vault_only | already
      cancel_reason: null          # free text; used only for the Nabat-Cancel comment
      written_at: null
      last_error: null
      error_class: null            # permission | transient | validation | not_found | conflict | partial | unknown
      attempts: 0
      consecutive_failures: 0
      write_stuck: false           # set after three consecutive retryable failures
      last_attempt_at: null
      permission_reported_at: null # 24h report cooldown per task
      notified: []                 # dedupe keys for already-sent failure notifications
      overview_sync: null          # null | pending | done
      vault_sync: null             # null | pending | done
      draft_sync: null             # null | pending | done | failed
    carry:
      from_sprint: null
      original_hours: null
      last_known_remaining: null
      proposed_remaining: null
      kind: null                   # valid | reduced | extend | blocked | scope_changed
      progress_note: null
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
    updated_at: "2026-11-25T10:00:00+03:30"
    updated_by: "jane.doe"
```

`title` (1–255 characters), `cause`, `proposed_solution`,
`acceptance_criteria`, and `hours_needed` are required for a task in `ready`,
`manager_review`, `approved`, `writing`, or `written`. A `drafting` or
`needs_refinement` task may still be missing them while intake collects one
question at a time; the helper asks for the title first and never derives it
from the body.

### Peer request object

```yaml
requests:
  - id: "jane.doe-R1"              # <creator>-R<n>, max + 1, never reused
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
      reason_band: null            # not_now | wrong_ask | unspecified; never the exact code
      contest_deadline: null       # one working day after the decline, capped at sprint close
      appealable: false            # true only while the contest window is open
    contest: null                  # {by, at, reason, outcome, decided_by, decided_at, note}
    escalation_source: null        # null | declined (a contested decline)
    manager_consent: "not_requested"
    manager_consent_by: null
    manager_consent_at: null
    cancellation_reason: null      # creator_withdrew | creator_no_response | sprint_closed | kanban | target_exempt | target_removed | target_declined
    note: null
    dedup_status: "clear"          # clear | needs_clarification | escalated
    dedup_reason: null             # null | jira_unavailable | hard_collision
    dedup_candidates: []           # a pending request is itself a candidate
    dedup_resolution: null         # null | new | cancel
    dedup_resolution_key: null
    dedup_log_ref: null            # e.g. D-0007 in planning/dedup-log.md
    created_at: "2026-11-26T09:00:00+03:30"
    updated_at: "2026-11-26T09:00:00+03:30"
```

### Peer decline object (target side)

The exact reason code and note are written **only** here, in the target's own
Draft. The creator's request record carries the band, the deadline, and
`appealable`; the audit entry `request.declined` is reason-free.

```yaml
peer_declines:
  - request_id: "jane.doe-R1"
    sprint: "Sprint-12"
    creator: "jane.doe"
    title: "Document the billing webhook retry policy"
    at: "2026-12-05T12:00:00+03:30"
    reason_code: "capacity"        # capacity | conflict | skills | scope_unclear | other
    note: "Two rewrites landed this sprint"
```

`reason_code` maps to the creator-visible band: `capacity`/`conflict` →
`not_now`; `skills`/`scope_unclear`/`other` → `wrong_ask`. A decline written
before this contract has no band and reads as `unspecified`; nothing rewrites
it. The refusal ledger (`01_Sprints/<Sprint>/planning/refusals.yaml`) records
the normalised content key for both peer and manager-assigned declines.

The contest block (`contest`) has `outcome ∈ pending | upheld | overridden |
withdrawn | expired`; decided contests also carry `decided_by`, `decided_at`,
and a `note`. An open contest expires as `expired` at sprint close.

### Audit entry

```yaml
audit:
  - seq: 1                         # monotonic; validator rejects gaps or rewrites
    at: "2026-11-25T10:00:00+03:30"
    by: "jane.doe"
    role: "developer"              # developer | peer | manager | agent | scheduler | system
    action: "intake.started"       # event name from the catalogue
    task_id: null
    detail: "draft created for Sprint-12"
```

`draft init` writes `seq: 1` with action `intake.started`.

## Derived draft state

Evaluated top to bottom after every mutation; the helper writes the result to
`state` and `state_reason` and `draft validate` rejects a stored value that does
not match the table.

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

## Task transitions

A transition outside this table is rejected by the model, and each row is only
allowed for the listed actor roles.

| From | To | Allowed roles |
|---|---|---|
| create | `drafting` | assignee, admin, agent |
| `drafting` | `ready` | developer, agent, manager |
| `drafting` | `cancelled` | developer, manager, agent |
| `ready` | `manager_review` | agent, scheduler |
| `ready` | `drafting` | developer, agent, manager |
| `ready` | `cancelled` | developer, manager, agent |
| `manager_review` | `approved` | manager |
| `manager_review` | `needs_refinement` | manager |
| `manager_review` | `cancelled` | developer, manager, agent |
| `needs_refinement` | `drafting` | developer, agent |
| `needs_refinement` | `cancelled` | developer, manager, agent |
| `approved` | `writing` | agent, scheduler |
| `approved` | `cancelled` | developer, manager, agent |
| `writing` | `written` | agent, scheduler |
| `writing` | `approved` | agent, scheduler |
| `written` | `approved` | manager |

`writing` is transient: older than ten minutes it resets to `approved` and the
writer searches its marker before retrying.

## Freeze and deferred changes

While a task id is in `review.open_batch`, developer-originated edits to that
task are rejected with `DRAFT_FROZEN` and appended to `deferred` instead of being
applied. Tasks outside the batch stay editable, and an admin edit is allowed and
re-hashed by the review flow. `deferred` entries carry `at`, `by`, `task_id`,
`field`, `value`, and `reason`.

## Rendered body skeleton

Required headings, in order. The helper regenerates the whole body; a section
with no rows renders a single `—` line so the shape is stable.

```markdown
# پیش‌نویس — {{display_name}} · {{sprint}}

> این فایل از روی frontmatter و به‌صورت خودکار ساخته می‌شود؛ فقط از Mattermost ویرایش کنید.
> نسخه {{revision}} · آخرین به‌روزرسانی {{updated_at}} توسط {{updated_by}}.

## خلاصه

| عنوان | مقدار |
|---|---|
| وضعیت | {{state}} — {{state_reason}} |
| اسپرینت | {{sprint}} ({{sprint_number}}) |
| ثبت‌شده | {{sprint_registered}} |
| تسک‌ها | {{task_count}} ({{written_count}} نوشته‌شده، {{cancelled_count}} لغوشده) |
| برنامه‌ریزی‌شده / ظرفیت | {{planned_hours}}h / {{capacity_hours}}h |
| وضعیت ظرفیت | {{capacity_status}} |
| درصد استفاده | {{utilization_pct}}% |
| بازبینی | دور {{review.round}} · {{review.last_decision}} · نسخه برنامه {{review.plan_version}} |

## ظرفیت

| روزهای کاری | روزهای مراسم | مرخصی اعلام‌شده | تعطیلات | ظرفیت | برنامه‌ریزی‌شده | باقی‌مانده | تأیید اضافه‌بار |
|---|---|---|---|---|---|---|---|
| {{capacity_basis.workdays}} | {{capacity_basis.ceremony_days}} | {{capacity_basis.declared_off_hours}}h | {{capacity_basis.holiday_hours}}h | {{capacity_hours}}h | {{planned_hours}}h | {{headroom_hours}}h | {{overload_consent.consented}} |

### روزهای مرخصی اعلام‌شده

| تاریخ | ساعت | نوع | دلیل | منبع |
|---|---|---|---|---|

## تسک‌ها

### {{task.id}} · {{task.title}} — {{task.state}}

| عنوان | مقدار |
|---|---|
| مسئول | {{task.assignee}} |
| منشأ / مرحله | {{task.origin}} / {{task.phase}} |
| ساعت | {{task.hours_needed}}h |
| تکراری‌زدایی | {{task.dedup_status}} · {{task.dedup_resolution}} · مرجع {{task.dedup_log_ref}} |
| تأیید مدیر | {{task.manager_consent}} · دور {{task.manager_consent_round}} · {{task.consent_source}} |
| Jira | {{task.jira.key}} · {{task.jira.write_status}} · اقدام {{task.jira.pending_action}} |
| انتقال | {{task.carry.status}} · {{task.carry.last_known_remaining}}h → {{task.carry.proposed_remaining}}h |

**علت**

{{task.cause}}

**راه‌حل پیشنهادی**

{{task.proposed_solution}}

**معیارهای پذیرش**

- {{criterion}}

**نشانه‌ها** — {{task_flags}}

## درخواست‌های همتا

### {{request.id}} · → {{request.target}} — {{request.state}}

| عنوان | مقدار |
|---|---|
| تسک | {{request.task_id}} |
| ساعت | {{request.hours_needed}}h |
| مهلت | {{request.deadline_at}} |
| تأیید مدیر | {{request.manager_consent}} |

## تغییرات تعویق‌افتاده

| زمان | توسط | تسک | فیلد | مقدار درخواستی | دلیل |
|---|---|---|---|---|---|

## حسابرسی

| ردیف | زمان | توسط | نقش | اقدام | تسک | جزئیات |
|---|---|---|---|---|---|---|

## متریک‌های ثبت‌شده

- این سند انبار متریک نیست. هر گذار بالا یک رویداد در
  `02_Daily_Reports/team-metrics/<developer>.yaml` ثبت می‌کند.
- خانواده‌ها: `intake.*`، `review.*`، `task.*`، `peer.*`، `adhoc.*`، `carry.*`، `jira.write.*`.
- متن آزاد (`progress_note`، `deferred.reason`) هرگز به دفتر متریک وارد نمی‌شود.
```

- `{{...}}` are render placeholders, never stored. The helper resolves them from
  the frontmatter.
- Nulls render as `—`; booleans render as `true`/`false`; hours render `6h` or
  `4.5h`; an empty list or table renders `—`.
- `task_flags` is generated, not stored: `overload`, `dedup_escalated`,
  `frozen`, `late_consent`, `self_consented`, `peer_assigned`,
  `carry_unclarified`, `write_failed`, `write_gated`.

## Validation

`draft validate` is a lock-free read. It returns the standard envelope and
checks:

1. `schema_version` equals the installed schema (`SCHEMA_UNSUPPORTED` otherwise)
   and `template_version` equals the installed contract
   (`TEMPLATE_OUTDATED` / `TEMPLATE_TOO_NEW`).
2. Required top-level keys and types; unknown top-level keys are errors and
   unknown nested keys are warnings.
3. Enums for draft state, task state, origin, phase, dedup, manager consent,
   consent source, Jira write status, carry, request state, and pending action.
4. Task ids are `<assignee>-T<n>` and request ids are `<creator>-R<n>`, unique
   and never reused; every task assignee equals the Draft developer.
5. A task in `ready` or later has cause, solution, at least one non-empty
   acceptance criterion, and a positive 0.5-step hour estimate.
6. `state` equals the first row of the derived-state table (`STATE_MISMATCH`).
7. `planned_hours` equals the sum of non-cancelled task hours
   (`PLANNED_HOURS_MISMATCH`).
8. Every `review.open_batch` id exists and is `manager_review`; overload consent
   is bound to the plan version it was given for, and to `review.plan_version`
   once a batch is open (`CONSENT_STALE`).
9. `audit.seq` starts at 1, increments by one, and has no gaps or duplicates.
10. The stored body equals a fresh render. A body mismatch is a warning
    (`BODY_OUTDATED`): the frontmatter is canonical and the next write
    regenerates the body.

Validation never repairs or writes. `draft init` validates the shape it built
before writing; a hand-edited frontmatter that fails these checks is reported and
left untouched.

## Metrics captured

| Event | Emitted when | Payload source |
|---|---|---|
| `intake.started` | first accepted intake turn | draft, sprint |
| `intake.question_asked` | `pending` set or changed | `pending.field`, task id |
| `intake.task_added` | a task reaches `ready` | task id, hours, origin |
| `intake.dedup_clarified` | `dedup_resolution` recorded | task id, resolution, candidate count |
| `intake.dedup_escalated` | `dedup_status: escalated` | task id, candidate count |
| `intake.submitted` | `submit` accepted | task count, hours |
| `review.batch_opened` | task moves to `manager_review` | round, batch size |
| `review.accepted` / `edited` / `sent_back` | decision recorded | round, decision |
| `peer.*`, `adhoc.*`, `carry.*`, `jira.write.*` | their own transition | see the owning contract |

`fault.*` and `metrics.*` never originate here. The Draft stores no metrics data
of its own; the audit entry is the transition record, and the metrics log is a
separate per-user file.

## Update and append rules

1. **Every mutation** takes the record lock (`<draft path>.lock`, exclusive,
   ten-second timeout), checks `--base-revision`, applies the change, increments
   `revision`, sets `updated_at`/`updated_by`, recomputes `planned_hours` and the
   derived state, appends one `audit` entry, then writes a temp file in the same
   directory, `fsync`s, and `os.replace`s it.
2. **Reads** are lock-free. A reader sees a complete old or new file, never a
   partial write.
3. **Audit** is append-only: `seq` increases by one; existing entries are never
   edited.
4. **Freeze**: a developer edit to a task in `review.open_batch` returns
   `DRAFT_FROZEN` and appends to `deferred`. Admin edits are allowed.
5. **Pending** holds at most one developer question; unconfirmed values never
   become canonical task fields.
6. **Requests** are excluded from the plan hash; creating or withdrawing one
   during a freeze is allowed.
7. **Git** commits at checkpoints (task ready, task cancelled, declarations
   confirmed, submitted, day boundary), not per turn. The atomic write is the
   durability guarantee.

## Template change rules

- Bump `template_version` for any field, enum, heading, or validation change;
  bump `schema_version` only for an incompatible meaning change.
- Add a migration note in the commit and a row to the migration map.
- Never rename a field in place: add the new one, migrate, then remove it in a
  later version.
- The helper reads this file's frontmatter for the installed
  `template_version` and `schema_version`; change this file and
  `tasklib/model.py` together.
