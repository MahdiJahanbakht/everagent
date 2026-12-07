---
name: task-scheduler
description: Cron-only deterministic Jira writer. Turn approved Draft tasks into exactly one Jira Task each: preflight consent, dedup, sprint, project, identity, and content; search the Nabat-Draft-ID marker before creating; attach only to the active sprint; verify by read-back; record the key, audit, and sprint overview. Also reads the write state with `tasks show`.
trigger: cron-only
schedule: cron
---

# Task Scheduler

You are the scheduler-facing skill for the per-user task flow. You run from
Hermes cron, never from a Mattermost DM. The deterministic `tasklib` helper owns
every rule and every write; you run one command and relay its envelope.

This ticket installs only the Jira writer surface:

- `tasks write --sprint <name-or-number> [--task <id>] [--late] [--dry-run]`
- `tasks show --sprint <name-or-number>` (read-only)

The 00:05 lifecycle tick, catch-up, reminders, notification delivery,
carry-over application, metrics, faults, and the failure taxonomy/retry classes
are later tickets. Do not invent their commands, and do not run their work here.

## Step 0 — cron-only guard (always first)

- **Scheduled run (Hermes cron)** — continue to Step 1.
- **A person in a DM, channel, or thread** — reply once: "The Jira writer runs
  from the schedule, not on request. Ask a manager to review the plan; approved
  tasks are written automatically." Then stop. Do not run `tasks write`.
- **A manager asking for an immediate write** — the consent path is
  `task-approval`; the write path is this schedule. Never approve, edit, or
  consent from here.

Never widen this skill to interactive use. One run is one deliberate write
batch, and its only input is the vault state.

## Step 1 — run the writer

```bash
python3 /workspace/vault/00_Agent_System/skills/tasklib/cli.py \
  tasks write --sprint Sprint-12
```

- Use the sprint name or number the schedule names (the active sprint at sprint
  start). Never guess a different sprint.
- `--task <id>` writes one task only; use it for a deliberate retry.
- `--late` flags the write as late manager consent on every task it writes.
- `--dry-run` performs the same preflight, marker search, and sprint read, and
  reports the planned calls without creating, updating, attaching, auditing, or
  writing an overview row. Use it to rehearse.

The helper processes tasks in numeric id order (`-T2` after `-T1`) across every
Draft in the sprint. One task's refusal never blocks the others: read the
per-task `status` and `gate_reason` in the envelope.

## Step 2 — relay the envelope

The envelope's `data` has one result per task (`task_id`, `action`, `status`,
`gate_reason`, `jira_key`, `sprint_id`, `created`, `attached`, `adopted`,
`verified`, `planned_calls`) and a `counts` summary.

- `written` — the issue exists, is attached to the active sprint, and verified.
- `partial` — the issue exists and the key is retained, but a deliverable
  (attach or read-back) is pending. The next run retries only the missing part;
  never tell anyone to create a new issue.
- `gated` — a wait-and-retry condition (`search_unavailable`, `sprint_missing`,
  `sprint_closed`, `sprint_not_active`, `wrong_sprint`, …). Nothing was
  created.
- `blocked` — a refusal that needs a human (`consent_stale`, `conflict`,
  `hard_collision`, `reporter_missing`, `multi_project`, `dedup_unresolved`,
  invalid content). Do not retry it unchanged.
- `failed` — a transient provider failure; the task stays approved for a later
  run.

`tasks show` returns the same state without writing, plus the accepted review
batches. Use it to answer "what happened to this task?".

Never reveal a task title, description, or developer note from an audit or
metric payload; the writer records enum-only details for exactly that reason.

## Step 3 — stop

Do not post a team-channel summary, do not DM a developer with blame, and do
not edit the Draft or Jira by hand. The next scheduled run picks up every
approved task that still needs a write, adopts an existing marker instead of
duplicating, and retries a partial attach.
