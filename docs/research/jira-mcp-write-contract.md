# Research: Jira MCP write contract

> Throwaway research artifact for the Wayfinder ticket
> "Jira MCP write contract for task creation and estimates".
> Not for merge. Findings are from the running `jira-mcp` container and the
> agent container on 2026-12-05. No Jira writes were performed.

## Environment

- `mcp-atlassian` **0.24.8** (FastMCP 3.4.11), streamable HTTP at `/mcp:9000`.
- Backing Jira: **Jira Server 8.21.0** (Server/DC, not Cloud).
- The server exposes **61 tools**, all named `jira_*` (for example
  `jira_create_issue`, `jira_update_issue`, `jira_search`,
  `jira_add_issues_to_sprint`).
- Hermes prefixes them as `mcp__jira__jira_*`.

## Blocker: the agent's Jira MCP config does not match Hermes or the server

1. **Tool names.** `config.yaml` declares 15 tools (`createIssue`,
   `updateIssue`, `searchIssues`, `getAgileBoards`, ...). None of those names
   exist on the server; the server uses snake_case (`jira_create_issue`, ...).
   Three declared convenience wrappers (`getActiveSprintTasks`,
   `getTasksByAssignee`, `getSprintBoard`) have no server counterpart.
2. **Auth shape.** `mcp_servers.jira.auth` is a mapping
   `{type: bearer, token: ...}`. Hermes expects `auth` to be the string
   `"oauth"` or a `headers:` mapping, and calls `.lower()` on it. The current
   shape raises `AttributeError`.
3. **Tools filter shape.** `mcp_servers.jira.tools` is a list of declarations.
   Hermes expects a mapping with `include` / `exclude`, and calls
   `.get("include")` on it. The current shape raises `AttributeError`.
4. **Observed result.** `hermes mcp test jira` inside the agent container
   reports `Auth: none` and a connection failure. The server itself accepts a
   Bearer PAT when called directly.

**Implication:** the Jira write design must specify the real tool names and the
correct Hermes MCP config shape, and rollout must repair the client config
before any write can be validated. This is a prerequisite, not a design
alternative.

## Issue creation

`jira_create_issue` schema:

| Argument | Required | Notes |
|---|---|---|
| `project_key` | yes | Pattern `^[A-Z][A-Z0-9_]+$` |
| `summary` | yes | |
| `issue_type` | yes | `Task`, `Bug`, `Story`, `Epic`, `Subtask` |
| `assignee` | no | Email, display name, account ID (`accountid:...`), or bare id |
| `description` | no | Markdown; converted to Jira wiki markup on Server/DC |
| `components` | no | Comma-separated names |
| `additional_fields` | no | JSON **string** of extra fields, including `reporter` and `customfield_*` |

- **Reporter is not a top-level argument.** It can be set only through
  `additional_fields`, for example `{"reporter": "<username>"}`. On this
  Jira Server, the value resolves to a login name and is written as
  `{"name": "<login>"}`.
- **Reporter is required by the project's create screen** for Task, Story,
  and Bug. Omitting it is expected to fail with `400 Reporter is required`.
  The feature's "reporter best effort" rule therefore needs a concrete
  fallback: creator's Jira username, else the service account, else a
  reported partial failure. It cannot silently omit reporter on this project.
- **Assignee** resolves to the Jira login and is written as
  `{"name": "<login>"}`; the server also makes a post-create assignee call.
- **Custom fields** can be sent as `customfield_XXXXX` keys. Unknown field
  names are silently skipped with a warning.
- **Sprint field:** there is no sprint argument. The sprint custom field is
  not on the project's create screen, so sprint attachment must use
  `jira_add_issues_to_sprint`.
- **Create screen:** Task requires `project`, `summary`, `issuetype`, and
  `reporter`. Epic adds an Epic Name field; Sub-task adds `parent`.

## Issue update

`jira_update_issue` schema:

- `issue_key` (required)
- `fields` (JSON string) and `additional_fields` (JSON string, merged last)
- `components`, `attachments`, `attachments_base64`
- `transition`, `comment`, `comment_visibility`
- `worklog`, `worklog_started`
- `return_fields` (default `*all`)

- Can change `summary`, `description`, `assignee`, `reporter`, and custom
  fields.
