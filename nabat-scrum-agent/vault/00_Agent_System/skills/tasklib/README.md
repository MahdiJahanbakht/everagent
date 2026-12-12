# tasklib — shared helper runtime

Every task-flow helper is a thin CLI over this package. The model decides
intent and prose; `tasklib` decides truth and writes. Later skill entry points
(`task-intake`, `task-approval`, `task-scheduler`) add commands here, not their
own I/O primitives.

## Run it

```bash
python3 .../skills/tasklib/cli.py feature show --vault /workspace/vault
python3 .../skills/tasklib/cli.py draft init --sprint Sprint-12 --actor jane.doe
python3 .../skills/tasklib/cli.py draft show --sprint Sprint-12 --actor jane.doe
python3 .../skills/tasklib/cli.py draft validate --sprint Sprint-12 --actor jane.doe
python3 -m tasklib feature show            # from the skills directory
```

A skill calls the module and reads the envelope. The default vault is
`--vault`, then `VAULT_PATH`, then the vault this package lives in.

## Skill entry points

`cli.py` is the unrestricted helper an operator or an integration may call.
Each skill ships a thin entry point that registers **only its owner's
commands** (from `manifest.json`), so a `task-intake` process cannot dispatch
`review accept` even if a model asks it to:

| Skill | Entry point |
|---|---|
| `task-intake` | `skills/task-intake/helper.py` |
| `task-approval` | `skills/task-approval/helper.py` |
| `task-scheduler` | `skills/task-scheduler/helper.py` |
| `sprint-lifecycle` | `skills/sprint-lifecycle/tick.py` |

A foreign command is a `USAGE_ERROR` (exit 4). `tasklib/entrypoint.py` maps the
skill to its commands; the manifest meta-test asserts the two lists agree.

## Artifact contracts

`templates verify` is the offline gate:

```bash
python3 .../cli.py templates verify --all --strict --vault /workspace/vault
```

It checks the five contracts in `99_Templates/` and, with `--all`, every live
Draft, manager review, carry-over review, dedup log, metrics log, sprint
snapshot, and fault ledger: schema, enums, derived invariants, heading order,
append-only prefixes, hashes, cross-file references, and `template_version`
compatibility. `--strict` turns every warning into a failure. A vault with no
sprints validates the contracts and passes.

An older `template_version` is rejected until the explicit migration runs:

```bash
python3 .../cli.py templates migrate --all --actor <admin> --dry-run
python3 .../cli.py templates migrate --all --actor <admin>
```

Migration changes only `template_version`; a newer file is left alone and a
closed metrics snapshot is never rewritten.

## The Draft

`draft init` creates `01_Sprints/<Sprint>/drafts/<developer>.md` from the
contract in `99_Templates/task-draft-template.md`: canonical YAML frontmatter
plus a generated body. It gates on the feature switch, takes the record lock,
writes atomically, and is idempotent (`--base-revision` is the CAS token). The
caller must be in `00_Agent_System/team-mapping.yaml` or, for another mapped
developer's Draft, an admin in `MM_ADMIN_USERS`.

`draft show` and `draft validate` are lock-free reads. `validate` enforces the
schema, ids, task/request/audit shapes, template version, derived state, planned
hours, consent binding, and the body render; a hand-edited body is a warning
(the next write regenerates it), not canonical data.

## Capture and submit

Intake is a one-question-at-a-time conversation persisted in the Draft, never in
session memory.

```bash
python3 .../cli.py task add --sprint Sprint-12 --developer jane.doe --title "Add SSO validation"
python3 .../cli.py pending show --sprint Sprint-12 --developer jane.doe
python3 .../cli.py pending answer --sprint Sprint-12 --developer jane.doe --value "replays are rejected" --confirm
python3 .../cli.py task edit --sprint Sprint-12 --developer jane.doe --task-id jane.doe-T1 --field hours_needed --value 6
python3 .../cli.py task cancel --sprint Sprint-12 --developer jane.doe --task-id jane.doe-T1 --reason "duplicate"
python3 .../cli.py task list --sprint Sprint-12 --developer jane.doe
python3 .../cli.py submit --sprint Sprint-12 --developer jane.doe
```

