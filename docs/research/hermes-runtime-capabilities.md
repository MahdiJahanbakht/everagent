# Research: Hermes runtime capabilities for per-user intake and scheduling

> Throwaway research artifact for the Wayfinder ticket
> "Hermes runtime capabilities for per-user intake and scheduling".
> Not for merge. Findings are from the running `nabat-scrum-agent` container
> and the installed Hermes v0.19.0 package on 2026-12-05. Nothing was modified.
> Line references point inside `/usr/local/lib/python3.11/site-packages`.

## 1. Identity and DM routing

- A Mattermost DM arrives with `chat_id` = the DM channel id, `chat_type="dm"`,
  `user_id` = MM user id, `user_name` = MM username, and `message_id` = post id
  (`plugins/platforms/mattermost/adapter.py:940-946`).
- The model sees only the username in the system prompt block
  `## Current Session Context` — not the user id, message id, or session id
  (`gateway/session.py:404, 480-500`).
- Subprocesses get the full identity through session context variables:
  `HERMES_SESSION_PLATFORM`, `HERMES_SESSION_CHAT_ID`,
  `HERMES_SESSION_USER_ID`, `HERMES_SESSION_USER_NAME`,
  `HERMES_SESSION_THREAD_ID`, `HERMES_SESSION_MESSAGE_ID`,
  `HERMES_SESSION_KEY`, `HERMES_SESSION_ID`
  (`gateway/session_context.py:75-135`; bridged at
  `tools/environments/local.py:420-450`). In **cron** these are set to empty
  strings (`cron/scheduler.py:2925-2955`), so scheduled work has no user
  identity.
- DMs bypass `allowed_channels` and `require_mention`; they are authorized only
  by user id against `MATTERMOST_ALLOWED_USERS`
  (`adapter.py:818`, `gateway/authz_mixin.py:389`). An unauthorized DM is
  silently ignored (logged only).
- **Skill selection is not gateway RBAC.** Skills are an index in the system
  prompt and the model calls `skill_view`; a user can also type `/<slug>`.
  The `trigger: all-users|admin-only` frontmatter in the vault is **not read by
  Hermes** (`agent/prompt_builder.py:1500+`,
  `agent/skill_commands.py:217-311`).
- **`gateway.mattermost.rbac.all_users` / `admin_only` is inert.** No Hermes
  code reads `gateway.mattermost.rbac`; `gateway.mattermost.*` is not a config
  path Hermes loads (only top-level `mattermost:` or
  `gateway.platforms.mattermost` are merged, `gateway/config.py:1363-1410`).
  Existing admin checks are prose in `SKILL.md` that compare the session
  username to `MM_ADMIN_USERS` (for example `sprint-lifecycle/SKILL.md:21`).
  Access control for the new feature must be an explicit helper check, not a
  config allowlist.
- `config.yaml` also names skills that do not exist: `reply-clarification`,
  `help`, `edit-skill`, `edit-core-memory`.

## 2. Session and conversation state

- Primary store: `~/.hermes/state.db` (SQLite, WAL). Tables `sessions` and
  `messages`; `~/.hermes/sessions/` is an optional mirror and is currently
  empty.
- A DM is a persistent session keyed
  `agent:main:mattermost:dm:<dm_channel_id>` (`gateway/session.py:904-950`).
  The default reset policy is `none`; prior turns are reloaded from SQLite
  every turn. Long chats are compressed, not dropped.
- A scheduled skill runs in its **own fresh session**
  `cron_<job_id>_<timestamp>` with `skip_memory=True`
  (`cron/scheduler.py:2910, 3360`). It cannot know what was asked in a user's
  DM from Hermes itself. It must persist state in a file or database.
- A scheduled skill can read a user's history by CLI
  (`hermes sessions export --source mattermost --chat-id <id> --format jsonl`)
  or by the `session_search` tool, but there is no supported way to attach a
  cron job to a user's DM session. Cron's `attach_to_session` only mirrors the
  job's own delivery.
- The `clarify` tool's pending state is in-memory and unusable from cron
  (`tools/clarify_gateway.py:9-20`).

**Implication:** draft frontmatter and review files are the correct source of
truth. Hermes sessions are conversational context only.

## 3. Cron

- **Runtime management works:** the `cronjob` tool and
  `hermes cron create|edit|pause|resume|remove|run|list` exist. Cron-run
  sessions are told not to schedule recursively, but there is no hard block.
- Delivery targets: `local`, `origin`, `all`, and
  `platform:chat_id[:thread]`, comma-combined
  (`cron/scheduler.py:1267, 244`). Existing jobs all use `deliver: local`.
- **DM a specific user:** only with that user's DM channel id
  (`deliver=mattermost:<dm_channel_id>`). `mattermost:<username>` works only
  after the user has DM'd the bot, because the channel directory is built from
  session origins (`gateway/channel_directory.py:279-340`). There is no
  username-to-DM lookup by itself.
- Thread syntax is not parsed for Mattermost; only `deliver=origin` preserves a
  thread.
- `--skill` is repeatable; skills load in order and the prompt is appended.
- A job gets a fresh session, no memory, and a default inactivity timeout of
  600 seconds.
- **Timezone:** no per-job timezone. Cron uses `HERMES_TIMEZONE`, then config
  `timezone`, then server local. The container has `TZ=Asia/Tehran`, so runs
  currently show `+03:30`.
- Cron state: `~/.hermes/cron/jobs.json`, `executions.db`, and
  `output/<job_id>/<ts>.md` (last 50 kept).

**Implication:** a single global reminder cron that iterates the team is more
robust than per-user jobs, because it needs no DM channel ids and survives a
user who has never messaged the bot. Per-user jobs are possible but add
lifecycle and delivery-discovery work.

