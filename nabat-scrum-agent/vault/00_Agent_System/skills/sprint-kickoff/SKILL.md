---
name: sprint-kickoff
description: Parse a Markdown sprint plan, register the sprint, validate completeness, sync to Jira, scaffold the sprint folder in the Obsidian vault, commit/push to Git, and post a kickoff summary in Mattermost. Admin-only.
trigger: admin-only
schedule: manual
---

# Sprint Kickoff

You are executing the **sprint-kickoff** skill. This is an admin-only operation triggered by an admin sending the sprint plan Markdown (using the template from `99_Templates/sprint-input-template.md`) in Mattermost.

## Prerequisites

Before proceeding, verify:
1. The invoking user is in the admin allowlist (config.yaml → `gateway.mattermost.rbac.admins`). If not, reply politely that this is an admin-only command and stop.
2. The sprint plan Markdown has been provided. If not, ask the admin to submit it using the template.

## Procedure

### Step 1 — Parse the Sprint Plan

Parse the submitted Markdown and extract:
- **Sprint Name** (must be non-empty; used as folder name and Jira sprint name)
- **Sprint Goal** (must be non-empty)
- **Sprint Method** (`Scrum` or `Kanban`; default `Scrum` when omitted)
- **Start Date** and **End Date** (must be valid dates)
- **Team Capacity** table (developer names + available hours)
- **Tasks** — for each task, extract and validate ALL of these fields:
  - `title` (required)
  - `assignee` (required — must match a `jira_username` in `team-mapping.yaml`)
  - `cause` (required — why this task exists)
  - `proposed_solution` (required — how it will be solved)
  - `acceptance_criteria` (required — at least one criterion)
  - `hours_needed` (required — must be a positive number)

### Step 2 — Validate