`task add` allocates `<assignee>-T<n>`, saves every valid supplied field, and
sets the one `pending` question to the first missing field in order: title,
assignee (omitted for self intake), cause, proposed solution, acceptance
criteria, hours. A rejected value is kept out of the task, the task keeps every
field already captured, the failed-attempt count rises, and after two failures
the task is parked (no further question). A confirmed answer writes the field; an
unconfirmed answer waits in `pending.proposal`. `pending.expires_at` is 24 hours;
on the next answer the helper re-asks once and records it. `task edit`, `task
cancel`, and `pending show` cover correction and inspection, and a frozen task
(the open review batch) returns `DRAFT_FROZEN` and records the request in
`deferred`.

`submit` validates the whole Draft, clears `pending`, appends
`intake.submitted`, and returns `ready` plus `outstanding` issues. It never opens
a review batch, sends a report, or writes to Jira. Task ready, task cancelled,
declarations confirmed, and submitted are best-effort vault checkpoint commits
(`Intake: <developer> <sprint> <event>`); a missing repository, no changes, or a
failed push is a warning, never a blocker.

## Capacity

`capacity` derives the developer's available hours from the real sprint window:
Saturday–Wednesday by default, 9 hours per working day, the first working day
reserved for ceremony, team holidays from
`01_Sprints/<Sprint>/planning/calendar.yaml`, and personal declarations in the
Draft. The defaults live under `capacity:` in `config.yaml`; an absent block
means the same defaults.

```bash
python3 .../cli.py capacity compute --sprint Sprint-12 --developer jane.doe
python3 .../cli.py capacity declare --sprint Sprint-12 --developer jane.doe --date 2026-12-06 --hours 4.5
python3 .../cli.py capacity remove  --sprint Sprint-12 --developer jane.doe --date 2026-12-06
python3 .../cli.py capacity holiday add --sprint Sprint-12 --actor alice.admin --date 2026-12-07 --hours 9 --reason "office closed"
```

`compute` persists `capacity_hours`, `capacity_status`, `capacity_basis`
(including the full snapshot), `planned_hours`, and `utilization_pct` under the
Draft's record lock and appends `capacity.computed` to the audit. `declare` and
`remove` audit the change and mark the snapshot `stale`; run `compute` again to
refresh it. `draft show` returns a `capacity` view with capacity, planned hours,
utilization, headroom, overload, and status once a snapshot exists.

`capacity holiday add` is the admin-only write path for a team off day: today or
later, a working day inside the sprint window, hours up to the capacity day, and
a reason. It records the declarer and ISO timestamp in `calendar.yaml`, treats a
duplicate date as a no-op warning, and never touches a task estimate; the next
`compute` reads the calendar and recomputes. The declaration is announced in the
team channel, and past two declared team-off days also in the management channel
and the leadership digest. Delivery is best-effort: a transport failure is a
warning, never a failed declaration.

Warnings are machine codes in the helper result (`zero_capacity`,
`ceremony_exceeds_workdays`, `declared_day_outside_window`,
`declared_day_on_non_working_day`, `duplicate_declaration`,
`team_holiday_on_non_working_day`) with a human message in the envelope.

## Plan version and consent

`plan` hashes the material content of one developer's plan into a
`sha256:<hex>` version: the sprint, the developer, the capacity snapshot, the
declared days off, and each non-cancelled task's id, title, assignee, cause,
solution, acceptance criteria, hours, origin, phase, and dedup decision. State,
manager consent, review, Jira, carry, peer, audit, pending, deferred, revision,
and timestamps are excluded, so a status change or a new Jira key never
invalidates a consent. A batch variant hashes only the tasks passed to it, so a
task added later cannot invalidate an earlier batch consent.

```bash
python3 .../cli.py plan show  --sprint Sprint-12 --developer jane.doe --actor jane.doe
python3 .../cli.py plan check --sprint Sprint-12 --developer jane.doe --actor jane.doe
python3 .../cli.py consent overload --sprint Sprint-12 --developer jane.doe --note "accepted" --actor jane.doe
```

