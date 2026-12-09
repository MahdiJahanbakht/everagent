# Where a mid-sprint ad-hoc task actually waits

Wayfinder research for issue #53. Read-only trace of the shipped code; no fix chosen.

- Repo: `MahdiJahanbakht/everagent`, base `main` at `6a9c689` ("Record the identity binding capability").
- Branch: `research/mid-sprint-latency`.
- Sources: the Python helpers and their tests. No dynamic run against a live vault; every
  claim below is anchored to a function and line.
- Path aliases used in citations:
  - `tasklib/` = `nabat-scrum-agent/vault/00_Agent_System/skills/tasklib/`
  - `skills/` = `nabat-scrum-agent/vault/00_Agent_System/skills/`

## TL;DR

1. **There is no management-channel post on the mid-sprint path.** The ticket's premise
   ("posts one report to the management channel") is the *sprint-start primary* review.
   The ad-hoc path sends one private DM per admin and posts nothing to any channel; a test
   asserts this (`tasklib/tests/test_adhoc.py:390-418`).
2. **The batch opens synchronously inside `adhoc request`.** There is no queue, no scheduled
   batch window, and no delay between the DM and the batch record. "Batch opening" is only a
   delay when a gate refuses it (overload, stale capacity, an already-open batch).
3. **The first admin notification is immediate only inside the admin's DM window
   (09:00–17:00 in the shipped mapping).** Outside that window the DM is silently dropped,
   not queued: no ledger entry is written, and the `adhoc_consent` kind is never rebuilt by
   the sweep. The first notice then becomes the generic 00:05/09:00 "awaiting consent"
   nudge, which additionally requires a working day (Sat–Wed).
4. **Worst-case first notice is ~2 d 6 h** (submit Wed 18:00 → Sat 00:05), because Thu/Fri
   are outside `capacity.workdays` and every sweep path checks the working day.
5. **The open-ended waits are human/policy, not timers:** the admin's decision (no deadline
   before sprint close), and the admin's manual `review open --kind adhoc` after an overload
   consent — a step nothing reminds anyone to take.
6. **Two shipped reference docs contradict the code**, including the management-channel
   claim and the `ALREADY_REPORTED` side effect (see §5).
7. **Writer gating is a second clock:** an accepted ad-hoc batch writes inline; if it gates,
   the retry is the next 00:05 tick, and if the sprint closes first the approved task has no
   further write opportunity (see §2.11).

## 1. The real path, end to end

### 1.1 Developer side — one command

| Step | Function / call | Source |
|---|---|---|
| 1 | Skill loads `task-intake`, runs `adhoc request` | `skills/task-intake/SKILL.md:88`, `skills/task-intake/references/commands.md:19` |
| 2 | CLI → `commands.adhoc.request` | `tasklib/commands/adhoc.py:62` |
| 3 | Identity + RBAC: only the developer may file their own work | `tasklib/commands/adhoc.py:80-94`, `tasklib/rbac.py` |
| 4 | Feature switch (`off`/`dry_run`/`live`) | `tasklib/commands/adhoc.py:95`, `tasklib/feature.py` |
| 5 | Classification: `phase` flips to `mid-sprint` strictly after 23:59:59 on sprint day 1 | `tasklib/adhoc.py:20-39`, `tasklib/commands/adhoc.py:104-137` |
| 6 | **`ALREADY_REPORTED` self-check** before anything is written | `tasklib/commands/adhoc.py:139-150` |
| 7 | Field validation (title, cause, solution, ≥1 criterion, hours in 0.5 steps) | `tasklib/commands/adhoc.py:152-180` |
| 8 | Task is created `state: ready`, `origin: ad-hoc`, saved under the Draft lock | `tasklib/commands/adhoc.py:193-245`, `:321-340` |
| 9 | Capacity is recomputed synchronously | `tasklib/commands/adhoc.py:247-270`, `:342-349` |
| 10 | `open_adhoc` builds the batch, opens it, then DMs admins | `tasklib/commands/adhoc.py:351-363` → `tasklib/commands/review.py:1255` |
| 11 | `_adhoc_selection` → `_adhoc_guard` → `_adhoc_gate` | `tasklib/commands/review.py:1049-1182` |
| 12 | `_build_adhoc`: `review.build_batch` + `render_report` | `tasklib/commands/review.py:1185-1228`, `tasklib/review.py:362` |
| 13 | `review.apply_open`: tasks → `manager_review`, `manager_consent: pending` | `tasklib/review.py:484-523` |
| 14 | Batch + report log saved to `01_Sprints/<Sprint>/planning/manager-review.md` | `tasklib/commands/review.py:47,63-65`, `:1362-1407` |
| 15 | Per-admin `notify.deliver_dm(kind="adhoc_consent", defer_outside_window=True)` | `tasklib/commands/review.py:1409-1455`, `tasklib/notify.py:440-567` |

