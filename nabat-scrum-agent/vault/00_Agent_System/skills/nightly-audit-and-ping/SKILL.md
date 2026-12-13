---
name: nightly-audit-and-ping
description: Cross-check active Jira tasks against GitLab commits, MRs, and issue links. Send one consolidated, polite Mattermost DM per developer for anomalies. Log audit results and developer replies.
trigger: scheduled
schedule: config            # nabat.schedules.nightly-audit
---

# Nightly Audit & Ping

You are executing the **nightly-audit-and-ping** skill. This runs automatically at 20:00 daily via the Hermes scheduler. It audits Jira ↔ GitLab alignment and follows up with developers on anomalies — politely, privately, and efficiently.

## Core Rules (Read First)

1. **One DM per developer per cycle.** Bundle all anomalies for a developer into a single message.
2. **Never post anomalies in public channels.** All follow-ups are 1-on-1 DMs.
3. **Respect DM hours.** The default window is `07:00-20:00`; use `preferred_dm_hours` from `team-mapping.yaml` only when it overrides that default. If outside hours, still log the audit but delay the DM until the next day's window.
4. **Assume good intent.** Present findings as observations, not accusations.
5. **Tone reference:** Follow the DM style in `SOUL.md`.

## Procedure

### Step 1 — Load Context

1. Read `00_Agent_System/team-mapping.yaml` to map identities and DM preferences. The team uses Keycloak SSO, so one `username` covers Jira, GitLab, and Mattermost; use a per-service key only when it is present and differs from `username`.
2. Read the active sprint's `00_Sprint_Overview.md` to know the current sprint name and task list.
3. Load thresholds from config.yaml:
   - `stall_hours` (default: 24)
   - `mr_review_wait_hours` (default: 48)

### Step 2 — Fetch Jira Sprint Data

Use `getActiveSprintTasks` MCP tool to get all tasks in the active sprint. For each task, note:
- `key` (e.g., PROJ-42)
- `summary` (title)
- `assignee`
- `status` (To Do, In Progress, In Review, Done)
- `updated` (last Jira update timestamp)

### Step 3 — Cross-Check Against GitLab

For each **In Progress** or **In Review** task, use `glab` CLI to check for GitLab activity:

```bash
# Check for branches matching the Jira key
glab api "projects/:id/repository/branches?search=<JIRA_KEY>" 2>/dev/null

# Check for commits mentioning the Jira key (last 48h)
glab api "projects/:id/repository/commits?since=<48h_ago>&all=true" 2>/dev/null | jq '[.[] | select(.message | test("<JIRA_KEY>"))]'

# Check for MRs referencing the Jira key
glab mr list --search "<JIRA_KEY>" 2>/dev/null

# Check for MRs by the assignee's GitLab username
glab mr list --author "<gitlab_username or username>" --state opened 2>/dev/null
```

Map Jira assignees to GitLab usernames via `team-mapping.yaml`: use the entry's `gitlab_username` when present, otherwise its `username`.

### Step 4 — Detect Anomalies

Flag each of these anomaly types:

| Anomaly | Detection Logic |
|---------|----------------|
| **Stalled task** | Status = "In Progress" AND no GitLab commits/branch updates for the task in the last `stall_hours` |
| **Unlinked MR** | An open MR by the developer that doesn't reference any active Jira task in its title, description, or branch name |
| **Stalled MR review** | An MR with status "In Review" or awaiting review for more than `mr_review_wait_hours` |
| **Status drift** | Jira says "To Do" but GitLab shows recent commits/branches for that task; or Jira says "Done" but MR is still open |
| **Missing GitLab activity** | Task "In Progress" for >24h with zero matching branches, commits, or MRs |

### Step 5 — Build Consolidated DMs

Group anomalies by **developer** (Jira assignee). For each developer with anomalies:

1. **Check DM hours**: Use the entry's `preferred_dm_hours`, defaulting to `07:00-20:00` when absent. If the current time is outside that window, mark the DM as "deferred" and skip sending (log it for the next cycle).
2. **Compose one message** covering all their anomalies. Follow SOUL.md tone:
   - Greeting + acknowledgment
   - Each anomaly as an observation with a question
   - Offer to help
   - Close with appreciation
3. **Send via Hermes's built-in Mattermost DM**, using their `mattermost_username` when present, otherwise their `username`.
4. **Log the DM post_id** for tracking replies.

### Step 6 — Log to Obsidian Vault

Append the audit results to the active sprint's `01_Daily_Clarifications.md`:

```markdown
## حسابرسی — YYYY-MM-DD 20:00

### ناهمگامی های یافت شده
| تسک | مسئول | نوع ناهمگامی | جزئیات |
|------|-----------|-------------|--------|
| PROJ-42 | jane.doe | stalled | 30 ساعت در وضعیت In Progress، بدون کامیت |

### پیام های مستقیم ارسال شده
| مسئول | شناسه پست | تعداد ناهمگامی | تعویق؟ |
|-----------|---------|---------------|-----------|
| jane.doe | abc123 | 2 | خیر |

### پاسخ های توسعه دهندگان
<!-- با رسیدن پاسخ ها از طریق gateway پر می شود -->

---
```

### Step 7 — Process Pending Replies from Previous Cycle

Check if there are developer replies to DMs from the **previous** audit cycle:

1. For each DM post_id logged in yesterday's audit entry, fetch replies via Hermes's built-in Mattermost DM history.
2. For any new replies found, append them under the previous day's "Developer Replies" section:
   ```markdown
   - **jane.doe** (replied YYYY-MM-DD HH:MM): "The auth service dependency was down, back now. Should be done tomorrow."
   ```
3. Mark the reply with 💬 to indicate verified developer context.

### Step 8 — Git Commit & Push

1. `git add 01_Sprints/<Sprint_Name>/01_Daily_Clarifications.md`
2. `git commit -m "ممیزی شبانه: YYYY-MM-DD"`
3. `git push` (with rebase-retry on conflict)

## Error Handling

- If `glab` commands fail (network, auth), log the failure and proceed with Jira-only audit. Note in the audit log that GitLab data was unavailable. If the failure is a credential or permission denial (401/403), send the partial-completion report from `SOUL.md` to the admins and management channel; do not treat it as a routine outage.
- If Mattermost DM fails for a developer, log the failure and continue with others.
- If Git push fails after retry, alert admin via Mattermost.
- Never skip the audit log write — even if all external calls fail, record what was attempted.