`plan show` returns the version, the consent bundle (plan version, capacity
snapshot hash, one hash per task), the overload-consent status, and the review
gate. `plan check` returns only the gate. The gate opens when capacity is
`computed`, the planned hours fit the capacity or a current overload consent
covers the gap, and the plan is not zero-capacity with tasks; otherwise it
returns machine reasons (`capacity_pending`, `capacity_stale`, `no_tasks`,
`zero_capacity_with_tasks`, `overload_unconsented`, `consent_stale`).

`consent overload` refuses a plan with no real gap (`NO_OVERLOAD_GAP`) or a
zero-capacity plan with tasks (`REVIEW_BLOCKED`), then stores the current plan
version in `overload_consent`. A later material task, capacity, or declaration
change makes that version stale; the gate reports `consent_stale` until the
developer consents again. `verify_bundle` raises `CONSENT_STALE` on any mismatch
for the review flow to call before writing.

## Deduplication

Before a task becomes ready, `dedup` checks the configured Jira project (open
plus Done/Closed updated in the last 90 days, standard types, summary and keys
only), every current-sprint Draft, and every peer request in them. Titles and
causes are normalized with NFKC, lowercasing, punctuation stripping, whitespace
collapse, and a small English/Persian stopword list; no stemming. The score is
`0.6*Jaccard(title, summary) + 0.3*overlap(cause, summary) + 0.1*assignee`, and
the weights and thresholds live under `dedup:` in `config.yaml`.

```bash
python3 .../cli.py dedup search  --sprint Sprint-12 --developer jane.doe --task-id jane.doe-T2
python3 .../cli.py dedup resolve --sprint Sprint-12 --developer jane.doe --task-id jane.doe-T2 --choice update --key PROJ-123
python3 .../cli.py dedup escalate --sprint Sprint-12 --developer jane.doe --task-id jane.doe-T2
python3 .../cli.py dedup decide  --sprint Sprint-12 --admin alice.admin --task-id jane.doe-T2 --choice new --override
python3 .../cli.py dedup show    --sprint Sprint-12 --developer jane.doe --task-id jane.doe-T2
```

`search` stores up to three ranked candidates and sets `clear`,
`needs_clarification`, or `escalated`. A hard collision (a key another Draft
task already references, or a strong cross-developer Draft match) always
escalates and offers no developer `update`. Jira unavailable holds the task as
`needs_clarification` with `jira_unavailable`; it is never clear. The developer
chooses `new`, `update`, or `cancel`; an admin decides an escalation first-wins
and may override a hard collision as `new`. Nothing auto-merges.

Every search and decision appends to
`01_Sprints/<Sprint>/planning/dedup-log.md`: `D-####` ids, compact entries for
clear tasks, full blocks for candidates/escalations, and a `prev_hash`/
`entry_hash` chain from `GENESIS`. Corrections are new entries. A task cannot
become `ready` while dedup is `needs_clarification` or `escalated`, or while a
candidate is unresolved.

## Peer requests

A peer request is a proposal in the creator's Draft, never a Task. It
contributes nothing to the creator's planned hours and nothing to the target's
capacity until the target accepts.

```bash
python3 .../cli.py request create --sprint Sprint-12 --developer jane.doe --target john.smith \
  --title "Document the retry policy" --cause "..." --proposed-solution "..." \
  --criterion "..." --hours 4 --actor jane.doe [--dedup new] [--now 2026-12-05T11:00:00+03:30]
python3 .../cli.py request accept --sprint Sprint-12 --request-id jane.doe-R1 --actor john.smith
python3 .../cli.py request counter --sprint Sprint-12 --request-id jane.doe-R1 --hours 6 --actor john.smith
python3 .../cli.py request accept-counter --sprint Sprint-12 --request-id jane.doe-R1 --actor jane.doe
python3 .../cli.py request decline --sprint Sprint-12 --request-id jane.doe-R1 --reason-code capacity --note "..." --actor john.smith
python3 .../cli.py request contest --sprint Sprint-12 --request-id jane.doe-R1 --reason "..." --actor jane.doe
python3 .../cli.py request uphold --sprint Sprint-12 --admin alice.admin --request-id jane.doe-R1 --reason "..."
python3 .../cli.py request withdraw --sprint Sprint-12 --request-id jane.doe-R1 --actor jane.doe --reason "..."
python3 .../cli.py request status --sprint Sprint-12 --request-id jane.doe-R1 --actor jane.doe
```