The DM is sent **in the same process, before the command returns**. There is no poll,
queue, or second phase on the send itself. So, when conditions allow, "developer submits"
and "admin is notified" are the same minute.

### 1.2 Batch and task states on this path

- Before step 13: task `ready`, no batch.
- Step 13: task `manager_review`, `manager_consent: pending`; batch `state: open`,
  `decision: null` (`tasklib/review.py:505-522`, `:378-417`).
- `review accept` → task `approved`, batch `decision: accepted`, `consent` bundle recorded
  (`tasklib/commands/review.py:2040-2066`, `:2104-2138`).
- `review send-back` → task `needs_refinement`, batch round retained
  (`tasklib/commands/review.py:2623-2700`).
- `review cancel-task` → task `cancelled` (`tasklib/commands/review.py:2918-3005`).
- `review expire` at close → task `cancelled`, batch `decision: expired`
  (`tasklib/commands/review.py:3278-3308`, `tasklib/review.py:635-670`).

### 1.3 Admin side — a manual command, no push

The admin decides with `review accept|edit|send-back|cancel-task` from `task-approval`
(`skills/task-approval/SKILL.md:78-86`). The decide path re-verifies the stored plan
version and hashes (`tasklib/commands/review.py:1936`, `:1679-1702`), refuses a paused
overload batch (`:1705-1718`), and then:

- stores the consent and closes the batch (`:2040-2066`);
- for `kind: adhoc`, calls the writer **inline** (`:1754-1770`, `:2084-2094`);
- returns the writer result in `data.write` — nothing is posted to a channel and nothing is
  DM'd to the developer by this command (`_decision_data` at `:1721-1742` has no
  `developer_message`).

Ad-hoc acceptance is therefore a *silent* decision on the wire; the operator sees the
envelope, the developer is not notified by this path.

### 1.4 The two clocks after submission

```
              submission
                  │
      ┌───────────┴────────────┐
      │ in DM window?          │
      │ 09:00–17:00 (teammap)  │
      └───────────┬────────────┘
        yes       │        no
   DM now (sec)   │   DM dropped (no ledger row)
                  │        │
                  │        ├── next 00:05 tick  → generic awaiting_consent nudge
                  │        └── next 09:00 sweep → generic awaiting_consent nudge
                  │                 (both require a working day)
                  ▼
        admin decides (no deadline) ── accept ── writer inline ── Jira | gate
                  │                                       gate ── next 00:05 tick
                  └── nothing decided ── 00:05 on end_date ── expire
```

## 2. Delay inventory

`class` is my classification only: **gate** = deliberate safety/consent rule;
**latency** = a timing artefact that adds wait without adding a safety property.
No remedy is proposed.

### 2.1 `ALREADY_REPORTED` — one open batch blocks the next task

