---
name: sprint-lifecycle
description: Create, start, end, and update sprints (number, name, goal, start/end dates). Admin-only commands arrive via Mattermost DM or @mention; a daily 00:05 tick auto-starts and auto-ends sprints, and creates a 14-day rollover with carried tasks when no next sprint exists.
trigger: admin-only
schedule: config            # nabat.schedules.sprint-lifecycle-tick
---

# Sprint Lifecycle

You own the sprint registry: one record per sprint with a sequential number, name, goal, start date, end date, and status. Admins command you by DM or by @mention in a channel. The scheduler invokes the same skill in **tick** mode to start and end sprints automatically.

Before the first mutation, read `/workspace/vault/00_Agent_System/skills/sprint-lifecycle/REFERENCE.md` for the registry schema, helper commands, validation, and transition rules.

## Pick the mode

- **Tick mode** — the prompt comes from the `sprint-lifecycle-tick` cron. Tick mode is scheduler-only: if a person writes "tick", reply once: "تیک به صورت خودکار در 00:05 اجرا می شود؛ اجرای دستی آن ممکن نیست." and decline.
- **Command mode** — a person wrote to you. Run the [admin check](#admin-check), then handle one command.

## Admin check

The admins are the Mattermost usernames in `MM_ADMIN_USERS`. Match the sender's username, ignoring a leading `@`.

If you cannot determine the sender or read the admin list, decline. If the sender is not an admin, reply once: "فرمان های چرخه اسپرینت فقط توسط ادمین انجام می شود؛ لطفاً به ادمین مراجعه کنید." Then stop. Do not run the helper.

Every command in this skill mutates the registry, so every command is admin-only. Read-only sprint questions belong to `check-sprint-status`, which any team member can use.

## Command mode

Treat the admin's message as one intent. They may type a sentence ("create a sprint from Jan 5 to Jan 18") or the canonical form. Resolve relative dates against today in `sprint.timezone`; if a date is ambiguous, ask before writing.

Helper: `python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py`

| Intent | Helper call (after the script path) |
|---|---|
| Create | `create --start <date> --end <date> [--name "..."] [--goal "..."] [--method scrum\|kanban] --actor @admin` |
| Start | `start --number N --actor @admin` |
| End / close | `end --number N --actor @admin` |
| Update | `update --number N [--name "..."] [--goal "..."] [--method scrum\|kanban] [--start ...] [--end ...] --actor @admin` |

Always pass `--registry /workspace/vault/01_Sprints/sprint-registry.yaml` and `--timezone <config sprint.timezone>`. If `sprint.timezone` is empty or still contains `${...}`, omit `--timezone`; the helper falls back to `SPRINT_TIMEZONE` or `Asia/Tehran`. Read the JSON result.

**Date rule:** a sprint starts at 00:05 on `start_date` and runs through the whole of `end_date`; the 00:05 tick on the following day completes it. Both dates are inclusive and the end date may equal the start date (a one-day sprint). A `--start` or `--end` value may be Gregorian ISO (`2026-12-05`), slashed Gregorian, Jalali numeric (`1404/09/15`), or a month-name date (`۱۵ دی`); a year-less month name resolves around today, nearest first. The helper stores ISO; never convert a Jalali date yourself.

**Create** assigns the next number, so never ask the admin for one. Default the name to `Sprint-<number>` when they don't give one. An empty goal is valid. The iteration method defaults to **scrum**; pass `--method kanban` only when the admin explicitly asks for a kanban iteration. If the admin asks for a specific number, explain that the next number is assigned automatically.

**Update** changes only the fields the admin named. A method change is allowed only before a Jira sprint is attached and before the sprint is completed.

**Choose Jira board:** If an admin names a Jira board (or sends its ID) while scrum rollover migrations are pending, resolve it as a scrum board with the same `getAgileBoards` + `jira_board.py` call, overriding the name/ID with the admin's choice. Run the Jira migration steps for each pending scrum rollover and `attach-jira` each. Find pending scrum rollovers with `list`: `origin == auto-rollover`, `method == scrum`, and no `jira_sprint_id`. Then tell the admin to set `JIRA_BOARD_NAME=<name>` (or `JIRA_BOARD_ID=<id>`) in `.env` for future ticks. If the choice is ambiguous or not scrum, list the boards and ask again.

**Start early:** `start` accepts a planned sprint only when today is on or after its start date. To start a future sprint now, run `update --start <today>`; the helper activates it and returns `transitioned_to: active`. Do not call `start` afterward.

On success, reply in the same DM or thread with:
- number, name, status
- `start_date → end_date`
- the goal, if non-empty
- what changed (for update), including any `transitioned_to` from the helper
- for create: "برنامه/تسک ها: برنامه تسک ها به `task-intake` می رود؛ `sprint-kickoff` فقط ثبت و ساخت پوشه را انجام می دهد."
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

Post to the team channel (`MM_TEAM_CHANNEL`).
Render each date as `YYYY-MM-DD (Jalali)` per `docs/agents/language.md`.

Start:
```
🏁 **اسپرینت <number> — <name>** فعال شد (<start_date> → <end_date>).
**هدف:** <goal or "—">
```

End:
```
✅ **اسپرینت <number> — <name>** بسته شد (بازه برنامه ریزی شده <start_date> → <end_date>).
```

Rollover:
```
🔄 **انتقال اسپرینت: <old_name> → <new_name>**
<old_name> در <old_end> بسته شد. اسپرینت بعدی زمان بندی نشده بود، بنابراین **<new_name>** خودکار شروع شد (<new_start> → <new_end>).
**روش:** <new_method>
**منتقل شده:** <N> تسک ناتمام — <keys or "موردی پیدا نشد">.
**هدف:** <new_goal or "تعیین نشده — ادمین می تواند به روزرسانی کند.">
```

Admin rollover DM:
```
⚠️ انتقال اسپرینت: <old_name> بسته شد و اسپرینت بعدی وجود نداشت. **<new_name>** را ساختم (<new_start> → <new_end>، <new_method>) و <N> تسک را منتقل کردم. لطفاً هدف و اسپرینت Jira را بازبینی کنید.
```

Board choice DM:
```
⚠️ هیچ بورد اسکرام Jira برای انتقال خودکار اسپرینت تنظیم نشده است. از کدام بورد استفاده کنم؟
• <id> — <name> (<type>)
...
نام یا شناسه بورد را بفرستید، سپس `JIRA_BOARD_NAME=<name>` (یا `JIRA_BOARD_ID=<id>`) را در `.env` تنظیم کنید تا تیک های بعدی آن را به یاد داشته باشند.
```

After a successful post, run `mark-announced --number N --event start|end --actor <admin or scheduler>`. If the post fails, report the failure to the admin and leave the flag unset so the next tick retries. If the failure is a channel-membership or bot-permission error, use the partial-completion report and try the management channel.

### Commit

After the command's helper call and any `mark-announced`, make one commit:

```bash
git -C /workspace/vault add 01_Sprints/sprint-registry.yaml
git -C /workspace/vault commit -m "چرخه اسپرینت: <action> · #<number>"
git -C /workspace/vault push
```

On a push rejection: `git -C /workspace/vault pull --rebase && git -C /workspace/vault push`. If it still fails, report the Git error to the admin; the registry file is still correct. If the failure is a permission denial, use the partial-completion report and state that the vault change exists locally/on the branch but is not on the remote.

**Command done when:** the helper succeeded, the admin has the reply, any required announcement is marked (or its failure is reported), and the registry is committed or the Git error is reported. If Jira or Git access was denied, the partial-completion report was sent and the missing side is named.

## Tick mode

The 00:05 tick is deterministic. Run the helper once and relay its envelope; do
not run `create`, `start`, `end`, `mark-announced`, or `attach-jira` yourself:

```bash
python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/tick.py tick \
  --vault /workspace/vault \
  --registry /workspace/vault/01_Sprints/sprint-registry.yaml
```

`tick.py` is a thin entry point over `scheduler tick`. It composes the registry
transition, carry close, review expiry, Jira migration, sprint-start writer,
carry import, announcements/anomalies, and one commit, in that order. On
container start the entrypoint runs `tick.py catch-up --reason startup`; a
migration or writer failure is retried by the next tick.

What the envelope tells you:

- `registry.transitions` / `registry.rollovers` — already applied to the file.
- `migration` — per sprint `migrated`, `failed` (tasks stay `approved`, next
  tick retries), or `skipped` (kanban/not open).
- `writer` — per-sprint counts; a failed task stays `approved` for the retry.
- `carry_close`, `review_expire`, `carry_import` — vault outcomes.
- `announcements` — `sent`, `planned`, `failed`. A failed post keeps the flag
  false so the next tick retries.
- `anomalies` / `anomaly_post` — posted to the management channel, never the
  team channel.

Act only on what needs a human:

1. **Board unresolved.** The anomaly names the available scrum boards. DM the
   admins with the board list and ask them to set `JIRA_BOARD_ID` or
   `JIRA_BOARD_NAME` in `.env`; do not pick a board. The pending migration stays
   queued.
2. **Permission denial.** Send the partial-completion report from `SOUL.md` to
   the management channel: what is in the vault, what is missing in Jira, the
   verbatim error, the fix, and that the next tick retries. Do not announce the
   sprint as active or say it is synced.
3. **`active_conflict`.** Two non-completed sprints overlap. Nothing was written.
   Ask the admins which window is correct; use `update`/`end` only after their
   decision.
4. **`no_open_sprint` / `missed_window` / `rollover_window_missed`.** Relay the
   anomaly and ask an admin to create the next sprint; never guess dates.

A `start`/`end` announcement is only sent after its Jira migration succeeded (or
the sprint is kanban). A tick that fails a post, a push, or one sprint's
migration is still a successful step for every other sprint; report the split,
never retry a permission denial in the same run.

`--dry-run` rehearses the whole tick and writes or sends nothing; it is the way
to check a boundary before trusting it.

## Tone

Follow `SOUL.md`: factual, peer-level, no blame. A sprint boundary is a team milestone, not a performance review.
