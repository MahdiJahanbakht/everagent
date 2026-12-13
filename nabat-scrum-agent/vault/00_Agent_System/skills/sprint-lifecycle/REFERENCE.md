# Sprint Lifecycle — Reference

## Registry

`01_Sprints/sprint-registry.yaml` is the single source of truth for sprint numbers, dates, and status. The helper writes it atomically; the skill never edits it by hand.

```yaml
version: 1
sprints:
  - number: 12
    name: Sprint-12
    goal: "Ship the auth hardening"
    method: scrum             # scrum | kanban
    start_date: "2026-01-05"
    end_date: "2026-01-18"
    status: active            # planned | active | completed
    created_by: mahdi
    created_at: "2026-01-02T10:00:00+00:00"
    updated_by: mahdi
    updated_at: "2026-01-05T00:05:00+00:00"
    started_at: "2026-01-05T00:05:00+00:00"
    ended_at: null
    announcements:
      start: false
      end: false
    jira_sprint_id: "10002"    # set after Jira migration
    origin: auto-rollover      # empty for admin-created sprints
    carried_from: Sprint-11
    carried_task_keys:
      - PROJ-142
```

**Fields.** `number` is sequential and never reused. `name` defaults to `Sprint-<number>`. `method` is `scrum` (default) or `kanban`. `start_date` and `end_date` are calendar dates (`YYYY-MM-DD`). `status` moves only `planned → active → completed`. `announcements` records whether the team channel has seen the start/end post; a false value makes the next tick retry. `origin`, `carried_from`, and `carried_task_keys` describe an automatic rollover. `jira_sprint_id` stores the Jira sprint attached to any scrum sprint, whether it came from a manual create/start or an automatic rollover.

**Date semantics.** `start_date` and `end_date` are inclusive calendar days: the sprint is live from 00:05 on `start_date` through the end of `end_date`, and the 00:05 tick on the following day completes it. `end_date` may equal `start_date` (a one-day sprint). Adjacent sprints never share a day: one may start the day after another ends, so a two-week sprint runs Tuesday → Monday.

## Helper

`python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py <command> [options]`

Common options:

- `--registry PATH` — default `01_Sprints/sprint-registry.yaml` (resolved from the vault root).
- `--timezone IANA` — default `$SPRINT_TIMEZONE` or `Asia/Tehran`.
- `--today YYYY-MM-DD` — override the clock; used by tests and manual catch-up.
- `--actor NAME` — audit trail.

| Command | Purpose |
|---|---|
| `create --start DATE --end DATE [--name TEXT] [--goal TEXT] [--method scrum\|kanban]` | Allocate the next number and create a sprint. `--method` defaults to `scrum`. Active immediately when `start_date ≤ today ≤ end_date`. |
| `start --number N` | Start a planned sprint that is due (`start_date ≤ today ≤ end_date`). |
| `end --number N` | Complete an active sprint now. |
| `update --number N [--name TEXT] [--goal TEXT] [--method scrum\|kanban] [--start DATE] [--end DATE]` | Change admin-editable properties. Method changes are refused after a Jira sprint is attached or after completion. |
| `list` | Every sprint, plus `next_number`. |
| `status --number N` | One sprint with days-until-start or days-remaining. |
| `tick` | Apply due transitions, create rollovers, report pending announcements/Jira migrations/anomalies. |
| `mark-announced --number N --event start\|end` | Clear a pending announcement after a successful post. |
| `attach-jira --number N --sprint-id ID` | Store the Jira sprint ID after a rollover migration. |

Every command prints JSON on success and `ERROR: ...` on stderr with exit code 2. Relay the error and change nothing.

### Lifecycle tick helper

`python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/tick.py <tick|catch-up|status> [options]`

The thin entry point over `tasklib ... scheduler tick|catch-up|status`. It prints
one JSON envelope and uses the same exit codes.

| Command | Purpose |
|---|---|
| `tick [--now ISO] [--dry-run]` | Run the deterministic 00:05 tick: registry transition, carry close, review expiry, Jira migration, writer, carry import, announcements/anomalies, one commit. |
| `catch-up [--reason startup\|sweep] [--now ISO] [--dry-run]` | Run one tick only when `last_tick_at` is missing or older than 25 hours. `--reason sweep` additionally requires a due sprint that is still `planned`. A second call is a no-op. |
| `status` | Read the switch, the scheduler state, and the notification ledger summary. |

`01_Sprints/.scheduler-state.yaml` (written atomically, one record lock):

