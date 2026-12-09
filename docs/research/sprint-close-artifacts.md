# What is temporary at sprint close, and what is audit evidence?

Research for wayfinder ticket
[#54](https://github.com/MahdiJahanbakht/everagent/issues/54). The delete/keep
policy itself is decided in
[#57](https://github.com/MahdiJahanbakht/everagent/issues/57); this note only
inventories what exists, who writes it, who still reads it after the sprint is
`completed`, and what breaks if it disappears.

Repo: `MahdiJahanbakht/everagent`, branch `research/sprint-close-artifacts`.
All paths below are relative to `nabat-scrum-agent/` unless stated otherwise.
Line numbers are from the commit this branch is based on (`6a9c689`).

## 1. What "close" actually is

Two different moments are both called "close" today, and the inventory depends
on which one you mean:

1. **Registry close.** `sprint_state.py tick` (or `end --number N`) flips
   `status: active → completed`, stamps `ended_at`, and clears
   `announcements.end` (`vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py:515`
   for manual `end`; `:654-673` for the automatic end-date transition). A manual
   `end` does **not** run any of the steps below and does **not** create a
   rollover (`sprint_state.py:722-724`; `sprint-lifecycle/REFERENCE.md:175`).
2. **Lifecycle close.** The 00:05 tick (`tasklib/tick.py:1224`) then does, in
   order: carry close, review expiry, Jira migration, writer, carry import,
   announcements/anomalies, **immutable metrics snapshot**, one git commit
   (`tasklib/tick.py:1242-1647`). Every completed sprint is re-visited on every
   tick — close is an idempotent, retried loop, not one atomic event
   (`tick.py:1292-1339`, `:1451-1478`, `:1505-1533`).

So after a manual `end`, the sprint folder is still the *live working set* until
the next tick finishes closing it. A deletion policy keyed on "status ==
completed" is unsafe for a manually ended sprint; keying on the presence of
`planning/metrics-snapshot.yaml` (written last, once) is the only existing
"close is finished" marker (`tick.py:1505-1533`,
`tasklib/metrics.py:2362-2372`).

The snapshot is **not** written for a sprint with zero events
(`metrics.py:2378-2386`: `written: false, reason: zero_events`), so it cannot be
used as a universal close marker.

## 2. Master table

`Writer` = the only component allowed to write (single-writer rules apply).
`Reader after close` = code that still opens the file while the sprint is
`completed`. `Retention today` = what actually deletes or prunes it now.
`Breaks` lists the four consumers the ticket names.

| # | Artifact (under `vault/01_Sprints/<sprint>/`) | Writer | Readers after close | Cross-sprint references | Retention today | Deleting it breaks | Mark |
|---|---|---|---|---|---|---|---|
| 1 | `drafts/<developer>.md` | `draft`/`intake`/`review`/`carry`/`peer`/`adhoc`/`writer` helpers | metrics replay, faults detection, review expiry, `templates verify`; successor carry import | metrics log `task_id`; closing `carry-over-review.md` imports point at the **successor's** drafts | none — kept forever; **git-ignored** (`vault/.gitignore:14`) | verify (`CROSS_FILE_UNRESOLVED`), metrics replay, fault detection, carry import/status | **archive** |
| 2 | `planning/manager-review.md` | `review` helper only (`commands/review.py:63-65`) | review expiry each tick, metrics replay, verify | none outward; holds the consent bundle + the exact report text/post id | none — kept forever; committed | verify (batch tasks must exist in a Draft), metrics `review.*` events, consent evidence | **keep** |
| 3 | `planning/carry-over-review.md` | `carry` helper only (`carry.py:28-29`, `commands/carry.py:56-86`) | carry close + carry **import** each tick, metrics replay, faults carry index, verify | imports name the **successor** sprint and its drafts; applied proposals name the carried Jira key | none — kept forever; committed | carry import stops (task never lands in successor), metrics `carry.*`, verify, audit of carry decisions | **keep** |
| 4 | `planning/dedup-log.md` | `dedup` helper only (`dedup.py:43`, `commands/dedup.py:505-506`) | verify (draft `dedup_log_ref`), `dedup show` | none — search corpus is Jira + **current** sprint drafts (`dedup.py:884, 958`); no earlier log is read | none — kept forever; committed | verify (draft references an entry), evidence of why a task was "new" vs duplicate | **archive** |
| 5 | `planning/metrics-snapshot.yaml` | tick, exactly once (`tick.py:1514`; `metrics.py:2362-2372` refuses a second write) | `metrics sprint/daily/manager/team` prefer it (`metrics.py:2527-2534`), verify | totals for one sprint; no reverse pointer | none; immutable; `templates migrate` refuses to rewrite it (`template_verify.py:475-484`) | metrics history becomes a live re-derivation (or vanishes), verify | **keep** |
| 6 | `planning/calendar.yaml` | admin/agent by hand (no helper writer; `capacity.py:307-315` is read-only) | sprint context during close computations, capacity for that sprint | none; its inputs are copied into the Draft's `capacity_basis.snapshot` (`model.py:993-997`) | none; committed | nothing after the close steps finish; loses the team-holiday/workday basis unless the Draft is archived | **archive** |
| 7 | `planning/notifications.yaml` | `notify`/scheduler sweep (`notify.py:1-16, 32-33`) | sweep only for **non-completed** sprints (`commands/scheduler.py:57-59`), `scheduler status` counts all, faults responsiveness reads **all closed** sprints, metrics replay | faults scans every closed sprint (`faults.py:287-298, 543-574`); metrics events per sprint | none; committed | fault responsiveness evidence, metrics `notify.*`/`intake.reminder`, delivery audit (what was DMed, post id) | **keep** |
| 8 | `planning/exemptions.yaml` | `review exempt` (`commands/review.py:68-70, 3439-3466`) | review open + sweep for non-completed sprints; peer for the sprint | none | none; committed | no functional reader after close; loses the "who was outside review and why" record | **archive** |
| 9 | `planning/template-ingest.yaml` | `templates ingest` (`commands/template_ingest.py:48-50`) | only `templates ingest`/`status` on the same sprint | none | the helper deletes it on `templates reset` (`commands/template_ingest.py:617-619`); otherwise forever | nothing outside an in-flight ingest; safe only when `status != collecting` | **delete** |
| 10 | `planning/.locks/*.lock` and `<record>.lock` beside a locked file | `locking.FileLock` (`tasklib/locking.py:44-45, 87-96`) | nothing (advisory `flock`; existence is not the lock) | none | git-ignored (`vault/.gitignore:4`); never cleaned | a waiter's mutual exclusion if you unlink a **held** lock file; nothing once idle | **delete** |
| 11 | `00_Sprint_Overview.md` | `sprint-kickoff` scaffold (`sprint-kickoff/SKILL.md:136-178`), writer fills rows (`writer.py:1651-1714`) | nightly audit (active sprint, `nightly-audit-and-ping/SKILL.md:25`), rollover carry copies unfinished rows once (`sprint_state.py:377-412`) | the successor's overview is seeded from it at auto-rollover | none; committed | the sprint's task/Jira-key ledger; the rollover source; nothing in verify/metrics/tick | **keep** |
| 12 | `01_Daily_Clarifications.md` | nightly audit (`nightly-audit-and-ping/SKILL.md:86-122`), scaffolded by rollover (`sprint_state.py:358-366`) | daily report (active sprint, `daily-management-report/SKILL.md:53`), humans | the successor gets a fresh scaffold, no contents copied | none; committed | nothing in code/verify/metrics; loses the only narrative of blockers and developer replies | **keep** |
| 13 | `vault/01_Sprints/sprint-registry.yaml` (registry, not in the folder) | `sprint_state.py` only (`:190-196`) | tick, sweep, writer guard, capacity/review/carry context, metrics sprint resolution, faults, `check-sprint-status`, verify | every sprint folder is addressed by registry `name`; `carried_from`/`carried_task_keys` point at the predecessor | none — kept forever; **git-ignored** (`vault/.gitignore:11`; `docs/agents/deployment-sync.md:18-22`) | literally every close step (context resolution raises `SPRINT_NOT_REGISTERED`, `commands/capacity.py:45-76`), metrics/verify sprint names, rollover history | **keep** |

Legend for **Mark**: *delete* = no reader, no evidence value once the sprint is
settled; *archive* = no live reader but it is the only evidence of a decision or
a replay source, so it may leave the live path but must be retained somewhere;
*keep* = a live reader or a primary audit record that the system still treats as
authoritative. Where to archive, in what format, and after how long is #57's
call, not this note's.

### 2b. Root-level runtime files (same directory as the sprint folders)

| Artifact | Writer | Reader | Retention today | Mark |
|---|---|---|---|---|
| `01_Sprints/.scheduler-state.yaml` | tick (`tick.py:83-108`) | tick/catch-up/sweep staleness | never; git-ignored (`vault/.gitignore:8`) | keep |
| `01_Sprints/.task-feature.yaml` | admin `task feature mode` (`feature.py:3`) | every mutation's gate | never; git-ignored (`vault/.gitignore:6`) | keep |
| `01_Sprints/.locks/scheduler` | tick/sweep (`tick.py:51, 1195`) | tick/sweep mutual exclusion | never; git-ignored | keep |
| `01_Sprints/.task-*.json` writer markers | writer | writer idempotency | never; git-ignored (`vault/.gitignore:7`) | keep |

### 2c. Files outside the sprint folder that point into it

| File | Written by | What it points at | Retention today |
|---|---|---|---|
| `02_Daily_Reports/team-metrics/<username>.yaml` | metrics sync/append (`metrics.py:46-49, 596-664`) | every event's `sprint` + `sprint_number` + `task_id`; replayed from Drafts/reviews/carry/notifications (`metrics.py:1206-1241`) | `metrics prune` keeps the current + last 12 closed sprints (`metrics.py:1377-1399, 1402-1516`); manual, not on any cron |
| `02_Daily_Reports/team-metrics/fault-proposals.yaml` | `faults` helper (`faults.py:42-43`) | evidence `sprint_ids`, `task_ids`, `reminder_keys` of closed sprints | never pruned (`faults.py:6, 25`) |
| `02_Daily_Reports/<date>_Daily_Report.md` | daily report skill (`daily-management-report/SKILL.md:155`) | prose from the active sprint's clarifications | never; **git-ignored** (`vault/.gitignore:15`) |
| `02_Daily_Reports/agent-failures/<date>.md` | writer (`writer.py:1864-1880`) | date + task id of a failed Jira write | never; **git-ignored** (`vault/.gitignore:17`) |

## 3. What each consumer actually reads

### 3.1 `templates verify` (`templates verify --all --strict`)

The offline gate (`run_offline_gate.sh:1-8`; `verify.sh:44-52` calls it) runs two
halves:

- **Contracts**: the five files in `99_Templates/` (`template_verify.py:91-113,
  350-397`). Nothing under `01_Sprints/` affects this half.
- **Live artifacts**: exactly seven kinds, discovered by path
  (`tasklib/live.py:95-140`): `drafts/*.md`, `planning/manager-review.md`,
  `planning/carry-over-review.md`, `planning/dedup-log.md`,
  `planning/metrics-snapshot.yaml`, `02_Daily_Reports/team-metrics/*.yaml`, and
  `.../fault-proposals.yaml`.

It does **not** read `00_Sprint_Overview.md`, `01_Daily_Clarifications.md`,
`planning/calendar.yaml`, `planning/notifications.yaml`,
`planning/exemptions.yaml`, `planning/template-ingest.yaml`, any `.lock`, the
scheduler state, or the feature switch. A sprint folder containing only the
overview and clarifications validates clean — verified empirically against the
committed vault: `5 contract(s), 0 live artifact(s)`, `ok: true`.

What the live half cross-checks (all `CROSS_FILE_UNRESOLVED` unless noted):

| Check | Code |
|---|---|
| Draft `tasks[].dedup_log_ref` must exist in that sprint's dedup log | `live.py:383-405` |
| Review batch task ids must exist in that developer's Draft | `live.py:637-663` |
| Review `report_log` sha256 must match the stored text; one primary report | `live.py:781-852` |
| Carry candidates must exist in the closing Draft | `live.py:927-957` |
| Carry `imports[].tasks[].task_id` (`status: imported`) must exist in the **successor** Draft | `live.py:1100-1128` |
| Applied carry proposal must have an import row **and** a successor task carrying its Jira key | `live.py:1130-1165` |
| Dedup log `prev_hash`/`entry_hash` chain intact, monotonic ids, append-only times | `live.py:1281-1391` |
| Metrics event `sprint` must be a registry name or an existing artifact folder | `live.py:1477-1490` |
| Metrics event `task_id` must resolve to some Draft (any sprint) | `live.py:1491-1502` |
| Metrics `payload.review_id` must exist in that sprint's review; `carry.*` `task_id` in that carry record | `live.py:1503-1541` |
| Snapshot: enums, `event_count`, `developers`, failed-Jira null rule | `live.py:1545-1653` |
| Fault ledger: ids, enums, history/state agreement | `live.py:1656-1760` |

Consequences for deletion:

- Delete a Draft but keep any metrics event that names one of its task ids →
  verify fails. Pinned by test `tests/test_templates_live.py:447-471`;
  reproduced here with a one-event metrics log for an unregistered sprint:
  `CROSS_FILE_UNRESOLVED events[0].sprint: sprint 'Sprint-9' does not exist`.
- Delete a sprint folder **and** its registry entry while a metrics event still
  names that sprint → verify fails for the same reason.
- Delete **both** sides of a cross-file pair (draft + dedup log, draft + review,
  closing carry + successor drafts) → verify passes, because the check only
  fires when one side is present.
- A missing sprint directory is explicitly not a failure
  (`live.py:1-8`), but a missing *artifact* on one side of a live pair is.

`templates migrate` only bumps `template_version` in files that still exist and
never rewrites a snapshot (`template_verify.py:426-494`); it cannot repair a
deleted side.

### 3.2 The daily report (12:00, `daily-management-report`)

Reads, per `daily-management-report/SKILL.md`:

- Jira sprint tasks (`:32-38`) and GitLab MRs (`:39-50`);
- **the active sprint's `01_Daily_Clarifications.md`** (`:53`) — the only
  sprint-folder file it opens by name;
- the previous report in `02_Daily_Reports/` (`:58-61`) and
  `02_Daily_Reports/agent-failures/` (`:63-64`);
- `metrics sync` then `faults propose` (`:69-71`), i.e. the whole replay chain
  over Drafts, reviews, carry and notifications;
- `metrics daily` for the "Process Metrics" section (`:134-141`), which reads the
  snapshot when present (`metrics.py:2527-2534`).

It does not read the overview, dedup log, calendar, or notifications directly.
Its own archive step (`:155-161`) says to `git add 02_Daily_Reports/...`, but
that path is git-ignored (`vault/.gitignore:15`,
`docs/agents/deployment-sync.md:25-26`), so the archive is runtime-only and the
`git add` will refuse the path unless forced. See §7.

### 3.3 The nightly audit (20:00, `nightly-audit-and-ping`)

- Reads the **active sprint's `00_Sprint_Overview.md`** to learn the sprint name
  and task list (`nightly-audit-and-ping/SKILL.md:25`).
- Appends the audit log to the active sprint's `01_Daily_Clarifications.md`
  (`:86-105`) and commits that one file (`:118-122`).
- It reads no planning artifact and no old sprint.

So the overview and clarifications have a live reader only **while the sprint is
active**. After close, their only automated reader is the rollover copy
(`sprint_state.py:377-412`), which runs once.

### 3.4 The 00:05 tick, per completed sprint, on every run

| Step | Reads |
|---|---|
| carry close (`tick.py:1296-1319`) | registry entry, the carry record, **every Draft in the sprint** (`carry` engine schedule + `_set_carry_status`, `tick.py:660-702`) |
| review expiry (`tick.py:1320-1339`) | registry entry, the review record, **every Draft in the sprint** (`commands/review.py:3165-3198, 3201-3238`) |
| carry import (`tick.py:1451-1478`) | the carry record, closing sprint context, **successor** context/drafts (`tick.py:735-783`) |
| metrics snapshot (`tick.py:1505-1533`) | drafts, carry record, review record, notifications (`metrics.py:1206-1241, 2272-2325`) |

All four are wrapped in `try/except TaskError` and degrade to a warning plus an
anomaly (`tick.py:1310-1319, 1330-1339, 1522-1533`), so a deleted artifact does
not crash the tick — it silently stops the close work. That is the dangerous
failure mode: no error, just a carry that never imports or a batch that never
expires.

`close_carry` returns `None` when the record is missing (`tick.py:596-600`), and
`carry_import` likewise (`:744-748`), so deleting `carry-over-review.md` before
its import row exists means the carried work **never reaches the successor
Draft**. This is the one deletion in the inventory with a silent functional
consequence, not just a missing audit trail.

### 3.5 The reminder sweep and `scheduler status`

- Sweep contexts exclude `completed` sprints (`commands/scheduler.py:57-59`), so
  closed sprint folders are not swept.
- Provisional-sprint nudges scan `01_Sprints/*/drafts/*.md` for folders **not in
  the registry**, but only for Drafts younger than seven days
  (`commands/scheduler.py:39, 324-338`). A deleted registry entry plus a
  leftover Draft can therefore create an admin nudge for up to a week; an old
  leftover will not.
- `scheduler status` counts entries in every
  `*/planning/notifications.yaml` (`commands/scheduler.py:1378-1418`), so it
  still reports closed sprints.

### 3.6 Fault detection (the "audit path")

`faults detect` walks **every** registry sprint below the reporting sprint that
is already closed — no retention window (`faults.py:287-298, 711-725`) — and
builds evidence from:

- each Draft's tasks, states, `origin`, carry block (`faults.py:455-487`);
- each `notifications.yaml` sent/escalated entries (`faults.py:543-574`);
- the per-user metrics log events for that sprint (`faults.py:461-463`).

Subjects are discovered from Drafts **and** notifications **and** metrics logs
(`faults.py:672-701`). Delete a closed sprint's Drafts and notifications, and
the pattern detector silently loses both the subject and the evidence for that
sprint; nothing errors, the fault simply never fires. Since the detector looks at
the whole history, this is a retroactive loss, not just a future one.

## 4. Cross-sprint reference graph (the arrows a cleanup must not cut)

```
registry ──name──> every sprint folder        (context resolution, metrics names)
registry ──carried_from / carried_task_keys──> predecessor sprint (history only)
sprint N 00_Sprint_Overview ──unfinished rows──> sprint N+1 overview   (once, rollover)
sprint N carry-over-review ──imports / Jira key──> sprint N+1 drafts   (at close + every retry)
sprint N carry-over-review ──candidates──> sprint N drafts             (at close)
sprint N manager-review ──batch tasks──> sprint N drafts               (at close)
sprint N drafts ──dedup_log_ref──> sprint N dedup-log                  (always)
metrics log (outside) ──sprint name──> registry or any sprint folder
metrics log (outside) ──task_id──> any Draft, any sprint
faults (outside) ──all closed sprints──> drafts + notifications + metrics log
scheduler provisional ──unregistered folder drafts (<7d)──> admin nudge
```

The arrows that survive indefinitely are the ones from the out-of-folder stores
into the sprint: the metrics log carries `sprint` and `task_id`, and the fault
ledger carries `sprint_ids` and `task_ids`. Those are what make "delete the whole
folder" observable to `templates verify`.

## 5. Versioned vs runtime-only

This matters for what "audit evidence" can mean: the GitLab vault mirror and the
code repo both exclude several of these files.

`vault/.gitignore`:

| Pattern | Effect |
|---|---|
| `01_Sprints/sprint-registry.yaml` (`:11`) | registry never committed |
| `01_Sprints/.scheduler-state.yaml`, `.task-*.yaml/.json` (`:6-8`) | scheduler state and markers never committed |
| `01_Sprints/*/drafts/` (`:14`) | **every Draft is runtime-only** |
| `02_Daily_Reports/*.md` (`:15`) | daily reports runtime-only |
| `02_Daily_Reports/team-metrics/` (`:16`) | **metrics logs and fault ledger runtime-only** |
| `02_Daily_Reports/agent-failures/*.md` (`:17`) | runtime-only |
| `*.lock` (`:4`) | locks runtime-only |

`docs/agents/deployment-sync.md:18-28` states the same list as "runtime-only
vault files stay out of this mirror".

Therefore, in the committed vault today:

- **Committed**: per-sprint overview, clarifications, manager-review,
  carry-over-review, dedup-log, metrics-snapshot, calendar, notifications,
  exemptions, template-ingest.
- **Runtime-only**: registry, drafts, metrics logs, fault ledger, daily reports,
  locks, scheduler state, feature switch.

The only durable, committed record of a sprint's *plan and consent* is
`planning/manager-review.md` (plan version, per-task hashes, capacity hash,
consent, exact report text, post id/permalink) plus
`planning/metrics-snapshot.yaml` (counts/sums). The Draft — which holds the task
content, capacity basis, audit trail and dedup references — has never been
committed, so "archive the Draft" is not a no-op today: there is no existing
archive path or format for it.

## 6. Hard constraints a cleanup policy must satisfy

Not a policy choice, just the constraints the code enforces:

1. **Never delete one side of a live cross-file pair.** Draft↔dedup,
   Draft↔review-batch, closing-Draft↔carry-candidate, closing-carry↔successor-
   Draft must be removed together or not at all (`live.py:383-405, 637-663,
   927-957, 1100-1165`).
2. **A metrics-log event pins its sprint name and its task ids.** Removing the
   sprint folder/registry entry or the Draft without pruning that event fails
   `templates verify --all` (`live.py:1477-1502`; reproduced). Since the metrics
   log is runtime-only, this constraint is invisible to a code review of the
   committed vault but active in production.
3. **The registry must keep completed sprints.** Close steps resolve the sprint
   through the registry and raise `SPRINT_NOT_REGISTERED` otherwise
   (`commands/capacity.py:45-76`); metrics, faults, rollover history and
   `check-sprint-status` all read it.
4. **A manually ended sprint is not closed yet.** Only the next tick performs
   carry close, expiry, import and snapshot; a carrier of "delete on completed"
   would delete the working set of that in-flight close (`tick.py:1292-1533`).
5. **The snapshot is the only immutable close record and is write-once.**
   Deleting it cannot be undone by re-running the tick, and re-deriving is not
   equivalent because the inputs (Drafts, notifications, reviews) are exactly
   what a cleanup would remove (`metrics.py:2272-2400`).
6. **Fault detection retroactively reads all closed sprints.** Deleting the
   evidence silently disables a detection pattern rather than failing loudly
   (`faults.py:287-298, 455-487, 672-701`).
7. **No automatic deletion exists to hook into.** The only retention today is
   `metrics prune` (events only, manual, admin/scheduler-owned:
   `commands/metrics.py:301-325`), and the only immutable-by-design file is the
   snapshot (`template_verify.py:475-484`). There is no cleanup command, cron, or
   `unlink` of sprint content anywhere in `tasklib` — the only `unlink` calls are
   the atomic-write temp file, the metrics sync queue, and the template-ingest
   reset (`atomic.py:54`, `metrics.py:704`, `commands/template_ingest.py:619`).
8. **Kanban closes differently but not inertly.** No Jira migration and no
   writer for a kanban sprint (`REFERENCE.md:129-136`; `tick.py:1371-1377`), but
   carry close, review expiry and the metrics snapshot still run for any
   completed sprint (`tick.py:1296, 1453, 1509`).

## 7. Surprises worth flagging to #57

1. **The daily report archive is not versioned.** The skill instructs
   `git add 02_Daily_Reports/YYYY-MM-DD_Daily_Report.md`
   (`daily-management-report/SKILL.md:159`), but that path is ignored
   (`vault/.gitignore:15`). `git add` on an ignored path fails; the tick's
   `git add -A -- 01_Sprints 02_Daily_Reports` (`tick.py:1122-1131`) silently
   skips them. Today a daily report exists only on the volume.
2. **Two documented lock paths do not match the code.** The templates say
   `planning/.locks/dedup-log.lock` (`dedup-log-template.md:31`) and
   `planning/.locks/carry-over-review.lock` (`carry-over-review-template.md:31`).
   Carry and notifications do use `planning/.locks/` (`carry.py:29`,
   `notify.py:33`), but dedup locks `<log>.lock` beside the log
   (`commands/dedup.py:505-506` + `locking.py:44-45`), and review locks
   `manager-review.md.lock` beside it (`commands/review.py:365`). Any "delete the
   `.locks/` directory" step misses two lock files.
3. **A zero-event sprint never gets a snapshot** (`metrics.py:2382-2386`), so
   "snapshot exists" is close-complete only for sprints that had activity.
4. **`templates migrate` treats an old snapshot as frozen** and leaves it, while
   `templates verify --all --strict` turns the `SNAPSHOT_FROZEN` warning into an
   error (`template_verify.py:381-386`; `live.py:299-312`). If the snapshot
   contract version ever bumps, the strict gate fails on every vault that has
   old snapshots. That is a retention/verification interaction, not a cleanup
   bug, but it constrains "keep the snapshot and bump the template".
5. **The overview is the only place that maps sprint tasks to Jira keys** for a
   human (`writer.py:1651-1714`); the Draft is runtime-only, so losing the
   overview loses the committed key map even if the Draft survives on the
   volume.
6. **Carry candidates come from Jira, not from the old Draft**
   (`carry.py:423-506`), but `carry-over-review` candidates are cross-checked
   against the closing Draft by verify (`live.py:927-957`). So the audit story
   for a carry is split across Jira, the carry record, and the Draft.

## 8. Outcome

- Artifacts with a **live reader after close**: metrics-snapshot (queries),
  notifications (faults), manager-review/carry/drafts/calendar/exemptions
  (close steps + verify + replay), registry (everything). These cannot be
  deleted on a schedule without breaking a consumer.
- Artifacts that are **audit evidence with no live reader after close**:
  drafts (replay source), dedup-log, exemptions, calendar, overview,
  clarifications. They can leave the live path only by being archived.
- Artifacts that are **genuinely temporary**: the template-ingest buffer (when
  not collecting) and idle lock files. Those are the only two the evidence
  supports deleting outright.
- **Nothing today distinguishes "temporarily needed during close" from
  "permanent evidence"**, and nothing deletes anything at close. The close is a
  retry loop over all completed sprints, and the only finished-close marker that
  exists is a metrics snapshot that a zero-event sprint never writes.

## 9. Sources

- `vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py`
- `vault/00_Agent_System/skills/sprint-lifecycle/REFERENCE.md`
- `vault/00_Agent_System/skills/sprint-lifecycle/tick.py`
- `vault/00_Agent_System/skills/tasklib/{tick,live,template_verify,metrics,faults,carry,dedup,notify,capacity,locking,checkpoint,writer,model}.py`
- `vault/00_Agent_System/skills/tasklib/commands/{draft,review,carry,dedup,scheduler,template_ingest,metrics,capacity}.py`
- `vault/00_Agent_System/skills/tasklib/tests/test_templates_live.py`
- `vault/00_Agent_System/skills/{daily-management-report,nightly-audit-and-ping,sprint-kickoff,check-sprint-status}/SKILL.md`
- `vault/99_Templates/{task-draft,manager-plan-review,carry-over-review,dedup-log,team-metrics}-template.md`
- `vault/.gitignore`, `docs/agents/deployment-sync.md`, `run_offline_gate.sh`, `verify.sh`
- Empirical checks against a copy of the committed vault:
  `templates verify --all --strict` → `5 contract(s), 0 live artifact(s)`,
  `ok: true`; plus one synthetic metrics event for an unregistered sprint →
  `CROSS_FILE_UNRESOLVED events[0].sprint`.