- **Cause:** `adhoc.request` looks up any batch for that developer with `decision is None`
  and refuses before creating anything (`tasklib/commands/adhoc.py:139-150`). The lookup is
  kind-agnostic (`tasklib/commands/review.py:1065-1073`), so an undecided **primary** batch
  blocks mid-sprint work too.
- **Class:** gate (one batch is the unit of freeze/consent; a second task would otherwise
  race the first batch's plan version).
- **Admin sees:** nothing new. The already-open batch keeps its existing DM/nudges.
- **Wait:** unbounded — until the admin decides the previous batch. No new reminder is
  created for the refused attempt.
- **Side effect worth knowing:** the second task is *not* created, because the guard runs
  before `build()` (`:139` vs `:321-340`). The developer must re-type the whole request
  later. The reference doc claims the opposite (see §5).

### 2.2 Overload consent gate — task exists, batch does not

- **Cause:** `_adhoc_gate` raises `OVERLOAD_CONSENT_REQUIRED` when
  `plan.review_gate` reports `overload_unconsented` or `consent_stale`
  (`tasklib/commands/review.py:1143-1157`). The task was already built and saved
  (`tasklib/commands/adhoc.py:321-340`), and capacity was already recomputed
  (`:342-349`).
- **Class:** gate (the developer must own the over-capacity gap; the helper must not
  consent for them — `tasklib/commands/consent.py:1-8`).
- **Admin sees:** **nothing.** No batch is opened, so no `adhoc_consent` DM and no
  `awaiting_consent` nudge (the sweep only enumerates *batches*:
  `tasklib/commands/scheduler.py:189-192`).
- **Wait:** from "developer consents" to "admin opens the batch" is unbounded and
  reminder-less. The consent itself is immediate (`tasklib/commands/consent.py:74-166`).
- **Terminal behaviour:** the ready, batch-less task is not picked up by
  `review expire` either — expiry only walks open batches and pending
  manager-assigned assignments (`tasklib/commands/review.py:3217-3230`, `:3165-3198`).
  It can therefore sit `ready` through sprint close and never be written or expired.

### 2.3 Manual `review open --kind adhoc` after consent

- **Cause:** the documented recovery is an admin command
  (`skills/task-intake/references/adhoc.md:28-33`,
  `skills/task-approval/SKILL.md:80`), routed to `open_adhoc` with `require_admin=False`
  (`tasklib/commands/review.py:933-950`).
- **Class:** gate plus manual step. The consent requirement is a gate; requiring a human
  to re-run the opener with **no reminder** is the latency.
- **Admin sees:** nothing that asks them to do it. The only generic escalations are the
  day-2 primary escalation (`tasklib/commands/scheduler.py:245-308`, due at day 2) and
  `awaiting_consent` (open batches only).
- **Wait:** unbounded. In practice it is as long as it takes the developer to find an
  admin in chat.

### 2.4 Initial DM window deferral — the first notice can be silently dropped

- **Cause:** `open_adhoc` calls `deliver_dm(..., defer_outside_window=True)` with the
  recipient's `preferred_dm_hours` (default `09:00-17:00`)
  (`tasklib/commands/review.py:1418-1433`, `tasklib/scheduler.py:22,119-125`,
  `tasklib/notify.py:504-514`).
- **Class:** intended behaviour (don't ping outside preferred hours) with an accidental
  consequence: the deferral returns **before** the ledger claim, so no row is created and
  nothing retries the specific message. The `adhoc_consent` kind is only ever built by
  `open_adhoc`; the sweep has no builder for it (grep: the only call site is
  `tasklib/commands/review.py:1423`). Re-running `review open --kind adhoc` would hit
  `ALREADY_REPORTED` because the batch is already open (`:1076-1087`).
- **Admin sees:** nothing at submission; later the generic nudge (§2.7).
- **Developer sees:** `data.sent: false`, `transport_status: "not_sent"`, and **no warning**
  (`tasklib/commands/review.py:1409-1445`, `:1464-1475`); the message still says the review
  opened. Nothing tells the developer the admins were not notified.
- **Wait:** until the next nudge slot.

### 2.5 Working-day filter — the weekend cliff

- **Cause:** every sweep delivery checks `is_working_day(now.date())` before sending
  (`tasklib/commands/scheduler.py:997-1000`). `capacity.workdays` ships as
  `["sat","sun","mon","tue","wed"]` (`nabat-scrum-agent/config.yaml:187`), so Thu/Fri are
  dead for reminders.
- **Class:** latency for this flow (the rule exists for scheduled reminders; it also
  stretches a mid-sprint notification across the weekend).
- **Note the asymmetry:** the *initial* DM path does **not** check the working day — only
  the window (`tasklib/notify.py:504-514`). A weekend submission at 10:00 is sent at once,
  while a Wednesday-evening submission waits past the whole weekend.

### 2.6 17:00 → 00:05 dead zone

- **Cause:** the awaiting-consent reminder only builds slots for
  `[00:05, 09:00)` and `>= 09:00` (`tasklib/commands/scheduler.py:206-211`); the sweeps run
  at 09:00, 12:00, 17:00 (`nabat-scrum-agent/config.yaml:310-315`). Between 17:00 and the
  00:05 tick there is no reminder path at all.
- **Class:** latency (a cadence artefact, not a safety rule).

### 2.7 Reminder cadence — two nudges/day, and the 12:00/17:00 sweeps are no-ops

- **Cause:** the logical slots are `0005` (allowed outside the window) and `0900`
  (`tasklib/commands/scheduler.py:207-211`). Ledger keys are
  `<sprint>:<admin>:awaiting_consent:<date>:<sequence>` (`tasklib/notify.py:144-150`), and
  `_process` skips any key already `sent`/`skipped`
  (`tasklib/commands/scheduler.py:957-960`). So at 12:00 and 17:00 the builder re-proposes
  the `0900` key, which was already sent — no extra nudge.
- **Class:** gate/cadence by design (two purposeful pings per day). The 7-hour evening gap
  is the accidental part.
- **Admin sees:** a generic message — sprint, "a manager review batch is open", then one
  line per batch with `developer · review_id (round, state)`
  (`tasklib/commands/scheduler.py:793-802`). **No task ids and no hours**, unlike the
  initial DM.
- **Wait:** first nudge at the next 00:05 or 09:00 on a working day; then twice per working
  day until a decision.

### 2.8 The admin decision itself

- **Cause:** only an admin may decide (`rbac.require_admin`,
  `tasklib/commands/review.py:1895`), and first decision wins
  (`:1909-1921`). There is no per-batch consent deadline; the only hard stop is sprint
  close.
- **Class:** gate (manager consent is the product).
- **Admin sees:** the initial DM (if in window) and the generic nudges; details require a
  read command (`review show --developer`, `review status`,
  `tasklib/commands/review.py:3352-3416`).
- **Wait:** unbounded.

### 2.9 Send-back / refinement round trip

- **Cause:** `review send-back` moves the whole open batch to `needs_refinement` and the
  next review is another admin `review open` for the next round
  (`skills/task-approval/references/review.md:52-57`,
  `tasklib/commands/review.py:2623-2727`, public command at `:2728-2917`). The refinement
  cap (three) turns a fourth send-back into an escalation (`:1042-1048`).
- **Class:** gate, with the same reminder-less manual reopen as §2.3.
- **Wait:** another unbounded human round trip.

### 2.10 Admin edit that re-pauses for overload

- **Cause:** `review edit` can change hours; if the new plan version is over capacity
  without a consent bound to it, `accept` refuses with `OVERLOAD_CONSENT_REQUIRED`
  (`tasklib/commands/review.py:1705-1718`, `:2027-2028`;
  `skills/task-approval/references/review.md:35-50`).
- **Class:** gate; the wait is again developer consent plus the admin retry.

### 2.11 Writer gating — the second clock after approval

- **Cause:** `review accept` of an ad-hoc batch always calls the writer
  (`tasklib/commands/review.py:1754-1770`). The writer's preflight gates unless the sprint
  is `active`, scrum, migrated, and has `jira_sprint_id`
  (`tasklib/writer.py:983-993`). `_write_adhoc_batch` documents that the scheduler retries
  (`tasklib/commands/review.py:1783-1788`).
- **Class:** gate (never write into a closed/unmapped sprint) plus latency (the retry
  cadence).
- **Retry cadence:** the writer runs **only inside the 00:05 tick**, for sprints whose
  status is `active` (`tasklib/tick.py:1364-1400`); the 09/12/17 sweeps never run it
  (`skills/task-scheduler/SKILL.md:50-56`). So a gated write waits up to ~24 h.
- **Worst case:** if the sprint reaches `completed` first, the writer no longer selects it
  (`tasklib/tick.py:1371`), while expiry only touches *undecided* batches
  (`tasklib/commands/review.py:3217-3221`). The consent stands but the write may never
  happen. This is an ordering interaction, not a designed outcome.
- **Admin sees:** the inline `data.write` result on accept (`written|partial|gated|…`),
  and nothing later; no DM reports a later successful retry to the admin.

### 2.12 Expiry at close

- **Cause:** `review expire` at/after the end date cancels every undecided batch task with
  `consent_expired`, closes the batch, writes no Jira task, carries nothing
  (`tasklib/commands/review.py:3201-3346`; `skills/task-approval/references/post-approval.md:35-41`).
  It is invoked from the 00:05 tick for sprints that are `completed`
  (`tasklib/tick.py:1295-1339`), and the sprint auto-completes at 00:05 on `end_date`
  (`skills/check-sprint-status/SKILL.md:47`).
- **Class:** gate (no silent carry of unconsented work).
- **Admin sees:** the expiry counts in the tick result. The developer is not DM'd by this
  path; they learn when they ask.

### 2.13 Failed transport — a false promise of retry

- **Cause:** a transport failure marks the ledger row `failed` and appends a warning
  (`tasklib/commands/review.py:1438-1442`, `tasklib/notify.py:550-560`). There is no
  `adhoc_consent` builder in the sweep, so nothing retries it. The success text still says
  "one or more admin messages failed and will be retried"
  (`tasklib/commands/review.py:1480-1481`).
- **Class:** latency/reliability artefact.

## 3. Concrete wall-clock timelines

Assumptions: the shipped team mapping (everyone `09:00-17:00`), workdays Sat–Wed, Iran
weekend Thu–Fri, sprint timezone Asia/Tehran. "First notice" = anything the admin sees in
Mattermost.

| Submission (working day) | In window? | First notice | Wait |
|---|---|---|---|
| Tue 10:00 | yes | `adhoc_consent` DM, same run | seconds |
| Tue 17:00 | yes (inclusive end, `tasklib/scheduler.py:136-142`) | DM, same run | seconds |
| Tue 17:00:01 | no | Wed 00:05 nudge (tick, `0005` slot, outside-window allowed) | ~7 h |
| Tue 18:00 | no | Wed 00:05 nudge | 6 h 05 m |
| Wed 08:00 | no | Wed 09:00 sweep nudge | 1 h |
| Wed 00:06 | no | Wed 09:00 sweep nudge | 8 h 54 m |
| **Wed 18:00** | no | **Sat 00:05 nudge** (Thu/Fri skipped: not working days) | **2 d 6 h 05 m** |
| Thu 10:00 (weekend) | yes — the initial DM does not check workdays | DM, same run | seconds |
| Fri 20:00 (weekend) | no | Sat 00:05 nudge | ~4 h |

After the first notice, the pattern is: one nudge at 00:05 and one at 09:00 per **working**
day while the batch stays open (`tasklib/commands/scheduler.py:207-211`), until the admin
decides or the batch expires at 00:05 on the end date.

Overload path (task exists, no batch): there is no automated event at all after
`OVERLOAD_CONSENT_REQUIRED`. The timeline is entirely human: developer consents → developer
asks an admin → admin runs `review open --kind adhoc` → the batch opens and the same DM
path in §2.4 applies.

## 4. What the admin currently sees, where, and when

**Where.**

- A private Mattermost DM from the bot (`transport.send_dm`,
  `tasklib/notify.py:550-552`). Never the management channel, never a team channel.
  `_adhoc_dm_text` states this explicitly (`tasklib/commands/review.py:1240-1244`), and
  `test_adhoc.py:390-398` asserts no management-channel post.
- Read surfaces: `review show --developer <dev>` (batches, tasks, records,
  `tasklib/commands/review.py:3352-3388`), `review status` (counts only,
  `:3391-3416`), `tasks show` (`skills/task-scheduler/references/writer.md:86-87`), and the
  sprint file `01_Sprints/<Sprint>/planning/manager-review.md`
  (`tasklib/commands/review.py:44-47`).

**What.**

- Initial `adhoc_consent` DM: sprint name, developer, one line per task
  (`- <id> · <n>h`), and the four decision commands
  (`tasklib/commands/review.py:1231-1245`).
- Cadence nudge: "a manager review batch is open", then `developer · review_id (round,
  state)` for every open batch — **no task ids, no hours**
  (`tasklib/commands/scheduler.py:793-802`).

**When.**

- Same minute as submission **iff** the local time is inside 09:00–17:00 (recipient
  window) — the direct path does not require a working day.
- Otherwise the first notice is the next `0005` or `0900` slot **on a working day**:
  1–9 h for a same-day evening/night submission, and up to 2 d 6 h across the Thu–Fri
  weekend.
- Once per day at 00:05 and once at 09:00 working days thereafter; 12:00/17:00 add
  nothing.
- `review accept` produces no Mattermost post and no DM: the outcome is in the command
  envelope (which the calling agent relays to the admin who ran it) and in the vault
  files. Nothing is sent to the developer by this path.

## 5. Where the shipped references disagree with the code

These are verification findings, not style nits — each one describes the wrong behaviour
to the agent that runs the flow.

1. **"The helper posts one ad-hoc report to the management channel."**
   `skills/task-intake/references/adhoc.md:23` and
   `skills/task-approval/references/review.md:75`. The code DMs each admin and never calls
   `send_report` on this path (`tasklib/commands/review.py:1409-1455`; the only
   `send_report` is the primary flow at `:336-338`). The test at
   `tasklib/tests/test_adhoc.py:390-418` asserts zero management-channel posts.
2. **"If an earlier ad-hoc batch is still undecided, the task is created but the new batch
   is refused with `ALREADY_REPORTED`."** `skills/task-intake/references/adhoc.md:25-26`.
   The guard runs before creation (`tasklib/commands/adhoc.py:139-150`); the test asserts
   the second task does not exist (`tasklib/tests/test_adhoc.py:380-388`).

## 6. Answers to the ticket's checklist

**Full wall-clock path today.** §1.1 (functions), §1.2 (states), §1.3 (decision), §1.4
(diagram). In short: `adhoc.request` → create+save → `capacity.compute` →
`review.open_adhoc` → `_adhoc_gate` → `apply_open` → per-admin
`notify.deliver_dm(adhoc_consent)`; admins decide with `review accept` → `apply_accept` →
inline `writer.write_task`; the 00:05 tick and the 09/12/17 sweep supply the only
reminders; `review.expire` at close is the terminal path.

**Every delay point, with cause.**

| # | Delay | Cause | Up to |
|---|---|---|---|
| 2.1 | second request refused | one open batch per developer | until decision |
| 2.2 | no batch after overload | developer consent not recorded | until consent |
| 2.3 | no batch after consent | manual `review open` | until an admin acts |
| 2.4 | initial DM dropped outside 09:00–17:00 | window deferral, no ledger row, no retry | next slot |
| 2.5 | weekend cliff | working-day filter on delivery | ~2 d |
| 2.6 | 17:00–00:05 silence | reminder slot definition | ~7 h |
| 2.7 | two nudges/day | cadence | until decision |
| 2.8 | decision | admin-only, no batch deadline | until close |
| 2.9 | send-back loop | whole-batch refinement + manual reopen | unbounded |
| 2.10 | accept refused after edit | overload consent bound to plan version | until consent |
| 2.11 | write | writer preflight + 00:05-only retry | ≤24 h, possibly never |
| 2.12 | expiry | sprint close + undecided | terminal |

**Intentional gates vs accidental latency.**

- Intentional gates: manager consent and its verification (`STALE_PLAN`, hashes), the
  single-open-batch rule, developer overload consent, no write into a non-active/unmapped
  sprint, close-time expiry.
- Accidental latency: the dropped `adhoc_consent` DM (no ledger row, no retry), the
  working-day filter applied to this ad-hoc notice, the 17:00–00:05 gap, the reminder-less
  manual `review open` after an overload consent, the 24 h writer retry, and the false
  "will be retried" message on a failed DM.
- Both at once: window deferral (respecting preferred hours is intentional; losing the
  message entirely is not).

**What an admin sees, where, and how soon.** §4: a private DM with task ids and hours
within seconds when in-window; otherwise a generic, thinner nudge at the next 00:05/09:00
on a working day (worst case ~2 d 6 h); nothing in any channel at any point; no message on
accept.

## Appendix A — reminder mechanics that matter here

- Catalogue entries: `awaiting_consent` (00:05 + 09:00 while a batch is open,
  `tasklib/notify.py:53-57`) and `adhoc_consent` (when a batch opens,
  `:103-107`).
- Ledger key includes the due date and sequence, so a new day produces a new nudge
  (`tasklib/notify.py:144-150`).
- `_process` order: already sent/skipped → skip; due in the future → skip; past deadline →
  skip; non-working day → skip; outside window (unless allowed) → skip
  (`tasklib/commands/scheduler.py:956-1004`).
- The 00:05 tick runs `deliver_awaiting_consent` after the writer and before the carry
  import (`tasklib/tick.py:1426-1449`); a missed tick is caught by `scheduler catch-up` at
  container start / a 09:00 sweep (`tasklib/commands/tick.py:111-166`), which can therefore
  deliver the nudge later and at a different local time.
- The `00:05` slot is the one reminder allowed outside the preferred window
  (`tasklib/commands/scheduler.py:208-211`, `allowed_outside_window`; test
  `tasklib/tests/test_scheduler.py:569-583`).

## Appendix B — verification notes

- The mid-sprint boundary is 23:59:59 on sprint day 1 (`tasklib/adhoc.py:20-39`); a request
  inside it is refused with `ADHOC_NOT_OPEN` and must use `task add`
  (`tasklib/commands/adhoc.py:123-137`).
- The ad-hoc batch freezes only its own tasks (`tasklib/review.py:484-523`), so a later
  batch does not invalidate an earlier consent; the second batch still has to wait for the
  first to be decided (`tasklib/commands/adhoc.py:139-150`).
- `review accept-all` decides every open batch and writes ad-hoc ones inline afterwards
  (`tasklib/commands/review.py:2240-2325`) — this is the one way to clear several open
  batches in a single admin action, and to unblock a later `ALREADY_REPORTED` request.
- No code path posts an ad-hoc report, a decision, or a reminder to a team or management
  channel: the sweep and the direct DM both use `send_dm`
  (`tasklib/commands/scheduler.py:1027-1039`, `tasklib/notify.py:550-552`), matching the
  capability table (`nabat-scrum-agent/vault/00_Agent_System/capabilities.md:13-15`).