`create` allocates `<creator>-R<n>` (max + 1, never reused), validates the same
content as a task, and deduplicates against Jira, the current-sprint Drafts,
and their requests; a pending request is itself a candidate, so a second
identical request needs an explicit `--dedup new` and a hard collision stays
`DEDUP_REQUIRED`. It computes the target's window, delivery moment, and
deadline (close of the next working day's window, skipping non-workdays, team
holidays, and the target's full days off) and sends one DM inside
`preferred_dm_hours` with the content, hours, projected capacity, deadline, and
commands. Outside the window the request records the next window's `sent_at`
and deadline and no DM is sent now. The creator never sees the target's
capacity.

`accept` creates `origin: peer-assigned`, `state: ready`, the request id, peer
acceptance, and a new `<target>-T<n>` in the target's Draft, recomputes the
target's capacity, and is idempotent by `peer_request_id` (a crash between the
two Draft writes reconciles to the existing task). Acceptance never implies
overload consent, and a task accepted while the target has an open review batch
stays outside that batch and unfrozen. `counter` is allowed once; the creator
`accept-counter` (the task uses the countered hours/scope) or `withdraw`, and a
creator timeout cancels the request with `creator_no_response`. `decline`
requires a catalogued `--reason-code`: the exact code and the optional note are
written only to the target's `peer_declines[]`, the creator sees only the band
and a one-working-day `contest_deadline`, and the same content cannot return
through either door for that person this sprint. `contest` (creator or any
admin, inside the window) reopens the existing escalation as
`escalation_source: declined`; `uphold` finalises the decline, and `override`
is refused for the `wrong_ask` band. `status` lazily cancels open requests when
the sprint closes or switches to Kanban, the target is exempted or unmapped, or
a counter deadline passes, and expires a contest left open at close.

## Jira writer

`tasks write` is the single scheduler-owned writer. A task must be `approved`
with a consent bundle that still matches the plan version, capacity snapshot
hash, and task hashes; dedup must be settled; the registry sprint must be
`active`; and for Scrum the Jira sprint id must exist and be open. Exactly one
`jira.project_keys` entry, a mapped bare Jira login for the assignee, a
resolvable reporter (creator → `jira.service_username`), 1–255 title
characters, positive half-hour hours, and a description within 30,000
characters are required. A refusal becomes `gated` or `blocked` with a
`gate_reason`; nothing is created.

```bash
python3 .../cli.py tasks write --sprint Sprint-12
python3 .../cli.py tasks write --sprint Sprint-12 --task jane.doe-T1 --late
python3 .../cli.py tasks write --sprint Sprint-12 --retries 2
python3 .../cli.py tasks write --sprint Sprint-12 --dry-run
python3 .../cli.py tasks show  --sprint Sprint-12
```

The managed description is the marker and hours, then the three sections in
fixed order. Integers render `6h`, halves `4.5h`; no story points, time
tracking, or worklogs are sent. `reporter` goes only through
`additional_fields` on create.

Before a create the writer searches
`project = <KEY> AND text ~ "Nabat-Draft-ID: <task-id>"` (description fallback),
pages the result, and verifies the exact marker with `jira_get_issue`: zero
creates, one adopts and continues at the missing stage, and multiple or another
project is a conflict. A key linked to another Draft task is a hard collision;
an unavailable or unstructured search is `gated` and never "no match". The key
is persisted before the attach call, so a crash retries the attach instead of
creating a second issue; a stale `writing` state older than ten minutes resets
to `approved` and searches the marker. A create whose attach fails is `partial`
with the key retained and `pending_action: attach`.

Every provider response is inspected for `isError`, `operations_failed`, an
`error` key, a failure `message`, an unstructured list where a structured
result was expected, and a read-back mismatch. The class decides the behaviour:

