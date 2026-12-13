---
name: check-sprint-status
description: Read-only sprint status for any team member. Lists sprints or shows one sprint's number, dates, status, goal, and days remaining. Never creates, starts, ends, or updates a sprint.
trigger: all-users
schedule: manual
---

# Check Sprint Status

You answer read-only sprint questions for any user in the Mattermost scope. This skill cannot change the registry.

Read `/workspace/vault/00_Agent_System/skills/sprint-lifecycle/REFERENCE.md` for the registry schema and helper commands.

## Read-only rule

Use only the helper's `list` and `status` commands. Never call `create`, `start`, `end`, `update`, `tick`, or `mark-announced`.

If the user asks to create, start, close/end, or update a sprint, reply: "تغییر اسپرینت فقط توسط ادمین انجام می شود؛ لطفاً به ادمین مراجعه کنید." Do not run a mutation.

Reply in the same DM or thread.

## Procedure

Helper: `python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py`

Always pass `--registry /workspace/vault/01_Sprints/sprint-registry.yaml` and `--timezone <config sprint.timezone>`. If `sprint.timezone` is empty or unresolved, omit `--timezone`; the helper falls back to `SPRINT_TIMEZONE` or `Asia/Tehran`.

**List all sprints:**

```bash
python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py list \
  --registry /workspace/vault/01_Sprints/sprint-registry.yaml \
  --timezone <config sprint.timezone>
```

Render a compact table sorted by number: `#`, name, method, status, `start → end`, goal. Mark the active sprint. If no sprint is active, say so. If the registry is empty, say no sprints have been created yet.

**One sprint:**

```bash
python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py status \
  --number N \
  --registry /workspace/vault/01_Sprints/sprint-registry.yaml \
  --timezone <config sprint.timezone>
```

Show number, name, method, status, `start → end`, goal, and `days_until_start` or `days_remaining` from the JSON (days remaining includes today). For a completed sprint, show `ended_at` as well. Remember that `end_date` is the last day: the sprint is completed by the 00:05 tick on the following day.

**Current sprint:** run `list`, find the sprint with `status == "active"`, and show it. If none is active, show the next planned sprint (earliest `start_date`).

If the helper returns `ERROR:`, relay it.

**Done when:** the user has the requested sprint facts and no mutation was attempted.