```yaml
schema_version: 1
last_tick_at: "2026-12-03T00:05:00+03:30"
last_tick_result: ok          # ok | partial | dry_run
last_sweep_at: "2026-12-03T09:00:00+03:30"
last_sweep_result: ok
late_tick_minutes: 1440
last_anomaly_fingerprint: "<sha256>"   # avoids re-posting the same anomaly
```

The container entrypoint runs `catch-up --reason startup` before the gateway.
The tick and the sweep share one global scheduler lock (`01_Sprints/.locks/scheduler`);
a held lock exits without sending or writing and waits for the next cron run.
`--dry-run` and the `dry_run` switch compute the whole tick, including the
registry plan on a throwaway copy, and write/send nothing.

**Failure behavior.** A failed registry step stops the tick. A failed Jira
migration leaves the sprint active in the vault, keeps its tasks `approved`, and
skips that sprint's writer for the run. A failed task write stays `approved` with
`write_status: failed`. A failed carry import keeps the Jira carry and records
`vault_sync: pending`. A failed announcement leaves the `announcements` flag
false. Every failure is in the envelope and retried by the next tick; none rolls
back a step that already succeeded.

**Edge shapes.** No active/planned sprint: no-op plus a `no_open_sprint` anomaly.
Provisional Draft: admins are nudged, nothing is written. Kanban: no Jira sprint
and no writer (legacy path). Overlapping non-completed sprints: `active_conflict`,
nothing written, admins asked. Adjacent sprints: one tick closes, starts,
migrates, writes, imports, and announces both. Zero-task sprint: no writer and
no reminders.

**Validation** (enforced by the helper):

- `end_date` is on or after `start_date`; a one-day sprint is valid.
- A new sprint's end date must be today or later; a past-only window is rejected.
- No overlap with a non-completed sprint. Windows are inclusive (`[start, end]`), so adjacent sprints must not share a day.
- At most one active sprint.
- An active sprint cannot be given an end date before today; use `end`.
- Completed sprint dates are historical; their name/goal can still be edited.
- A planned sprint's end date must be today or later.
- A planned sprint is activated by `update` when the new dates make it due.

**Status rules:**

| From | To | Trigger |
|---|---|---|
| planned | active | `tick` when `start_date ≤ today ≤ end_date`, or `start`, or an `update` that makes it due |
| active | completed | `tick` when `today > end_date`, or `end` |
| completed | — | terminal |

A planned sprint whose window ended (`today > end_date`) while the agent was down is reported by `tick` as a `missed_window` anomaly; it is not guessed into a status.

## Scrum vs Kanban

`method` is per sprint:

- **`scrum`** — the default. Jira sprint migration applies to every scrum sprint, not only rollovers: the skill creates or reuses a Jira sprint with the same name on the scrum board, moves carried issue keys, closes the previously active Jira sprint, starts the new one when the registry sprint is active, and stores `jira_sprint_id`. `create`, `start`, and `update` return `pending_jira_migration` for an unsynced scrum sprint; `tick` keeps retrying it until `attach-jira` records the ID. A planned sprint creates a `future` Jira sprint and leaves the board's active sprint alone.
- **`kanban`** — a timeboxed kanban iteration tracked in the registry and vault. Jira kanban boards do not have sprints, so the rollover **does not create a Jira sprint**; `pending_jira_migrations` excludes kanban sprints. Unfinished tasks are still carried in the vault overview and remain on the Jira kanban board.

Admins set the method on create (`--method kanban`) or update it before the sprint has a Jira sprint attached. Completed sprint methods are historical. The automatic rollover inherits the closed sprint's method; to use a different method next, create the next sprint manually before the current one ends.

### Jira board selection

For scrum rollovers, the board is resolved by `jira_board.py` in this order:

1. `jira.board_id` if it is a **scrum** board.
2. `jira.board_name` after applying `jira.board_aliases` (comma-separated `alias=target` pairs), matched against the scrum boards returned by `getAgileBoards` (no project filter, `limit=50`) after lowercasing and removing spaces, hyphens, and underscores. `nabat-scrum=NAB-Scrum` resolves the alias; `NAB-Scrum` and `NAB_SCRUM` normalize to the same key. Exactly one match is required.
3. If neither yields exactly one scrum board, the skill lists the boards, DMs the admins, and pauses Jira migration. The pending migrations stay queued until `.env` is updated with `JIRA_BOARD_NAME` or `JIRA_BOARD_ID`.