## 4. Outbound messaging

- `hermes send --to mattermost:<chat_id>` posts as the bot through the MM v4
  API. Threads are supported by the adapter, but the CLI parser cannot express
  `mattermost:<chat>:<thread>`.
- `mattermost:<26-char-id>` is treated as a **name**, not an explicit id, for
  non-listed platforms; delivery relies on
  `~/.hermes/channel_directory.json`, which is populated only from session
  origins. A never-contacted user/channel cannot be targeted by id/name.
  The directory is currently empty.
- **Credential gotcha:** when a skill shells out, Hermes strips
  `MATTERMOST_TOKEN` and `MATTERMOST_URL` (messaging category) from the
  environment (`hermes_cli/config.py:4337-4356`,
  `tools/environments/local.py:224-332`). `MATTERMOST_BOT_TOKEN` is not
  stripped. The gateway process itself has credentials, so cron delivery and
  the gateway's own send path work; a `hermes send` invoked from a skill shell
  needs the token re-supplied explicitly.

## 5. Concurrency

- `concurrency.mode: queue` in `config.yaml` is **not read by Hermes**. The
  real setting is `display.busy_input_mode`, default `interrupt`
  (`gateway/run.py:5321-5332`). `queue` gives per-session FIFO with a cap of 32;
  `interrupt` aborts/wraps the in-flight turn.
- Different sessions can run concurrently; there is no per-user serialization
  beyond the one-session-per-DM mapping.
- Inbound DMs during a cron job are **not** queued behind it; they run in the
  DM session concurrently.
- Cron jobs run in an unbounded thread pool by default; jobs with `workdir`
  are serialized in a one-worker pool.

**Implication:** set `display.busy_input_mode: queue` if per-DM turns must be
serialized, and add file locking in helpers because cron and DM turns can
touch the same draft.

## 6. Durable state options

- Sessions: `~/.hermes/state.db` (`SessionDB` API, `hermes sessions` CLI).
- Cron: `jobs.json`, `executions.db`, `output/`.
- Memory: `~/.hermes/memories/MEMORY.md` and `USER.md`, agent-global and
  char-limited (2200/1375); cron skips memory.
- Kanban: `~/.hermes/kanban.db`, a durable SQLite board (`hermes kanban`),
  board-shaped rather than a general KV store.
- Scripts: `~/.hermes/scripts/`, the only place cron accepts `--script` from.
- Hooks: `~/.hermes/hooks/<name>/` and shell hooks in config; not configured.
- There is **no supported generic key-value or SQLite API** for skills.
  Writing `state.db` directly is possible but unsupported (WAL plus concurrent
  gateway writes).

**Implication:** keep feature state in the vault. Do not invent a second
datastore.

## 7. Skills

- `skills.external_dirs` is read; vault skills are indexed alongside
  `~/.hermes/skills` (`agent/skill_utils.py:433-500`,
  `agent/prompt_builder.py:1515-1680`).
- External dirs are read-only for **new** skill creation via `skill_manage`
  (new skills go to `~/.hermes/skills`); foreground edits to existing external
  skills are allowed. Writing skill files directly on disk does not invalidate
  the in-process prompt index cache; a restart or a `skill_manage` write does.
- No formal skill arguments or `$ARGUMENTS`; a slash invocation appends prose
  to the skill body. Cron `--skill` plus a prompt does the same. Skills parse
  prose.
- A skill can tell the model to call `skill_view` for another skill; bundles
  alias several; cron accepts a skill list. There is no direct skill-to-skill
  API.
- `skills.write_approval: true` stages create/edit/patch/delete into
  `~/.hermes/pending/skills/`, not a Git branch/MR. Approval is via
  `/skills pending|approve|reject` or the dashboard; slash-command admin
  gating is not configured, so any allowlisted DM user can approve. The
  config comment claiming an admin MR is inaccurate.

## 8. Limits and configuration drift

- No cron job-count cap found.
- Mattermost adapter splits at **4000 characters** and adds `(1/N)` markers;
  the server hard cap is 16383.
- DM allowlist is default-deny; currently **2** users are effective.
- No adapter-level rate limit found; Mattermost server limits are **UNKNOWN**.
- `config.yaml` top-level `schedules`, `thresholds`, `concurrency`, and
  `gateway.mattermost` are **not consumed by Hermes**. The three existing cron
  jobs and all Mattermost scoping are created/derived by
  `/app/entrypoint.sh` from compose env. The jobs were created with
  `deliver: local` and `skills: []`; the skill name is only in the prompt text.

## 9. Implications for the feature

1. **Enforce RBAC in a helper**, using `HERMES_SESSION_USER_NAME` plus
   `MM_ADMIN_USERS`. The `gateway.mattermost.rbac` lists are documentation,
   not enforcement.
2. **One global reminder cron** that iterates `team-mapping.yaml`, not per-user
   jobs. It avoids DM-channel discovery and works for users who have never
   messaged the bot.
3. **Persist interaction state in the draft**, not in Hermes sessions. Cron
   turns are fresh and memoryless.
4. **Set `display.busy_input_mode: queue`** and lock draft writes. Cron and DM
   turns can touch the same file concurrently.
5. **Do not put new schedules in `config.yaml` alone.** They are ignored;
   either extend `entrypoint.sh` (or its scaffold) or create jobs through the
   cron tool with a durable definition.
6. **Do not shell out to `hermes send` for user DMs** without handling the
   stripped credentials. Prefer the gateway's own send path or `deliver=origin`
   for replies, and plan for a first-contact DM channel id for proactive
   reminders.
7. **Split long reports** at the adapter's 4000-character boundary.
8. **Treat new vault skills as files, not `skill_manage` creations.** Add them
   to the vault and restart or force a re-index.
