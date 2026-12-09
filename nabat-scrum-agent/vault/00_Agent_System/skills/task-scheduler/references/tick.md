# Job 2 — the 00:05 lifecycle tick

```bash
python3 /workspace/vault/00_Agent_System/skills/tasklib/cli.py \
  scheduler tick --vault /workspace/vault
```

| Intent | Command |
|---|---|
| Run the scheduled tick | `scheduler tick` |
| Rehearse the whole boundary | `scheduler tick --dry-run` |
| Tick at a fixed clock (tests/ops) | `scheduler tick --now 2026-12-03T00:05:00+03:30` |
| Catch up a missed tick | `scheduler catch-up --reason startup` |
| Read the tick state | `scheduler status` |

One tick holds the one global scheduler lock, runs every step in this order, and
makes one vault commit at the end:

1. **Registry transition** — the helper runs `sprint_state.py tick` with the
   fixed clock, `--timezone`, and `--actor scheduler`. It never re-implements a
   transition rule. A failed registry step stops the tick and records the failure.
2. **Carry close** — for each completed sprint, unanswered carry tasks become
   `unclarified`, undecided proposals become `not_approved`, and undecided review
   batches expire (`consent_expired`). Both are idempotent and resumable.
3. **Jira migration** — for each planned/active scrum sprint without a Jira
   sprint: resolve the board, create or reuse the Jira sprint, move the carried
   issues, close the previous active Jira sprint, start the new one, and attach
   the ID. A failure skips that sprint's writer, leaves tasks `approved`, and
   stays queued for the next tick.
4. **Writer** — every active scrum sprint with an attached Jira sprint is
   written with the one deterministic writer (also retries an earlier partial
   run). A kanban iteration is not written and no Jira sprint is created for it.
   Nothing is ever written into a completed or planned sprint.
5. **Carry import** — carried tasks land in the successor Draft, or are recorded
   `awaiting_next_sprint`; the overview rows are updated.
6. **Metrics snapshot** — for every completed sprint, write the immutable
   `planning/metrics-snapshot.yaml` once, after the close events and before the
   tick's commit. A second write is `SNAPSHOT_ALREADY_WRITTEN`; a sprint with no
   events writes none. `tasks_done_from_jira` is the single close-time Jira read:
   unavailable Jira records `jira_read: failed`, leaves the field null, emits no
   `task.done`, and still writes the snapshot. Never edit a closed snapshot.
7. **Announcements and anomalies** — rollover/start/end posts go to the team
   channel only after the sprint is migrated (or is kanban). A failed post keeps
   the flag false for the next tick. Anomalies go to the management channel, not
   the team channel, and are only re-posted when the set changes.
8. **Commit/push** — one commit for the tick; a push failure is reported and
   retried next tick, never force-pushed.

`01_Sprints/.scheduler-state.yaml` records `last_tick_at`, `last_tick_result`,
`last_sweep_at`, `last_sweep_result`, and `late_tick_minutes`. The container
entrypoint runs `scheduler catch-up --reason startup` before the gateway: it ticks
once when the last tick is missing or older than 25 hours. A 09:00 sweep also
catches up a stale tick when a due sprint is still `planned`. Both are idempotent;
a second catch-up is a no-op until the state is stale again.

A migration failure is `partial`, not a rollback: the registry and vault state
that succeeded stay, tasks remain `approved`, and the next tick retries. A writer
failure keeps the failed task `approved` with `write_status: failed` and never
blocks carry import or another sprint. A carry-import failure after the Jira
carry keeps the Jira move, records `vault_sync: pending`, and retries next tick.

Edge shapes: no active/planned sprint is a no-op plus an anomaly; a provisional
draft only nudges admins; a kanban iteration uses the legacy path; overlapping
non-completed sprints are `active_conflict` — write nothing and ask the admins;
adjacent sprints close, start, migrate, write, import, and announce in one tick;
a zero-task sprint has no writer and no reminders.

`--dry-run` (and the `dry_run` switch) computes the whole tick, including the
registry plan on a throwaway copy, and writes or sends nothing. Only
`MM_ADMIN_USERS` changes the switch.