| Class | Behaviour |
|---|---|
| `permission` | Stop the run, `gated: permission`, report the requester and management channel, write the agent-failures note, probe next tick; the report cools down 24h. |
| `transient` | Retry once in-run, then `failed`; the next run increments `attempts`. |
| `validation` | `blocked`; content goes to `needs_refinement`, configuration to the admins; never retried automatically. |
| `not_found` | `blocked: update_target_missing`; never create or reopen a target. |
| `conflict` | No write; escalate multiple markers, wrong sprint, hard collision, or project mismatch. |
| `partial` | Retry only the missing attach, verify, overview, git, or draft part. |
| `unknown` | Treated as transient once, then `failed`. |

`attempts` resets on success. Three consecutive retryable failures set
`write_stuck` and notify the admins once; the task keeps retrying and is never
auto-cancelled. Every result carries `deliverables` (Jira, attach, draft,
overview, git) and `notifications`; repeated same-class failures are deduped.

`tasks post-approve` and `tasks cancel` are the admin-only post-approval
commands and call the same writer. A post-approval edit changes only the summary
and the managed description block; a Done or missing target blocks without
creating. A cancellation prefers `jira.cancel_status`, then a Done-category
`Won't Do`/`Won't Fix`/`Cancelled`/`Canceled`/`Rejected` transition, then one
`Nabat-Cancel:` comment with no status change; without a key it is vault-only.
It is idempotent, never deletes, and a `partial` issue is cancelled rather than
attached.

Attachment happens only after the vault sprint is active and the Jira sprint
exists and is open. Already in the target sprint skips the call; another sprint
is `gated: wrong_sprint` and is never moved (only automatic carry moves
between sprints). Read-back verifies key, summary, assignee, reporter on create,
marker, and the managed block; a transient read sets `verification_pending` and
a mismatch sets `partial` and corrects only that field.

On success the task stores `jira.key`, `jira.sprint_id`, `written`, `written_at`,
clears `pending_action`, moves to `written`, appends enum-only
`jira.write.started|succeeded|partial|gated|blocked|failed` audit entries, fills
the sprint overview `Key` cell (appending an ad-hoc row or filling a carried
row), and checkpoints the vault. A Jira success followed by an overview or git
failure keeps the task `written` and sets `overview_sync`/`vault_sync: pending`.
`--dry-run` performs the reads and marker search and reports the planned calls
without writing anything.

The 00:05 tick, catch-up, reminders, and the failure taxonomy/retry classes are
later tickets; this command neither schedules itself nor sends a message.

## Manager review

`review` is the admin-only batched consent surface. It computes the active set
(every mapped developer with a Draft plus every task/peer-request assignee) and
the ready definition: capacity computed (or no tasks), no open question, every
submitted task `ready`, dedup settled, and a valid Draft. No-tasks developers are
`ready — no tasks` with no decision row.

```bash
python3 .../cli.py review open --sprint Sprint-12 --actor alice.admin --now 2026-12-02T12:00:00+03:30
python3 .../cli.py review open --kind adhoc --sprint Sprint-12 --developer jane.doe --actor alice.admin
python3 .../cli.py review accept --sprint Sprint-12 --admin alice.admin --developer jane.doe
python3 .../cli.py review accept-all --sprint Sprint-12 --admin alice.admin
python3 .../cli.py review edit --sprint Sprint-12 --admin alice.admin --task-id jane.doe-T1 --field hours_needed --value 4
python3 .../cli.py review send-back --sprint Sprint-12 --admin alice.admin --developer jane.doe --note "Split T2"
python3 .../cli.py review cancel-task --sprint Sprint-12 --admin alice.admin --task-id jane.doe-T1 --reason "out of scope"
python3 .../cli.py review expire --sprint Sprint-12 --now 2026-12-16T09:00:00+03:30
python3 .../cli.py review show --sprint Sprint-12
python3 .../cli.py review status --sprint Sprint-12
python3 .../cli.py review exempt --sprint Sprint-12 --admin alice.admin --developer john.smith --reason "on leave"
```

