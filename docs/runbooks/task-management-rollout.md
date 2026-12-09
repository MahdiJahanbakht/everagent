# Task Management Rollout and Rollback Runbook

Operator runbook for the per-user task flow (spec #17, decision D19). It covers
the staged rollout, the cutover rule, the kill-switch drill, the rollback we
rehearse and the rollback we execute, the communication plan, and the sign-off.

Read with:

- `docs/agents/deployment-sync.md` — the image, container, and vault sync rule.
- `nabat-scrum-agent/VERIFICATION.md` — the manual checks beside `verify.sh`.
- `nabat-scrum-agent/vault/00_Agent_System/skills/task-approval/SKILL.md` — the
  admin commands used below.

The flow is behind `01_Sprints/.task-feature.yaml` with `mode: off | dry_run |
live`. The switch is **fail-closed**: missing, unreadable, or unknown reads as
`off`. Only an admin in `MM_ADMIN_USERS` may change it, and every change is
audited. Removing the two cron jobs remains the emergency stop independent of
the switch.

---

## 1. Roles

| Role | Who | Decides |
|---|---|---|
| Operator | whoever runs the container and `verify.sh` | deploy, rebuild, recreate |
| Admin | anyone in `MM_ADMIN_USERS` | feature mode, cutover number, pilot acceptance, sign-off |
| Developer | a mapped `developers[]` entry | their own Draft; receives the pilot DMs |
| Incident owner | the admin on call during Stage 2 | rollback trigger call |

A person may hold more than one role, but the self-decision exclusion still
applies: no admin approves their own review batch, peer request, or fault.

---

## 2. Preconditions

1. `nabat-scrum-agent` `main` matches `origin/main` and the image was built
   from it (`docs/agents/deployment-sync.md`).
2. The vault is clean at `origin/main`; `01_Sprints/sprint-registry.yaml` is
   the runtime copy, not a repo mirror entry.
3. `JIRA_MCP_URL`, `JIRA_TOKEN`, `MATTERMOST_URL`, `MATTERMOST_BOT_TOKEN`,
   `MM_ADMIN_USERS`, and `MM_MANAGEMENT_CHANNEL` are set. `JIRA_PROJECT_KEY`
   names exactly one project and `jira.service_username` is set for the
   reporter fallback.
4. The committed vault contains `99_Templates/{task-draft,manager-plan-review,`
   `carry-over-review,dedup-log,team-metrics}-template.md` (the five artifact
   contracts).
5. `./verify.sh --section tasks` reports **0 failed** in the worktree and,
   after deploy, inside the container.

---

## 3. Cutover rule

The new flow owns only sprints **registered at or after Stage 2** and at or
above `cutover_sprint_number`. Any sprint that is already planned or active at
Stage 2 keeps the legacy `sprint-kickoff` path until it closes. There is no
backfill and no sprint migration.

- `cutover_sprint_number` is set with the Stage 2 `live` switch change.
- A sprint below the cutover is owned by `sprint-kickoff`; a sprint at or above
  it is owned by the task flow.
- The registry has no sprints today, so the cutover migration is a no-op; the
  number still has to be set so the first registered sprint is unambiguous.
- `sprint-kickoff` registers and scaffolds a Scrum sprint but never writes
  Scrum tasks. Bulk task blocks go to `task-intake`.

### Enabling in the middle of a sprint

The rule above is the default, not a technical restriction. The cutover is a
number in the switch (`cutover_sprint_number`): a sprint whose registry number is
at or above it is owned by the task flow. Lowering it to the currently active
sprint is allowed when an admin decides that sprint must use the flow; record the
reason in the `feature mode` command. It changes ownership only — it does not
backfill tasks, rewrite a sprint, or move Jira issues.

What the number controls:

| Sprint number | `cutover: 4` | `cutover: 5` |
|---|---|---|
| 1–3 (completed) | legacy | legacy |
| 4 (active) | task flow, writer enabled | legacy, **writer skipped** |
| 5+ | task flow | task flow |

**The half-state to avoid.** `live` with a cutover *above* the active sprint
opens intake for it (the commands check `mode`, not the per-sprint guard) but
`tasks write` and the tick skip it with `below_cutover`. Tasks can then be added
and accepted and never produce a Jira issue. If the active sprint must work
end-to-end, set the cutover to that sprint's number; if it must stay untouched,
expect intake for it to be blocked or unwritten.

Check before announcing: `feature guard --sprint "<Sprint>"` must report
`owner: task-flow` and `new_flow_writes: true` for any sprint the team will use.

---

## 4. Stages

| Stage | Mode | Duration | Exit gate |
|---|---|---|---|
| 0 — inert deploy | `off` | one deploy | image, container, vault synced; `verify.sh` 0 failed |
| 1 — dry-run cycle | `dry_run` | one full sprint cycle | zero DMs, Jira calls, vault mutations; admin accepts the rollout report; kill-switch drill passed |
| 2 — live pilot | `live`, cutover set | one full team sprint | one sprint with zero duplicate issues, zero unconsented writes, zero closed-sprint writes, zero duplicate reminders; every write read-back verified; no `write_stuck` without an admin decision |
| 3 — close-out | `live` | — | six production-ready conditions met; admin sign-off recorded below |

### Stage 0 — inert deploy

- [ ] Build the image from the committed `nabat-scrum-agent/` tree and recreate
      the container (`docker compose build && docker compose up -d --force-recreate`).
- [ ] Confirm the image build ran both unit discover targets (tasklib and
      sprint-lifecycle) after copying the vault.
- [ ] Confirm `01_Sprints/.task-feature.yaml` reads `mode: off` (or is absent).
- [ ] Confirm both cron jobs are registered and are no-ops while `off`.
- [ ] Run `docker compose exec -T nabat-scrum-agent /app/verify.sh` and record
      `Results: … 0 failed`. The `tasks` section must include green unit suites,
      `templates verify --all --strict`, the single-writer check, the
      fail-closed switch probe, and the writer smoke.
- [ ] Push the vault and confirm `HEAD == origin/main`, clean worktree,
      hermes-owned credentials (`verify.sh --section git`).
- [ ] Do not send a team announcement; the flow is invisible until Stage 1.

### Stage 1 — dry-run cycle

- [ ] Set the rehearsal mode for one full cycle:

      python3 /workspace/vault/00_Agent_System/skills/task-approval/helper.py \
        feature mode --mode dry_run --actor <admin> --reason "stage 1 rehearsal"

- [ ] Run one tick and one sweep per day (or let cron do it) and confirm the
      envelopes are `DRY_RUN` with `details.planned` and no sends.
- [ ] At the end of the cycle, produce the rollout report from the tick/sweep
      output: every transition, review batch, carry proposal, and Jira call it
      *would* have made.
- [ ] Verify zero DMs, zero Jira writes, and zero vault mutations for the whole
      cycle (git status clean, no new Draft/review/carry/dedup/metrics files).
- [ ] Run the kill-switch drill (§5) and record it.
- [ ] An admin reviews the report and writes "Stage 1 accepted" in the sign-off
      table. Do not proceed on silence.

Exit: admin acceptance + passed drill + zero sends/writes.

### Stage 2 — live pilot

- [ ] Choose the first sprint number registered after the switch change and set
      both fields in one command:

      python3 /workspace/vault/00_Agent_System/skills/task-approval/helper.py \
        feature mode --mode live --actor <admin> \
        --cutover-sprint-number <N> --reason "stage 2 live pilot"

- [ ] Take one last vault backup: `git tag pre-pilot-<date>` and push the tag.
- [ ] Send the Stage 2 team note and the per-developer DM (§6), one sprint
      before the pilot starts.
- [ ] Watch the first 00:05 tick after the sprint becomes active: migration,
      writer, and carry import each report separately in the envelope.
- [ ] Daily: run `tasks show --sprint <sprint>` and `scheduler status`; confirm
      no `write_stuck`, no gated write older than 24h, no duplicate reminders.
- [ ] At close: confirm the snapshot is written once, carry opened (the 09:00
      sweep opens it on the second-to-last working day), and the pilot metrics
      match the review/carry records.
- [ ] Record the pilot result in the sign-off table. Any rollback trigger (§7)
      stops the stage immediately.

### Stage 3 — close-out

- [ ] Confirm all six production-ready conditions (§8) with links to the
      evidence (verify output, dry-run report, pilot report, drill record).
- [ ] Keep `mode: live`. Do not change the cutover number retroactively.
- [ ] Record admin sign-off below.
- [ ] Only now send the close-out note; no individual metrics go to any team
      channel.

---

## 5. Kill-switch drill

Run against a **throwaway copy** of the vault first; repeat against the live
vault in a quiet window in Stage 1. The drill proves that `off` stops every
write path, not just the DM path.

```bash
CLI=/workspace/vault/00_Agent_System/skills/tasklib/cli.py
export MM_ADMIN_USERS=<admin>
V=/tmp/kill-switch-drill/vault     # a copy: cp -a /workspace/vault "$V"

# 1. Baseline: a real Draft exists and the switch is live.
python3 "$CLI" feature mode --mode live --actor <admin> --vault "$V"
before=$(sha256sum "$V/01_Sprints/<Sprint>/drafts/<dev>.md")

# 2. Disable.
python3 "$CLI" feature mode --mode off --actor <admin> \
  --reason "kill-switch drill" --vault "$V"

# 3. Prove no-ops. Each must return ok:false, code:FEATURE_DISABLED (exit 2)
#    and leave the Draft byte-identical.
python3 "$CLI" task add --sprint <Sprint> --developer <dev> --title Drill \
  --cause drill --proposed-solution drill --criterion drill --hours 1 \
  --actor <dev> --vault "$V"
python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/tick.py tick \
  --vault "$V" --now <iso>
python3 "$CLI" tasks write --all --dry-run --vault "$V"

# 4. Enable again and prove one write works.
python3 "$CLI" feature mode --mode live --actor <admin> \
  --reason "drill complete" --vault "$V"
after=$(sha256sum "$V/01_Sprints/<Sprint>/drafts/<dev>.md")
[ "$before" = "$after" ] && echo "drill PASS"
```

Pass criteria: disable/enable both succeed; every Stage-3 command fails closed
with `FEATURE_DISABLED`; the Draft, review, carry, dedup, metrics, and ledger
files are unchanged while off; one ordinary command works after re-enable.
Unknown or unreadable switch contents must also read `off` (the `verify.sh`
tasks section probes this in a temp vault).

The emergency stop that does not depend on the switch is still: remove or
disable both cron jobs, then set `off`.

---

## 6. Communication plan

All messages are neutral and name no individual's metrics. Never post a
review batch, capacity gap, fault proposal, or per-developer number in a team
channel.

| When | Channel | Audience | Content | Owner |
|---|---|---|---|---|
| Stage 1 start | DM | admins | rehearsal mode on; no writes; what the report will show | Operator |
| Stage 1 accepted | DM | admins | zero sends/writes confirmed; drill result; proceed to pilot | Admin |
| Stage 2 start | team channel | whole team | what changes for developers, when the pilot starts, the one command to begin (`plan sprint` / `add task`), and that planning is still with the manager | Admin |
| Stage 2 start | DM | each pilot developer | their Draft link, the reminder window, the `submit` step, and who to ask | Admin |
| Stage 2 daily | DM | admins | `write_stuck`, gated writes older than 24h, anomalies only | Operator |
| Stage 2 close | DM | admins + each developer | pilot result, what was verified, any correction path | Admin |
| Stage 2 close | team channel | whole team | thanks and the outcome in one paragraph; no individual data | Admin |
| Rollback | DM | admins | trigger, what was disabled, what is preserved | Incident owner |
| Rollback | DM | affected developers | writes paused, what happens to their Draft/Jira issues, when they hear next | Admin |
| Re-enable | DM | admins | fix, `verify.sh` result, re-entry at Stage 1 | Admin |

---

## 7. Rollback

### Triggers (any one is sufficient)

- A Jira write without a matching current consent bundle.
- Two issues carrying the same `Nabat-Draft-ID`.
- A write into a completed sprint.
- A duplicate reminder.
- Any metrics or fault disclosure to a team channel or to the wrong person.
- A corrupt consent, state, or ledger record that the validators reject.

Not triggers: a single gate, a transient retry, or a `write_stuck` with an
explicit admin decision to keep retrying.

### Steps

1. **Stop writes.** Set the switch off:

       python3 …/task-approval/helper.py feature mode --mode off \
         --actor <admin> --reason "<trigger>"

   Then remove or disable both cron jobs so no tick or sweep is attempted.
2. **Freeze the vault.** Commit whatever the helper already wrote and push it,
   then tag: `git tag rollback-<date>-<trigger> && git push origin <tag>`.
   The tag is the restore point.
3. **Redeploy the previous image** (the last image that passed `verify.sh`
   with the feature off) and recreate the container per
   `docs/agents/deployment-sync.md`. If the fault is in the helper code, this
   restores it; if it is data, step 5 handles it.
4. **Leave Jira untouched.** Never delete issues, bulk-edit descriptions, or
   move sprints by hand. Reconcile read-only:

       python3 …/task-approval/helper.py tasks audit --sprint <sprint> \
         --actor <admin> --since <iso>   # read-only, owner task-approval

   Report the exact keys and the expected-vs-actual state; Jira is the source
   of truth and the next writer adopts existing issues by marker.
5. **Restore data surgically per the one-file rule.** When the fault is one
   artifact or state file, restore only that file from the tag:

       git checkout <tag> -- 01_Sprints/<Sprint>/planning/manager-review.md
       git commit -m "rollback: restore manager-review.md from <tag>"

   One file, one commit, additive history. Do not restore the whole sprint
   directory when one file is corrupt: reviews, carry records, dedup logs, and
   metrics logs reference each other, and replacing all of them can point a
   consent at a task hash that no longer exists.

   The feature switch (`01_Sprints/.task-feature.yaml`) is runtime-only and is
   never committed (D16), so `git checkout <tag> -- 01_Sprints/.task-feature.yaml`
   cannot restore it. Re-run `task-approval/helper.py feature mode …` with the
   intended mode and cutover, or copy the switch from the pre-rollback backup.
6. **No wholesale rewrite.** Never `git reset --hard`, never force-push the
   vault, never rebase away a rollback, never regenerate a whole sprint's
   artifacts from scratch. History is the audit trail; corrections are new
   commits and new append-only entries. If a file cannot be repaired
   surgically, stop and escalate rather than rewriting the sprint.
7. **Notify** per §6: management first, then affected developers. Name the
   trigger class, not a person.
8. **File an agent-failures note** with the trigger, the timeline, the
   command/envelope evidence, and the corrective action.
9. **Re-enable only after** the fix is committed, the full
   `docker compose exec -T nabat-scrum-agent /app/verify.sh` reports 0 failed,
   and an admin accepts re-entry at **Stage 1** (dry run). Do not jump straight
   back to `live`.

### What a rollback does not do

- It does not delete Jira issues, comments, or worklogs.
- It does not move issues between sprints (only the automatic carry moves).
- It does not rewrite vault history or edit a prior append-only section.
- It does not backfill a missed sprint.

---

## 8. Production-ready conditions (all six)

| # | Condition | Evidence |
|---|---|---|
| 1 | `verify.sh` 0 failed | saved run output, image and commit SHA |
| 2 | One dry-run cycle with zero sends/writes, accepted by an admin | Stage 1 report + sign-off row |
| 3 | One live sprint with zero duplicate issues | pilot report, Jira search by `Nabat-Draft-ID` |
| 4 | Zero writes without current consent, zero closed-sprint writes | writer envelope + `tasks audit --since` |
| 5 | Zero duplicate reminders; every write read-back verified | scheduler ledger + writer read-back results |
| 6 | No `write_stuck` without an explicit admin decision; kill-switch and rollback rehearsed; admin sign-off recorded | drill record, rollback record, sign-off table |

---

## 9. Sign-off

| Date | Stage | Condition / decision | Evidence | Admin | Result |
|---|---|---|---|---|---|
| | 0 | image, container, vault synced; `verify.sh` 0 failed | | | |
| | 1 | dry-run cycle zero sends/writes | | | |
| | 1 | kill-switch drill passed | | | |
| | 2 | cutover number set for the first post-Stage-2 sprint | | | |
| 2026-12-09 (۱۸ آذر) | 2 | Live entry mid-sprint: cutover 4 on the active Sprint-4, without a Stage 1 dry-run cycle | `feature show`, `feature guard --sprint Sprint-4`, `tasks write --all --dry-run` | m.jahanbakht | Admin requested the deviation; recorded here |
| | 2 | pilot sprint: no duplicate issues / unconsented writes / closed-sprint writes / duplicate reminders | | | |
| | 2 | every write read-back verified; no open `write_stuck` | | | |
| | 3 | six production-ready conditions met | | | |
| | 3 | mode stays `live`; flow owned by the task skills | | | |

A blank row is not an approval. Silence is never consent.

---

## 10. Rehearsal record — 2026-12-08

Environment: worktree `ticket/42-verification`, repository vault copied to
`/tmp/opencode/t42-rehearsal/vault`, `MM_ADMIN_USERS=alice.admin`, Python from
`/tmp/opencode/venv`. Nothing here touched the live container, the live vault,
Jira, or Mattermost.

### Executed

| Rehearsal | Command | Observed |
|---|---|---|
| Gate self-test | `./verify.sh --self-test` | 3 passed; a planted Jira write outside the writer and a planted Mattermost post outside the transport both fail; the real writer/transport/fixture/tests do not |
| Strict artifacts | `templates verify --all --strict --vault <copy>` | passed: 5 contracts, 3 live artifacts (Draft, manager review, metrics log), 0 errors |
| Dry-run tick | `sprint-lifecycle/tick.py tick --vault <copy> --now 2026-12-05T00:05:00+03:30` | `DRY_RUN`; `commit: skipped (dry_run)`; anomaly post `planned`, not sent; no file changed |
| Dry-run sweep | `scheduler sweep --vault <copy> --now 2026-12-05T09:00:00+03:30` | `DRY_RUN`; `details.planned: []`; no DM, no ledger, no file changed |
| No-mutation proof | `find` before/after + `diff` | identical file lists: no Draft, review, carry, dedup, metrics, lock, or temp file appeared |
| Writer smoke, Jira down | `tasks write --all --dry-run` with no `JIRA_MCP_URL` | `DRY_RUN`; one task `gated` with `search_unavailable`; zero write calls; the gate classifies this as a warning |
| Kill-switch drill | disable → `task add` / `tick` → enable → `task add` | disable and enable succeeded; both commands returned `FEATURE_DISABLED` (exit 2) while off; the Draft hash was byte-identical; the post-enable add succeeded |
| Fail-closed probe | `feature show` on unknown and unreadable switch files | both resolved to `off` |
| Surgical restore | `git checkout <tag> -- 01_Sprints/<Sprint>/planning/manager-review.md` + commit | only that tracked file restored; an unrelated good edit in another file survived; no `reset --hard`, no force-push |
| Switch restore | re-run `task-approval/helper.py feature mode --mode <mode> --cutover-sprint-number <N> --actor <admin>` | the runtime-only `.task-feature.yaml` is restored by the admin command (or a backup), never by `git checkout` |

### Documented, not executed (out of scope for this rehearsal)

- Building and recreating the container from the new image.
- Repeating the drill against the live vault and live Mattermost.
- Stage 1 over a real sprint cycle with real developer DMs.
- Stage 2 live pilot and its Jira writes/read-backs.
- The rollback step that redeploys the previous image and the live
  `tasks audit --since` reconciliation (no live Jira access here).

Those steps stay as above and are executed by the operator during the real
rollout; they were rehearsed only at the helper/vault level where the
filesystem and CLI can prove behavior offline.

---

## 11. Known follow-ups (deliberately deferred)

These are recorded so they are not silently ignored; none blocks the rollout.

- **`request question` stays.** It is the reading of D9's "ambiguity is a
  question" for the target: a question-only reply relays to the creator without
  accepting, declining, or counting the request. Removing it would force the
  target to choose an outcome before clarifying scope.
- **#42 admin sign-off stays pending.** The Stage 3 sign-off row is a human
  decision with real pilot evidence; an agent must not fill it in.
- **Naming `template` vs `templates`.** The user-facing commands stay
  `task template` (one pasted template) and `templates verify` (the contract
  set); the internal modules are now `template_ingest.py` and
  `template_verify.py` so the code is unambiguous. The CLI verbs were not
  renamed because they are the documented user surface.
- **Duplicated cron strings.** The 09/12/17 sweep string appears in
  `config.yaml`, `capabilities.md`, and the manifest as documentation pointers;
  the runtime entry point is the only executor. Centralising it is a follow-up.
- **Inert documentation-only config.** The `schedules.task-sweep` block and the
  RBAC allowlists are marked `documentation_only`; they never grant authority.
  Replacing them with generated docs is a follow-up.