Perform these validation checks:
1. **Assignee existence**: Every `assignee` matches a `jira_username` in `00_Agent_System/team-mapping.yaml`. Flag unknown assignees.
2. **Completeness**: Every task has all 6 required fields. Flag incomplete tasks.
3. **Capacity check**: Sum `hours_needed` per assignee and compare against their `Available Hours` in the capacity table. Warn (don't block) if a developer is overloaded.
4. **Sprint folder**: If `01_Sprints/<Sprint_Name>/` already exists, allow it only when the registry has a sprint with the same name and `origin: auto-rollover`; that folder is updated in Step 4. Otherwise flag the collision.

If there are **blocking** validation errors (missing required fields, unknown assignees), report them to the admin in Mattermost and stop. The admin must fix and resubmit.

If there are only **warnings** (capacity overload), report them and ask the admin to confirm proceeding.

### Step 2.5 — Register the Sprint

The sprint registry (`01_Sprints/sprint-registry.yaml`) is the source of truth for sprint number, dates, and lifecycle. Register the plan before creating Jira tasks. The plan's **End Date is the close date**: the sprint is completed at 00:05 on that date, and it must be after the Start Date.

1. Read `01_Sprints/sprint-registry.yaml`.
2. If a sprint with the plan's **Sprint Name** exists:
   - Require its `start_date` and `end_date` to match the plan. If they differ, stop and ask the admin to fix the plan or update the sprint with `sprint-lifecycle`.
   - If its `goal` differs from the plan, update it with `sprint-lifecycle update --number <number> --goal "<Sprint Goal>"`.
   - If its `method` differs, update it with `sprint-lifecycle update --number <number> --method <scrum|kanban>`. If the helper refuses because the sprint is completed or already has a Jira sprint, stop and ask the admin to create a new sprint.
   - Use its `number`.
3. If no sprint with that name exists, create it with the `sprint-lifecycle` helper:
   ```bash
   python3 /workspace/vault/00_Agent_System/skills/sprint-lifecycle/sprint_state.py create \
     --start "<Start Date>" --end "<End Date>" \
     --name "<Sprint Name>" --goal "<Sprint Goal>" \
     --method "<Sprint Method>" \
     --actor "<admin>" \
     --registry /workspace/vault/01_Sprints/sprint-registry.yaml \
     --timezone "<config sprint.timezone>"
   ```
   The helper assigns the next number, validates the dates, and rejects overlaps with another non-completed sprint. If it returns `ERROR:`, report it to the admin and stop. If `sprint.timezone` is empty or unresolved, omit `--timezone` so the helper falls back to `SPRINT_TIMEZONE` or `Asia/Tehran`.
4. Record the sprint number for the kickoff summary. Do not create Jira tasks until the sprint is registered.
5. If the helper result contains `pending_jira_migration`, the sprint exists in the vault but not yet on the Jira board: run the `sprint-lifecycle` Jira migration steps before Step 3. If Jira denies the sprint creation, follow the permission-failure handling in Error Handling and report the partial state; do not call the sprint synced.

### Step 3 — Create/Update Jira Tasks

For each task in the plan:
1. Use `searchIssues` (JQL: `summary ~ "<title>" AND project = <PROJECT_KEY>`) to check if the task already exists.
2. **If it exists**: Use `updateIssue` to update fields (assignee, description with cause + proposed solution + acceptance criteria, story points from hours_needed).
3. **If it doesn't exist**: Use `createIssue` to create it with:
   - `project`: From config `jira.project_keys[0]`
   - `type`: "Task" (or "Story" based on context)
   - `summary`: The task title
   - `description`: Formatted Markdown with Cause, Proposed Solution, and Acceptance Criteria sections
   - `assignee`: The Jira username
   - Custom fields as appropriate (story points, sprint). For a kanban iteration, do not set a Jira sprint field; tasks stay on the kanban board.

Log each created/updated task key (e.g., `PROJ-42`) for the summary.

### Step 4 — Scaffold the Sprint Folder in Obsidian

If the folder exists from an auto-rollover, update it instead of recreating it:
- Keep carried-over task rows from `00_Sprint_Overview.md` that are not present in the plan (match by Jira key or title).
- Merge the plan's tasks, capacity, risks, and notes into the overview.
- Keep `01_Daily_Clarifications.md`.

Otherwise create the following structure in the vault:

```
01_Sprints/<Sprint_Name>/
├── 00_Sprint_Overview.md
└── 01_Daily_Clarifications.md
```

**`00_Sprint_Overview.md`** content:
```markdown
# <Sprint_Name>

**Sprint:** #<number>
**Goal:** <Sprint Goal>
**Method:** <Sprint Method>
**Duration:** <Start Date> → <End Date>

## Tasks

| # | Key | Title | Assignee | Hours | Status |
|---|-----|-------|----------|-------|--------|
| 1 | PROJ-XX | <title> | <assignee> | <hours> | To Do |
| ... |

## Capacity

<Copy of the capacity table from the input>

## Risks & Dependencies

<Copy from input>

## Notes

<Copy from input>
```

**`01_Daily_Clarifications.md`** content:
```markdown
# Daily Clarifications — <Sprint_Name>

> Developer responses to audit DMs are logged here chronologically.

---

<!-- Entries are appended by the nightly-audit-and-ping skill -->
```

### Step 5 — Git Commit & Push

1. Stage all new/modified vault files: `git add 01_Sprints/sprint-registry.yaml 01_Sprints/<Sprint_Name>/`
2. Commit: `git commit -m "Sprint kickoff: <Sprint_Name>"`
3. Push: `git push origin main`
4. If push fails: `git pull --rebase && git push`. If that also fails, alert the admin via Mattermost with the error details.

### Step 6 — Post Kickoff Summary in Mattermost

Post to the **team channel** (`config.yaml → gateway.mattermost.listen_channels[0]`):

```markdown
🚀 **Sprint Kickoff: <Sprint_Name>** (#<number>)

**Goal:** <Sprint Goal>
**Method:** <Sprint Method>
**Duration:** <Start Date> → <End Date>

**Tasks:** <N> tasks across <M> developers
<For each developer: "• @<mattermost_username>: <count> tasks (<total_hours>h)">

**Key deliverables:**
<Bullet list of task titles>

Sprint plan synced to Jira and Obsidian. Let's go! 💪
```

Send the summary via Hermes's built-in Mattermost channel messaging. Map Jira usernames to Mattermost usernames via `team-mapping.yaml`.

Never send the line "Sprint plan synced to Jira and Obsidian" when the Jira sprint or tasks are missing. Use a per-deliverable status instead, for example `Vault: registered · Jira sprint: pending permission · Jira tasks: 0 created`, and send the partial-completion report from Error Handling.

## Error Handling

- If any MCP tool call fails, log the error and continue with the remaining independent work (for example, vault scaffolding and commit). Do not abandon the vault registration or the rest of the plan because one Jira call failed, and do not keep retrying a denied integration.
- **Permission failure** (401/403, "Forbidden", "not authorized", "insufficient privileges", missing scope/role/membership): stop retrying that call, then report immediately using the partial-completion protocol in `SOUL.md`. State exactly which parts succeeded and which did not — for example, "Sprint-1 is registered in the vault (`01_Sprints/sprint-registry.yaml`) and the sprint folder exists, but the Jira sprint and tasks were not created because the service account lacks Manage Sprints on the board." If some Jira tasks were created before the denial, list their keys and the number of tasks left. Include the verbatim error, the current state, the concrete fix, and when/if the agent will retry.
- If a Jira sprint or task cannot be created because of permissions, still finish the vault scaffolding and commit it. Do not post a kickoff summary that says the plan was "synced to Jira"; either mark the Jira portion as pending in the summary or report the partial state first.
- If Git operations fail after retry, report the error but don't block the Jira sync. If the failure is a repository permission denial, name the local/remote split.
- Always report a final summary to the admin, even if partial. A partial summary must include the status of each deliverable: vault registry, vault folder, Jira sprint, Jira tasks, and Git push.