`open` sends immediately inside 08:00–19:00 sprint time, schedules 09:00 the
next day otherwise, and uses 12:00 on the last working day before start as the
fallback, sending the ready subset and listing every not-ready developer as an
exception. If nobody is ready it posts a short notice and opens no batch. The
exact report text, message id, permalink, batches, capacity snapshot, plan
version, and consent bundle live in `01_Sprints/<Sprint>/planning/manager-review.md`.
A later-ready developer gets a supplemental batch; a second primary is refused.
`accept` approves every task in the batch and records the bundle; there is no
auto-approval. A management post failure keeps the record and returns a
retryable `partial` warning; the scheduler owns DM delivery and the ledger.

`edit` changes only content (`title`, `cause`, `proposed_solution`,
`acceptance_criteria`, `hours_needed`), re-hashes the plan, recomputes capacity
on an hours change, records the edit, and returns the developer diff and thread
amendment; the developer does not re-approve. An edit-introduced overload pauses
the batch in `overload_consent_required`. `send-back` moves the whole batch to
`needs_refinement` with the note and round; each send-back consumes one of the
three refinement rounds, and the fourth send-back escalates with
`REFINEMENT_CAP_REACHED` (a later `open` then returns `ROUND_CAP_REACHED`). An
ad-hoc approval moves `review.round` but consumes no refinement. `cancel-task`
withdraws one task and closes the batch when it empties. `accept` after 00:05 on
the start date is flagged `late_consent`. At close, `expire` cancels undecided
tasks with `consent_expired`, writes nothing, and is idempotent. Stale plans
return `STALE_PLAN`; a second decision returns `ALREADY_DECIDED`.

## Ad-hoc (mid-sprint) work

A task first created after 23:59:59 on the sprint's first day is `phase:
mid-sprint`; a self-authored one is `origin: ad-hoc`. `adhoc request` is the one
developer path: it validates the whole content, creates the task `ready`,
recomputes capacity, and opens that developer's ad-hoc batch.

```bash
python3 .../cli.py adhoc request --sprint Sprint-12 --developer jane.doe \
  --title "Urgent fix" --cause "Customer blocked" --proposed-solution "Patch it" \
  --criterion "Customer unblocked" --hours 4 --actor jane.doe