The skill never silently picks the first board. Kanban iterations do not use a Jira board for sprint migration.

Helper: `python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/jira_board.py --boards <json> [--board-id ID] [--board-name NAME] [--aliases "a=b,c=d"]`. Tests: `test_jira_board.py`.

### Permission failures

Any Jira write — `createSprint`, `updateSprint`, `addIssuesToSprint` — can be refused for permissions. When that happens:

- stop retrying in the same run;
- keep the registry and vault state that already succeeded;
- leave `jira_sprint_id` unset;
- send the partial-completion report from `SOUL.md` to the requester and the management channel, naming what is in the vault but missing in Jira, the verbatim error, the fix, and the retry timing;
- do not announce the sprint as active or say it is synced to Jira.

The next tick retries `pending_jira_migrations` after access is fixed. A board-resolution failure keeps the existing behavior: list the available scrum boards and ask the admin to set `JIRA_BOARD_NAME`/`JIRA_BOARD_ID`.

## Rollover

When the tick completes an active sprint (**00:05 on the day after its `end_date`**) and no other non-completed sprint exists, it creates a 14-day successor automatically:

- `start_date` = the closed sprint's `end_date` + 1 day; `end_date` = start + 13 days. Both ends are inclusive, so a two-week sprint runs Tuesday → Monday and the next one starts the following Tuesday.
- `name` increments the trailing number (`Sprint-09` → `Sprint-10`). With no trailing number it appends `-<new_number>` (for example `Auth Hardening-2`), with a unique fallback.
- The sprint is `active` because its start date has arrived.
- `goal` is empty for the admin to fill.
- The sprint inherits the closed sprint's `method`. A scrum rollover gets a Jira sprint; a kanban rollover does not.
- Unfinished rows from the old sprint's `00_Sprint_Overview.md` are copied to the new sprint's overview; `Done`/closed/cancelled rows are skipped. `01_Daily_Clarifications.md` is scaffolded too.
- The new record stores `origin: auto-rollover`, `carried_from`, and `carried_task_keys`. `pending_jira_migrations` tells the skill to create the Jira sprint, move the carried issue keys, start it, close the previous Jira sprint when known, and store the new `jira_sprint_id` with `attach-jira`.
- The team channel and admins are notified.

No rollover happens if another planned or active sprint already exists. If the rollover window has also passed (`today > old_end + 14`), the tick reports `rollover_window_missed` and leaves the decision to the admin. A manual `end` does not trigger rollover; only the automatic end-date tick does.

## Tick output

```json
{
  "today": "2026-01-05",
  "transitions": [
    {"number": 12, "name": "Sprint-12", "from": "planned", "to": "active"}
  ],
  "pending_announcements": [
    {"number": 12, "event": "start", "sprint": {"number": 12, "name": "Sprint-12"}}
  ],
  "rollovers": [],
  "pending_jira_migrations": [],
  "anomalies": []
}
```

The registry is already updated when the tick prints `transitions` or `rollovers`. The skill posts `pending_announcements` and then calls `mark-announced`. A failed post stays pending and is retried by the next tick. `pending_jira_migrations` lists every planned or active scrum sprint without `jira_sprint_id`; each item carries `status` and `activate`, so the skill creates a `future` Jira sprint for a planned sprint and creates/starts/closes for an active one. It is retried until `attach-jira` records the Jira sprint ID.

## Files the skill owns

- `01_Sprints/sprint-registry.yaml` — all sprint state.
- `01_Sprints/.scheduler-state.yaml` — last tick/sweep clocks and results (runtime).
- `00_Agent_System/skills/sprint-lifecycle/sprint_state.py` — the sprint state helper.
- `00_Agent_System/skills/sprint-lifecycle/tick.py` — the 00:05 tick / catch-up entry point.
- `00_Agent_System/skills/sprint-lifecycle/test_sprint_state.py` — sprint state helper tests.
- `00_Agent_System/skills/sprint-lifecycle/jira_board.py` — Jira scrum board resolution (ID precedence, aliases, normalized names).
- `00_Agent_System/skills/sprint-lifecycle/test_jira_board.py` — board resolution regression tests.

`check-sprint-status` is the read-only, all-users skill. It calls this helper's `list` and `status` commands and never mutates the registry.

The per-sprint vault folder and its metadata stay with `sprint-kickoff`; task plans and capacity stay with `task-intake` and `task-approval`. The sprint `name` is a label; renaming a sprint does not rename a folder that `sprint-kickoff` already created.
