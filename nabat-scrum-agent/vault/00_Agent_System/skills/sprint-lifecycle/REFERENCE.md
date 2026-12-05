# Sprint Lifecycle — Reference

## Registry

`01_Sprints/sprint-registry.yaml` is the single source of truth for sprint numbers, dates, and status. The helper writes it atomically; the skill never edits it by hand.

```yaml
version: 1
sprints:
  - number: 12
    name: Sprint-12
    goal: "Ship the auth hardening"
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
```

**Fields.** `number` is sequential and never reused. `name` defaults to `Sprint-<number>`. `start_date` and `end_date` are calendar dates (`YYYY-MM-DD`). `status` moves only `planned → active → completed`. `announcements` records whether the team channel has seen the start/end post; a false value makes the next tick retry.

**Date semantics.** `end_date` is the close date, not the last active day. A sprint starts at 00:05 on `start_date` and is completed at 00:05 on `end_date`. `end_date` must be after `start_date`; a sprint that starts and ends on the same date is invalid. Adjacent sprints are allowed: one may start on the day another closes.

## Helper

`python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py <command> [options]`

Common options:

- `--registry PATH` — default `01_Sprints/sprint-registry.yaml` (resolved from the vault root).
- `--timezone IANA` — default `$SPRINT_TIMEZONE` or `Asia/Tehran`.
- `--today YYYY-MM-DD` — override the clock; used by tests and manual catch-up.
- `--actor NAME` — audit trail.

| Command | Purpose |
|---|---|
| `create --start DATE --end DATE [--name TEXT] [--goal TEXT]` | Allocate the next number and create a sprint. Active immediately when `start_date ≤ today < end_date`. |
| `start --number N` | Start a planned sprint that is due (`start_date ≤ today < end_date`). |
| `end --number N` | Complete an active sprint now. |
| `update --number N [--name TEXT] [--goal TEXT] [--start DATE] [--end DATE]` | Change admin-editable properties. |
| `list` | Every sprint, plus `next_number`. |
| `status --number N` | One sprint with days-until-start or days-remaining. |
| `tick` | Apply due transitions and report pending announcements/anomalies. |
| `mark-announced --number N --event start\|end` | Clear a pending announcement after a successful post. |

Every command prints JSON on success and `ERROR: ...` on stderr with exit code 2. Relay the error and change nothing.

**Validation** (enforced by the helper):

- `end_date` is after `start_date`; a same-day sprint is invalid.
- A new sprint's end date must be after today; a past-only window is rejected.
- No overlap with a non-completed sprint. Intervals are half-open (`[start, end)`), so adjacent sprints are allowed.
- At most one active sprint.
- An active sprint cannot be given an end date on or before today; use `end`.
- Completed sprint dates are historical; their name/goal can still be edited.
- A planned sprint's end date must be after today.
- A planned sprint is activated by `update` when the new dates make it due.

**Status rules:**

| From | To | Trigger |
|---|---|---|
| planned | active | `tick` when `start_date ≤ today < end_date`, or `start`, or an `update` that makes it due |
| active | completed | `tick` when `today ≥ end_date`, or `end` |
| completed | — | terminal |

A planned sprint whose window ended (`end_date ≤ today`) while the agent was down is reported by `tick` as a `missed_window` anomaly; it is not guessed into a status.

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
  "anomalies": []
}
```

The registry is already updated when the tick prints `transitions`. The skill posts `pending_announcements` and then calls `mark-announced`. A failed post stays pending and is retried by the next tick.

## Files the skill owns

- `01_Sprints/sprint-registry.yaml` — all sprint state.
- `00_Agent_System/skills/sprint-lifecycle/sprint_state.py` — the helper.
- `00_Agent_System/skills/sprint-lifecycle/test_sprint_state.py` — helper tests.

`check-sprint-status` is the read-only, all-users skill. It calls this helper's `list` and `status` commands and never mutates the registry.

Sprint plans (tasks, capacity, the per-sprint vault folder) stay with `sprint-kickoff`. The sprint `name` is a label; renaming a sprint does not rename a folder that `sprint-kickoff` already created.
