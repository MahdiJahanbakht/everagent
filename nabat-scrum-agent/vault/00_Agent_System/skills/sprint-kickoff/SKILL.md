---
name: sprint-kickoff
description: Parse a Markdown sprint plan, validate completeness, sync to Jira, scaffold the sprint folder in the Obsidian vault, commit/push to Git, and post a kickoff summary in Mattermost. Admin-only.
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
4. **Sprint name uniqueness**: Check that `01_Sprints/<Sprint_Name>/` doesn't already exist in the vault. Flag if it does.

If there are **blocking** validation errors (missing required fields, unknown assignees), report them to the admin in Mattermost and stop. The admin must fix and resubmit.

If there are only **warnings** (capacity overload), report them and ask the admin to confirm proceeding.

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
   - Custom fields as appropriate (story points, sprint)

Log each created/updated task key (e.g., `PROJ-42`) for the summary.

### Step 4 — Scaffold the Sprint Folder in Obsidian

Create the following structure in the vault:

```
01_Sprints/<Sprint_Name>/
├── 00_Sprint_Overview.md
└── 01_Daily_Clarifications.md
```

**`00_Sprint_Overview.md`** content:
```markdown
# <Sprint_Name>

**Goal:** <Sprint Goal>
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

1. Stage all new/modified vault files: `git add 01_Sprints/<Sprint_Name>/`
2. Commit: `git commit -m "Sprint kickoff: <Sprint_Name>"`
3. Push: `git push origin main`
4. If push fails: `git pull --rebase && git push`. If that also fails, alert the admin via Mattermost with the error details.

### Step 6 — Post Kickoff Summary in Mattermost

Post to the **team channel** (`config.yaml → gateway.mattermost.listen_channels[0]`):

```markdown
🚀 **Sprint Kickoff: <Sprint_Name>**

**Goal:** <Sprint Goal>
**Duration:** <Start Date> → <End Date>

**Tasks:** <N> tasks across <M> developers
<For each developer: "• @<mattermost_username>: <count> tasks (<total_hours>h)">

**Key deliverables:**
<Bullet list of task titles>

Sprint plan synced to Jira and Obsidian. Let's go! 💪
```

Send the summary via Hermes's built-in Mattermost channel messaging. Map Jira usernames to Mattermost usernames via `team-mapping.yaml`.

## Error Handling

- If any MCP tool call fails, log the error, continue with remaining tasks, and report partial results to the admin.
- If Git operations fail after retry, report the error but don't block the Jira sync.
- Always report a final summary to the admin, even if partial.
