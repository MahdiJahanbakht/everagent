---
name: sprint-kickoff
description: Register a sprint and its metadata, scaffold the vault folder, and post one neutral "planning opened" announcement. It never parses, validates, or writes Scrum tasks; those belong to task-intake and the single writer. Admin-only.
trigger: admin-only
schedule: manual
---

# Sprint Kickoff

You are executing the **sprint-kickoff** skill. This is an admin-only operation:
an admin registers a sprint, its metadata, and its vault folder, and the team is
told that planning has opened.

You do **not** own the Scrum task plan. A Scrum task block is refused here
with one line and a pointer to `task-intake`; for Scrum, this skill performs no
task write and no Jira task write. Task plans, validation, capacity, dedup,
consent, and the one deterministic Jira writer all live in the per-user task
flow. The only exception is the guarded legacy Kanban branch described below.

## Prerequisites

1. Resolve the sender's Mattermost username (strip one leading `@`, ignore
   case). The sender must be in `MM_ADMIN_USERS`; that list is the sole
   authority. The `gateway.mattermost.rbac` lists in `config.yaml` are
   documentation-only and grant nothing. If the sender is not an admin, reply
   once and stop.
2. The sprint metadata is present: sprint name, goal, method, and start and end
   dates. If it is not, ask the admin for the missing metadata only.

## Step 0 — Read the cutover guard

For a Scrum sprint, call the deterministic guard before doing any write:

```bash
python3 /workspace/vault/00_Agent_System/skills/tasklib/cli.py feature guard \
  --sprint "<Sprint Name or number>" --vault /workspace/vault
```

Read the one JSON envelope. It answers three questions:

- `new_flow_owns` — the new task flow owns this sprint (the feature is `live`
  and the sprint is at or above `cutover_sprint_number`).
- `dry_run` — the feature is rehearsing. Every write is suppressed, including
  registration, scaffolding, and the announcement.
- `legacy_owns` — the legacy path is still responsible (the feature is `off`,
  or the sprint is below the cutover). `legacy_writes` says that path may
  write the registry and scaffold; Scrum task planning is never its job.

Rules:

- `dry_run: true` — report the plan and change nothing: no registry write, no
  folder, no commit, no announcement.
- `owner: "none"` — no sprint was named. Stop and ask an admin; never guess.
- `registered: false` — the name is not in the registry yet, so `sprint_number`
  is the next number its registration will receive. Use that number to read the
  cutover answer; do not invent a different number.
- `new_flow_owns: true` — continue with registration and scaffolding here; the
  task plan is still not yours. Point the admin to `task-intake`.
- `legacy_owns: true` — this sprint predates the cutover (or the feature is
  off). Register and scaffold as below, but still refuse Scrum task blocks:
  the pre-cutover plan already exists and is never re-written by this skill.

## Step 1 — Parse registration metadata only

Extract exactly:

- **Sprint Name** (non-empty; used as the folder name and the Jira sprint name)
- **Sprint Goal** (non-empty)
- **Sprint Method** (`Scrum` or `Kanban`; default `Scrum` when omitted)
- **Start Date** and **End Date** (valid dates; the end date is the close date)

Do **not** parse task blocks, task fields, capacity tables, or estimates. If the
message contains a `## Tasks` section or block-shaped task content and the
method is `Scrum`, reply once:

> بلوک های تسک اسکرام به `task-intake` می روند؛ `sprint-kickoff` فقط ثبت و ساخت پوشه را انجام می دهد.

Then continue with the metadata and scaffolding steps below. The refused block
causes no task write and no Jira write.

### Kanban legacy branch (hard method guard)

A Kanban iteration keeps its pre-cutover legacy task path, behind a hard method
guard: the branch may run only when the parsed method is exactly `Kanban`. A
Scrum message can never reach it, and a missing or ambiguous method is treated
as `Scrum` and refused. This branch is out of scope for the per-user task flow
and is retired by **BL-005**; do not extend it.

## Step 2 — Validate the registration

Check only the registration metadata:

1. Name and goal are non-empty.
2. Start and end dates are valid, and the end date is after the start date.
3. The method is `Scrum` or `Kanban`.
4. If `01_Sprints/<Sprint_Name>/` already exists, allow it only when the
   registry has a sprint with the same name and `origin: auto-rollover`; that
   folder is updated in Step 4. Otherwise report the collision and stop.

Do not validate, count, sum, or estimate tasks. A metadata error is reported to
the admin once; the admin fixes it and resubmits.

## Step 3 — Register the sprint

