---
name: sprint-lifecycle
description: Create, start, end, and update sprints (number, name, goal, start/end dates). Admin-only commands arrive via Mattermost DM or @mention; a daily 00:05 tick auto-starts and auto-ends sprints on their dates.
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
| Create | `create --start YYYY-MM-DD --end YYYY-MM-DD [--name "..."] [--goal "..."] --actor @admin` |
| Start | `start --number N --actor @admin` |
| End / close | `end --number N --actor @admin` |
| Update | `update --number N [--name "..."] [--goal "..."] [--start ...] [--end ...] --actor @admin` |

Always pass `--registry /workspace/vault/01_Sprints/sprint-registry.yaml` and `--timezone <config sprint.timezone>`. If `sprint.timezone` is empty or still contains `${...}`, omit `--timezone`; the helper falls back to `SPRINT_TIMEZONE` or `Asia/Tehran`. Read the JSON result.

**Date rule:** a sprint starts at 00:05 on `start_date` and is completed at 00:05 on `end_date`. `end_date` must be after `start_date`.

**Create** assigns the next number, so never ask the admin for one. Default the name to `Sprint-<number>` when they don't give one. An empty goal is valid. If the admin asks for a specific number, explain that the next number is assigned automatically.

**Update** changes only the fields the admin named.

**Start early:** `start` accepts a planned sprint only when today is on or after its start date. To start a future sprint now, run `update --start <today>`; the helper activates it and returns `transitioned_to: active`. Do not call `start` afterward.

On success, reply in the same DM or thread with:
- number, name, status
- `start_date → end_date`
- the goal, if non-empty
- what changed (for update), including any `transitioned_to` from the helper
- for create: "Plan/tasks: run `sprint-kickoff` when ready."
- for end with `ended_early: true`: say the sprint ended early; the planned end date stays as planned.

On a helper error, relay the `ERROR:` line verbatim and stop. The registry is unchanged.

After a successful **start** or **end** (manual), a **create** that returns an active sprint, or an **update** that returns `transitioned_to: active`, send the matching announcement below to the team channel, then `mark-announced`. Create of a planned sprint and plain updates have no team announcement.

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

After a successful post, run `mark-announced --number N --event start|end --actor <admin or scheduler>`. If the post fails, report the failure to the admin and leave the flag unset so the next tick retries.

### Commit

After the command's helper call and any `mark-announced`, make one commit:

```bash
git -C /workspace/vault add 01_Sprints/sprint-registry.yaml
git -C /workspace/vault commit -m "Sprint lifecycle: <action> #<number>"
git -C /workspace/vault push
```

On a push rejection: `git -C /workspace/vault pull --rebase && git -C /workspace/vault push`. If it still fails, report the Git error to the admin; the registry file is still correct.

**Command done when:** the helper succeeded, the admin has the reply, any required announcement is marked (or its failure is reported), and the registry is committed or the Git error is reported.

## Tick mode

Run the helper once:

```bash
python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py tick \
  --registry /workspace/vault/01_Sprints/sprint-registry.yaml \
  --timezone <config sprint.timezone>
```

If `sprint.timezone` is empty or unresolved, omit `--timezone`; the helper falls back to `SPRINT_TIMEZONE` or `Asia/Tehran`.

The JSON contains `transitions`, `pending_announcements`, and `anomalies`. The helper has already applied every transition; only post and mark them. The tick completes an active sprint at 00:05 on its end date.

1. For each pending announcement, post it to the team channel using the templates above, then `mark-announced --number N --event <event> --actor scheduler`.
2. For each anomaly, post one line to the management channel (`gateway.mattermost.listen_channels[1]`), or the team channel if there is only one configured: sprint number, name, window, the anomaly message, and the next step (update the dates or create a new sprint).
3. If `transitions` is non-empty or any `mark-announced` succeeded, commit and push the registry:
   ```bash
   git -C /workspace/vault add 01_Sprints/sprint-registry.yaml
   git -C /workspace/vault commit -m "Sprint lifecycle: tick <today>"
   git -C /workspace/vault push
   ```
   On a push rejection: `git -C /workspace/vault pull --rebase && git -C /workspace/vault push`.
4. If a post or the commit fails, report it to the management channel; the pending flag or the registry file makes the next tick retry.

**Tick done when:** every pending announcement is marked or reported failed, every anomaly is reported, and any registry change is committed or its Git error is reported.

## Tone

Follow `SOUL.md`: factual, peer-level, no blame. A sprint boundary is a team milestone, not a performance review.
