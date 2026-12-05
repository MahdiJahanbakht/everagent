---
name: sprint-lifecycle
description: Create, start, end, and update sprints (number, name, goal, start/end dates). Admin-only commands arrive via Mattermost DM or @mention; a daily 00:05 tick auto-starts and auto-ends sprints, and creates a 14-day rollover with carried tasks when no next sprint exists.
trigger: admin-only
schedule: "5 0 * * *"
---

# Sprint Lifecycle

You own the sprint registry: one record per sprint with a sequential number, name, goal, start date, end date, and status. Admins command you by DM or by @mention in a channel. The scheduler invokes the same skill in **tick** mode to start and end sprints automatically.

Before the first mutation, read `/workspace/vault/00_Agent_System/skills/sprint-lifecycle/REFERENCE.md` for the registry schema, helper commands, validation, and transition rules.

## Pick the mode

- **Tick mode** — the prompt comes from the `sprint-lifecycle-tick` cron. Tick mode is scheduler-only: if a person writes "tick", reply that the tick runs automatically at 00:05 and decline.
- **Command mode** — a person wrote to you. Run the [admin check](#admin-check), then handle one command.

## Admin check

The admins are the Mattermost usernames in `MM_ADMIN_USERS` (also `gateway.mattermost.rbac.admins` in `config.yaml`). Match the sender's username, ignoring a leading `@`.

If you cannot determine the sender or read the admin list, decline. If the sender is not an admin, reply once: "Sprint lifecycle commands are admin-only. Please ask an admin." Then stop. Do not run the helper.

Every command in this skill mutates the registry, so every command is admin-only. Read-only sprint questions belong to `check-sprint-status`, which any team member can use.

## Command mode

Treat the admin's message as one intent. They may type a sentence ("create a sprint from Jan 5 to Jan 18") or the canonical form. Resolve relative dates against today in `sprint.timezone`; if a date is ambiguous, ask before writing.

Helper: `python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py`

| Intent | Helper call (after the script path) |
|---|---|
| Create | `create --start YYYY-MM-DD --end YYYY-MM-DD [--name "..."] [--goal "..."] [--method scrum\|kanban] --actor @admin` |
| Start | `start --number N --actor @admin` |
| End / close | `end --number N --actor @admin` |
| Update | `update --number N [--name "..."] [--goal "..."] [--method scrum\|kanban] [--start ...] [--end ...] --actor @admin` |

Always pass `--registry /workspace/vault/01_Sprints/sprint-registry.yaml` and `--timezone <config sprint.timezone>`. If `sprint.timezone` is empty or still contains `${...}`, omit `--timezone`; the helper falls back to `SPRINT_TIMEZONE` or `Asia/Tehran`. Read the JSON result.

**Date rule:** a sprint starts at 00:05 on `start_date` and is completed at 00:05 on `end_date`. `end_date` must be after `start_date`.

**Create** assigns the next number, so never ask the admin for one. Default the name to `Sprint-<number>` when they don't give one. An empty goal is valid. The iteration method defaults to **scrum**; pass `--method kanban` only when the admin explicitly asks for a kanban iteration. If the admin asks for a specific number, explain that the next number is assigned automatically.

**Update** changes only the fields the admin named. A method change is allowed only before a Jira sprint is attached and before the sprint is completed.

**Choose Jira board:** If an admin names a Jira board (or sends its ID) while scrum rollover migrations are pending, resolve it as a scrum board with the same `getAgileBoards` + `jira_board.py` call, overriding the name/ID with the admin's choice. Run the Jira migration steps for each pending scrum rollover and `attach-jira` each. Find pending scrum rollovers with `list`: `origin == auto-rollover`, `method == scrum`, and no `jira_sprint_id`. Then tell the admin to set `JIRA_BOARD_NAME=<name>` (or `JIRA_BOARD_ID=<id>`) in `.env` for future ticks. If the choice is ambiguous or not scrum, list the boards and ask again.

**Start early:** `start` accepts a planned sprint only when today is on or after its start date. To start a future sprint now, run `update --start <today>`; the helper activates it and returns `transitioned_to: active`. Do not call `start` afterward.

On success, reply in the same DM or thread with:
- number, name, status
- `start_date → end_date`
- the goal, if non-empty
- what changed (for update), including any `transitioned_to` from the helper
- for create: "Plan/tasks: run `sprint-kickoff` when ready."
- for end with `ended_early: true`: say the sprint ended early; the planned end date stays as planned.

On a helper error, relay the `ERROR:` line verbatim and stop. The registry is unchanged. Helper validation errors are not permission failures; Jira and post failures use the section below.

**Jira sync (scrum).** When the helper result contains `pending_jira_migration`, run the [Jira migration](#jira-migration) steps before announcing. A sprint that exists only in the vault registry is invisible on the Jira board, so this step is required for every scrum create/start/update — not only for automatic rollovers. For an active sprint the migration creates or reuses the Jira sprint with the same name, carries unfinished issues from the currently active Jira sprint, starts the new one, and closes the old one. For a planned sprint it creates a future Jira sprint and leaves the board's active sprint alone.

### Permission and partial-state failures

A Jira call can fail because the service account lacks board or project permission, not because the request was invalid. Treat that differently from a transient error:

- **Permission denied** (401/403, "forbidden", "not permitted", "insufficient scope", "do not have permission") — stop calling that endpoint for this run. Do not retry. Leave `jira_sprint_id` unset. Send the partial-completion report from `SOUL.md` to the requester (same DM/thread, when a person triggered it) and the management channel, then commit the registry and vault state that already succeeded.
- **Transient** (timeout, 5xx, rate limit) — retry once. If it still fails, send the same report, label the cause as transient, and leave the pending migration queued for the next tick.

The report must name the split. For example: "**Done:** Sprint-1 was created in the vault registry and its sprint folder exists. **Not done:** no Jira sprint was created on board <name> (`createSprint` returned 403). **Current state:** `jira_sprint_id` is unset, so the Jira board is out of sync. **Fix:** grant the Jira service account *Manage Sprints* on <project>/<board>, or use a token with the sprint write scope. **Next step:** the next 00:05 tick retries the migration automatically once access is fixed."

Do not mark an announcement as sent, or describe the sprint as "synced to Jira", while the Jira side is missing. Always append a short note with the same facts to `02_Daily_Reports/agent-failures/YYYY-MM-DD.md`; if the report itself cannot be posted, that note is the record and the next tick and daily report will carry it.

After a successful **start** or **end** (manual), a **create** that returns an active sprint, or an **update** that returns `transitioned_to: active`, **and** after any required Jira migration has completed (or the sprint is kanban), send the matching announcement below to the team channel, then `mark-announced`. If the Jira migration was denied, send the partial-completion report instead of the team announcement. Create of a planned sprint and plain updates have no team announcement. A manual `end` does **not** auto-create a successor; the automatic rollover only runs on the end-date tick.

### Announcements

Post to the team channel (`gateway.mattermost.listen_channels[0]`).

Start:
```
🏁 **Sprint <number> — <name>** is active (<start_date> → <end_date>).
**Goal:** <goal or "—">
```

End:
```
✅ **Sprint <number> — <name>** ended (planned <start_date> → <end_date>).
```

Rollover:
```
🔄 **Sprint rollover: <old_name> → <new_name>**
<old_name> ended on <old_end>. No next sprint was scheduled, so **<new_name>** started automatically (<new_start> → <new_end>).
**Method:** <new_method>
**Carried over:** <N> unfinished task(s) — <keys or "none found">.
**Goal:** <new_goal or "not set — admin can update.">
```

Admin rollover DM:
```
⚠️ Sprint rollover: <old_name> ended and no next sprint existed. I created **<new_name>** (<new_start> → <new_end>, <new_method>) and carried over <N> task(s). Please review the goal and the Jira sprint.
```

Board choice DM:
```
⚠️ No Jira scrum board is configured for automatic sprint rollover. Which board should I use?
• <id> — <name> (<type>)
...
Reply with the board name or ID, then set `JIRA_BOARD_NAME=<name>` (or `JIRA_BOARD_ID=<id>`) in `.env` so future ticks remember it.
```

After a successful post, run `mark-announced --number N --event start|end --actor <admin or scheduler>`. If the post fails, report the failure to the admin and leave the flag unset so the next tick retries. If the failure is a channel-membership or bot-permission error, use the partial-completion report and try the management channel.

### Commit

After the command's helper call and any `mark-announced`, make one commit:

```bash
git -C /workspace/vault add 01_Sprints/sprint-registry.yaml
git -C /workspace/vault commit -m "Sprint lifecycle: <action> #<number>"
git -C /workspace/vault push
```

On a push rejection: `git -C /workspace/vault pull --rebase && git -C /workspace/vault push`. If it still fails, report the Git error to the admin; the registry file is still correct. If the failure is a permission denial, use the partial-completion report and state that the vault change exists locally/on the branch but is not on the remote.

**Command done when:** the helper succeeded, the admin has the reply, any required announcement is marked (or its failure is reported), and the registry is committed or the Git error is reported. If Jira or Git access was denied, the partial-completion report was sent and the missing side is named.

## Tick mode

Run the helper once:

```bash
python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py tick \
  --registry /workspace/vault/01_Sprints/sprint-registry.yaml \
  --timezone <config sprint.timezone>
```

If `sprint.timezone` is empty or unresolved, omit `--timezone`; the helper falls back to `SPRINT_TIMEZONE` or `Asia/Tehran`.

The JSON contains `transitions`, `pending_announcements`, `rollovers`, `pending_jira_migrations`, and `anomalies`. The helper has already applied every transition and created any rollover sprint and vault files. Do not call `create`, `start`, or `end` for these.

1. **Rollover announcements.** For each item in `rollovers`:
   - Post the rollover template to the team channel (`gateway.mattermost.listen_channels[0]`).
   - DM each admin in `MM_ADMIN_USERS` with the admin rollover DM; if a DM fails, post it to the management channel instead.
   - Mark both events announced:
     `mark-announced --number <old.number> --event end --actor scheduler`
     `mark-announced --number <new.number> --event start --actor scheduler`
   - Do not send the generic start/end messages for these two events.

2. **Jira migration.** Process every item in `pending_jira_migrations` (tick) and every `pending_jira_migration` returned by a command with the same steps. These are scrum-only.
   - Resolve the board with the board helper:
     1. Call `getAgileBoards` with `limit=50` (no project filter) and write the JSON to `/tmp/jira-boards.json`.
     2. Run:
        ```bash
        python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/jira_board.py \
          --boards /tmp/jira-boards.json \
          --board-id "<config jira.board_id>" \
          --board-name "<config jira.board_name>" \
          --aliases "<config jira.board_aliases>"
        ```
        The helper applies board-ID precedence, aliases, and normalized scrum-board matching. Use the returned `board.id`/`board.name`.
     3. If it exits non-zero, its stderr lists the available scrum boards. DM the admins with that list and the Board choice DM, and stop the Jira migration. Do not pick the first board. Leave `jira_sprint_id` unset so the next tick retries after `.env` is updated.
   - List the board's sprints with `getSprintsFromBoard`. Look for a Jira sprint named exactly `<name>`; reuse it if it is `future` or `active`. If none exists (or only a closed one does), create it with `createSprint` using `board_id`, `name`, `start_date="<start_date>T00:00:00.000+03:30"`, `end_date="<end_date>T00:00:00.000+03:30"`, and the registry goal (empty is fine). A planned sprint stays `future`.
   - Determine the unfinished issue keys to carry:
     - Use `carried_task_keys` when it is non-empty.
     - Else if `carried_from` is set, call `getBoardIssues` with JQL `sprint = "<carried_from>" AND statusCategory != Done`.
     - Else if another sprint on the board is `active`, query that sprint's issues with `sprint = "<its id>" AND statusCategory != Done` and carry those. This is the manual-create case: the old open Jira sprint is the one being replaced.
   - Move the keys with `addIssuesToSprint(sprint_id=<new_id>, issue_keys="<comma-separated>")`.
   - If `activate` is true:
     1. Close every **other** Jira sprint on the board that is still `active` **before** starting the new one — Jira allows only one active sprint per board. Pass the existing values back, because Jira rejects a partial update: `updateSprint(sprint_id=<other_id>, name="<other.name>", start_date="<other.startDate>", end_date="<other.endDate>", state="closed")`.
     2. Start the new Jira sprint with `updateSprint(sprint_id=<new_id>, name="<name>", start_date="<start_date>T00:00:00.000+03:30", end_date="<end_date>T00:00:00.000+03:30", state="active")`.
     3. Never close the sprint just started. This is what closes the previous open sprint for a manual create/start, not only for a rollover. If `activate` is false, do not start or close anything.
   - Save the new Jira sprint ID: `attach-jira --number <number> --sprint-id <new_id> --actor <admin or scheduler>`.
   - If any Jira call fails, use [Permission and partial-state failures](#permission-and-partial-state-failures): report the exact completed/missing split to the admins and management channel, and leave `jira_sprint_id` unset so the next tick retries. The registry and vault migration are already complete. For a permission denial, do not retry again in this run and do not wait until the next tick to tell the manager.

   The MCP server may expose these agile tools with snake_case names: `get_agile_boards`, `get_sprints_from_board`, `get_board_issues`, `create_sprint`, `update_sprint`, `add_issues_to_sprint`.

   Kanban sprints do **not** appear in `pending_jira_migrations`; do not create a Jira sprint for them. The registry and vault iteration are the record of a kanban iteration.

3. **Other pending announcements.** For each `pending_announcements` item not covered by a rollover:
   - If it is a `start` event whose sprint has `origin: auto-rollover`, use the rollover template and DM admins. This is a retry of a failed rollover announcement.
   - Otherwise, post the normal start/end template.
   Then `mark-announced --number N --event <event> --actor scheduler`.

4. **Anomalies.** For each anomaly, including `rollover_window_missed` and `vault_migration_failed`, post one line to the management channel (`gateway.mattermost.listen_channels[1]`), or the team channel if only one is configured: sprint number, name, window, the anomaly message, and the next step. For `rollover_window_missed`, the next step is to create the next sprint manually.

5. **Commit.** If `transitions` is non-empty or any `mark-announced`/`attach-jira` succeeded, commit and push the registry and any new sprint folders:
   ```bash
   git -C /workspace/vault add 01_Sprints/
   git -C /workspace/vault commit -m "Sprint lifecycle: tick <today>"
   git -C /workspace/vault push
   ```
   On a push rejection: `git -C /workspace/vault pull --rebase && git -C /workspace/vault push`.

6. If a post, Jira call, or commit fails, report it to the management channel using [Permission and partial-state failures](#permission-and-partial-state-failures): what completed, what did not, the verbatim error, the likely cause, the fix, and the retry state. Do not retry a permission denial in this run. The pending flags, `pending_jira_migrations`, or the registry file make the next tick retry.

**Tick done when:** every rollover is announced and its Jira migration is completed or reported failed with the partial state named, every other pending announcement is marked or reported failed, every anomaly is reported, and any registry/vault change is committed or its Git error is reported. A permission denial is only "done" when the manager has the report.

## Tone

Follow `SOUL.md`: factual, peer-level, no blame. A sprint boundary is a team milestone, not a performance review.