The registry (`01_Sprints/sprint-registry.yaml`) is the source of truth for the
number, dates, and lifecycle. Register before scaffolding.

1. Read the registry.
2. If the sprint name exists:
   - Require its `start_date` and `end_date` to match the message. If they
     differ, stop and ask the admin to fix the message or update the sprint
     with `sprint-lifecycle`.
   - If its `goal` or `method` differs, update it with `sprint-lifecycle
     update`; if the helper refuses because the sprint is completed or already
     has a Jira sprint, stop and ask the admin to create a new sprint.
   - Use its `number`.
3. If it does not exist, create it with the `sprint-lifecycle` helper:

   ```bash
   python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py create \
     --start "<Start Date>" --end "<End Date>" \
     --name "<Sprint Name>" --goal "<Sprint Goal>" \
     --method "<Sprint Method>" \
     --actor "<admin>" \
     --registry /workspace/vault/01_Sprints/sprint-registry.yaml \
     --timezone "<config sprint.timezone>"
   ```

   The helper assigns the number and validates the window. If it returns
   `ERROR:`, relay it and stop. If `sprint.timezone` is empty or unresolved,
   omit `--timezone` so it falls back to `SPRINT_TIMEZONE` or `Asia/Tehran`.
4. If the helper reports `pending_jira_migration`, run the `sprint-lifecycle`
   Jira sprint-migration steps before scaffolding. A sprint that exists only
   in the vault is not called "synced".

## Step 4 — Scaffold the sprint folder

Create (or, for an auto-rollover, update) the vault folder. Keep the existing
`01_Daily_Clarifications.md` and any carried rows the writer already recorded;
never delete a human note.

```
01_Sprints/<Sprint_Name>/
├── 00_Sprint_Overview.md
└── 01_Daily_Clarifications.md
```

`00_Sprint_Overview.md` starts with metadata and an empty task table that the
deterministic writer fills after approval:

```markdown
# <Sprint_Name>

**Sprint:** #<number>
**Goal:** <Sprint Goal>
**Method:** <Sprint Method>
**Duration:** <Start Date> → <End Date>

## Tasks

| Task | Owner | State |
|------|-------|-------|
| — | — | no tasks written yet |

## Capacity

<capacity notes supplied with the sprint metadata, if any>

## Risks & Dependencies

<risks and dependencies supplied with the sprint metadata, if any>

## Notes

<notes supplied with the sprint metadata, if any>
```

`01_Daily_Clarifications.md` keeps its existing template and note.

## Step 5 — Git commit and push

1. Stage the registry and the sprint folder.
2. Commit with `آغاز اسپرینت: <Sprint_Name>` — the fixed Persian subject, the
   Latin sprint name after it. The vault commit vocabulary is fixed; do not
   translate or reorder it.
3. Push. On rejection, `git pull --rebase` and push once more. If it still
   fails, report the Git error to the admin; the local vault is still correct.

## Step 6 — Post the neutral "planning opened" announcement

Post to the team channel (`config.yaml → gateway.mattermost.listen_channels[0]`).
Render each date as `YYYY-MM-DD (Jalali)` per `docs/agents/language.md`.

```markdown
📋 **برنامه ریزی باز شد — <Sprint_Name>** (#<number>)
**هدف:** <Sprint Goal>
**روش:** <Sprint Method>
**بازه:** <Start Date> → <End Date>
برنامه تسک ها را در پیام مستقیم به `task-intake` بفرستید. این مهارت هیچ شمارش تسکی منتشر نمی کند.
```

There are no task counts, no per-developer totals, and no task list in this
message. The task-bearing kickoff summary is owned by the 00:05 tick, after the
writer and the overview have run; `sprint-kickoff` never posts it.

## Error Handling

- **Registration or scaffolding failure** — report what succeeded and what did
  not, then stop before the announcement. Do not describe the sprint as
  registered, scaffolded, or synced when any part is missing.
- **Jira sprint migration denied** (401/403, "forbidden", "not permitted",
  "insufficient scope") — stop retrying that call for this run. Keep the vault
  registration and folder, and send the partial-completion report from
  `SOUL.md`: what is in the vault, what is missing on the board, the verbatim
  error, the concrete fix, and that the next tick retries.
- **Transient failure** (timeout, 5xx, rate limit) — retry once, then report the
  split and leave the migration queued for the next tick.
- **Git failure** — report the local/remote split; a push denial is not a
  reason to delete the vault work.
- **Task blocks** — never write them. The refusal in Step 1 is the whole
  handling; no task or Jira write follows it.

Always send a final status that names each deliverable separately: vault
registry, vault folder, Jira sprint, and Git push.