```

The batch stores its own plan version, capacity snapshot hash, and task hashes,
and covers only those tasks, so a later ad-hoc task never invalidates an earlier
consent. `review accept` records the consent and then calls the same in-process
writer immediately when the sprint is active and its Jira sprint exists; a
missing or inactive sprint gates the write (`sprint_id_missing`,
`sprint_not_active`) and the sweep retries the writer (09:00/12:00/17:00 plus
00:05). There is no second write path. An undecided ad-hoc task expires at close
with `consent_expired`, is neither written nor carried, and the developer gets
one plain notice.

`adhoc request` commits the task and the batch, then posts one proposal notice
to the management channel any hour and records its id/permalink/time in the
review record. Each admin gets one attention DM inside their window on a working
day, or a `pending` ledger row due at the next delivery slot; a deferral is
never a drop. Over capacity the batch is created paused
(`awaiting_consent`) and `consent overload` opens it automatically.

## Reminder sweep

`task-scheduler` owns one global cron job (`0 9,12,17 * * *`), not a job per
user. It is window-first: each reminder has a logical due moment and is sent at
the first sweep at/after it inside the recipient's `preferred_dm_hours` on a
working day. A non-working due date rolls to 09:00 the next working day, and a
reminder whose deadline passed is `skipped: deadline_passed`, never sent late.
At most one message per flow per recipient is sent in a sweep.

```bash
python3 .../cli.py scheduler sweep
python3 .../cli.py scheduler sweep --now 2026-12-02T09:00:00+03:30
python3 .../cli.py scheduler sweep --dry-run
python3 .../cli.py scheduler status
```

The catalogue is intake T-2/T-1/day 1, pending-expiry re-ask, admin
awaiting-consent nudges (00:05/09:00 for a primary batch, 09:00/17:00 for a
mid-sprint proposal), the last-working-day expiry warning to developers, the
day-2 admin escalation, and provisional-sprint nudges. Every reminder is a
private DM; the only management-channel post is the proposal notice a command
writes. The sweep only reminds, retries stored first notices, and runs the
idempotent writer: it never approves, sends back, cancels, overrides, records
consent, or decides.

`01_Sprints/<Sprint>/planning/notifications.yaml` is append-only, keyed
`<sprint>:<recipient>:<kind>:<due-date>:<sequence>`. `sent` means Mattermost
returned a post id; `sending` is written before the send. A DM carries
`ref: <ref>`; a `sending` entry older than ten minutes is recovered by searching
the recipient's DM for that ref and adopting the existing post. A row written by
a command stores its exact `body`, so the sweep delivers a deferred or failed
first notice without rebuilding copy, and marks a queued row `skipped: decided`
once its batch is decided. If the ledger cannot be written, nothing is sent. A
second sweep while the global lock is held exits without sending.

## The envelope

Exactly one JSON document on stdout, nothing else:

```json
{"ok": true, "code": null, "reader": null, "message": "...", "details": {}, "warnings": [], "data": {}, "dry_run": false}
```

* `code` is `null` on a plain success, a manifest code on a dry run or an error.
* `reader` mirrors `code`: `null` on success, otherwise the audience the
  failure is for — `person`, `operator` or `agent` (ADR 0004). The manifest
  declares one reader per code; a raise overrides it only where one code serves
  two audiences. Relay `person` as the agent's own speech, keep `operator`
  English and say an admin must repair it, and never repeat `agent` to a person.
* `details` explains a plan or a failure; `data` is the command's payload.
* `warnings` never block a success.
* Logs and tracebacks go to **stderr** only.

Exit codes come from `manifest.json`: `0` success (including `DRY_RUN`), `2` a
handled error, `3` an unexpected exception, `4` a usage error. A command
cannot invent a code or an exit code.

## Feature switch

`01_Sprints/.task-feature.yaml` holds `mode: off | dry_run | live`. Missing,
unreadable, or unknown is **off**: mutations fail closed with
`FEATURE_DISABLED`, and a `dry_run` switch turns every mutation into a
dry run that writes nothing (no file, audit, metric, DM, or Jira call).

The switch is changed only by the admin command:

```bash
python3 .../cli.py feature mode --mode live --actor @admin --reason "stage 2"
```

`MM_ADMIN_USERS` is the sole authority; a change is recorded with its actor,
reason, timestamp, and history inside the switch file.

The read-only cutover guard answers which path owns one sprint:

```bash
python3 .../cli.py feature guard --sprint "Sprint-12" --vault /workspace/vault
```

`owner` is `task-flow` when the feature is `dry_run` or `live` and the sprint is
at or above `cutover_sprint_number`, `sprint-kickoff` below the cutover or when
the feature is off, and `none` for an empty name. `dry_run` disables writes for
both paths; `new_flow_writes` says the task flow may write, and `legacy_writes`
says `sprint-kickoff` may write the registry and scaffold — Scrum task planning
belongs to `task-intake` either way. An unregistered name resolves to the next
registry number, so `sprint-kickoff` can ask before it registers the sprint.

## Locks and writes

* `tasklib.locking.lock_for(record)` takes an exclusive `fcntl` lock on
  `<record>.lock` with a 10 second timeout (`LOCK_TIMEOUT`). The lock file's
  existence is never the lock, and the kernel releases it on process death.
* `tasklib.atomic.atomic_write_text(path, text)` writes a temp file in the same
  directory, fsyncs it, then `os.replace`s it: readers see a complete old or
  new file.
* One record lock per file. A command that touches two records uses the
  scheduler's global lock, acquired first.

## Add a command

1. Put the logic in a module (`tasklib/<concern>.py`) and the argument wiring in
   a thin entry point.
2. Declare the command, its owning skill, any new code in `manifest.json`, and
   the code's `reader` (`person`, `operator` or `agent`, ADR 0004); the
   structural test refuses a code or a class without one.
3. Add a test under `tasklib/tests/` that drives the CLI as a subprocess against
   a temp vault and asserts the envelope, the exit code, and the files.

## Run the suite

```bash
python3 -m unittest discover -s .../skills/tasklib -p 'test_*.py'
python3 -m unittest discover -s .../skills/sprint-lifecycle -p 'test_*.py'
```

`verify.sh --section tasks` and the Docker build run both.