- `project` is ignored; `status` changes must use `transition`.
- Fields not on the project's **Edit** screen are rejected by Jira (400).
- **Partial failures are returned with `isError: false`.** The JSON contains
  `message` (`Issue update failed` or `Issue update completed with errors`)
  and `operations_failed`. The caller must inspect this, not just `isError`.
- `jira_update_sprint` similarly returns an `error` key with `isError: false`
  on failure. Sprint updates are not reliable success signals.

## Search

- `jira_search` takes `jql`, `fields`, `limit` (default 10), `start_at`,
  `projects_filter`, `expand`.
- Effective maximum on this Server/DC deployment is **50** (`limit` is
  clamped).
- Server/DC paginates with `start_at`; the response includes `total`,
  `start_at`, `max_results`, `issues`.
- `jira_search` returns the raw stored description; on this Jira 8.21
  instance that is HTML, unlike `jira_get_issue`, which cleans it to Markdown.
  Dedup matching should use `summary` and keys, not raw descriptions.

## Issue type `Task`

- `Task` exists and is a standard type. Creating one needs the required
  fields above, including `reporter`.

## Sprint attachment

- `jira_add_issues_to_sprint` takes `sprint_id` (numeric string) and
  `issue_keys` (comma-separated).
- It accepts active and future sprints; closed sprints are refused by Jira.
- Adding an issue already in another sprint **moves** it, with no error.
- The Jira endpoint has a documented 50-issue cap per request; the tool does
  not chunk. Large carries can fail as a whole.
- `jira_create_sprint` rejects a start date in the past and creates a future
  sprint. Activate with `jira_update_sprint(state="active")`.

## Estimates and time tracking

- **Story points are effectively unavailable.** The project has an
  "Original story points" custom field, but it is not on the Task create or
  edit screens, so it cannot be set reliably. This matches the feature's
  "hours only, no story points" decision.
- **Time tracking fields exist but are not on the edit screen.**
  `jira_update_issue` cannot set `timetracking` or the original estimate
  reliably.
- `jira_add_worklog` is the supported path to an original/remaining estimate:
  it accepts `time_spent`, `original_estimate`, and `remaining_estimate`.
  Whether the team wants worklogs as the estimate mechanism is a design
  decision for the carry-over ticket; the feature's default is to keep hours
  in the description.

## Error behavior

Three layers:

1. **Transport/auth:** missing credentials produce HTTP 401 before any tool
   call, with `{"error": "Authentication required: no Atlassian credentials
   were provided."}`.
2. **Tool errors:** Jira 400/401/403/404 and JQL errors produce
   `isError: true`, one text block, and
   `Error calling tool '<name>': <detail>`. Example 403 text:
   `Authentication failed for Jira API (403). Token may be expired or
   invalid.`
3. **Silent or partial failures:**
   - Board and sprint **list** reads catch `HTTPError` and return `[]`; a 403
     can look like "no boards/sprints".
   - `jira_update_issue` returns `operations_failed` with `isError: false`.
   - `jira_update_sprint` returns an `error` key with `isError: false`.

The write contract must treat `isError`, `operations_failed`, `error`, and
empty list results as separate signals. A generic "no error" is not proof of
success.

## Other useful tools

- Links: `jira_create_issue_link`, `jira_link_to_epic`, `jira_get_link_types`.
- Comments: `jira_add_comment`, `jira_edit_comment`.
- Transitions: `jira_get_transitions`, `jira_transition_issue`.
- Worklogs: `jira_add_worklog`, `jira_get_worklog`.
- Batch: `jira_batch_create_issues`, `jira_batch_get_changelogs`.
- Backlog: `jira_move_issues_to_backlog`.

## Implications for the feature

1. Repair the Hermes Jira MCP config (tool names, auth, tool filter) before
   relying on any Jira write.
2. Reporter cannot be silently omitted on this project; define a fallback
   chain and report a partial write when no valid reporter exists.
3. Never set sprint at create time; create the issue, then attach it with
   `jira_add_issues_to_sprint` after the Jira sprint exists.
4. Check `operations_failed` and `error` payloads, not only `isError`.
5. Dedup searches use summary text and issue keys; raw descriptions are HTML.
6. Keep hours in the description unless the team explicitly chooses worklogs
   for estimates.
