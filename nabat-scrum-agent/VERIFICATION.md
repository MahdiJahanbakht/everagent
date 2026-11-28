# Nabat-Scrum-Agent — Verification Checklist

> Use alongside `verify.sh` (automated checks). This manual checklist covers
> things that need human eyes.

---

## Pre-Flight (Before First Run)

- [ ] **`.env` populated**: Copy `.env.example` to `.env` and fill in all values
- [ ] **Corporate CA cert**: Place your `company-ca.crt` in `certs/` directory
- [ ] **Team mapping**: Edit `vault/00_Agent_System/team-mapping.yaml` with actual team member identities
- [ ] **Jira project key**: Set `JIRA_PROJECT_KEY` in `.env` to your actual project
- [ ] **Mattermost channels**: Create the team and management channels, add the bot
- [ ] **Vault Git repo**: Create the GitLab repo for the Obsidian vault, push the initial scaffold

## Automated Smoke Tests

```bash
# Build and start the container
docker compose up -d

# Run verification inside the container
docker compose exec nabat-scrum-agent /app/verify.sh

# Or run specific sections
docker compose exec nabat-scrum-agent /app/verify.sh --section git
docker compose exec nabat-scrum-agent /app/verify.sh --section glab
docker compose exec nabat-scrum-agent /app/verify.sh --section jira
docker compose exec nabat-scrum-agent /app/verify.sh --section mattermost
docker compose exec nabat-scrum-agent /app/verify.sh --section rbac
docker compose exec nabat-scrum-agent /app/verify.sh --section llm
```

## Manual Verification

### 1. Obsidian Vault Git Sync
- [ ] Agent can clone the vault repo on startup (check container logs)
- [ ] Agent can commit and push a test file
- [ ] Conflict resolution works: edit a file in the repo while agent runs, verify rebase-retry

### 2. GitLab (glab CLI)
- [ ] `glab mr list` returns results (or empty list, not an error)
- [ ] `glab api projects/:id/repository/branches` works
- [ ] Branch name search finds branches matching Jira key patterns

### 3. Jira MCP
- [ ] `getActiveSprintTasks` returns the current sprint's tasks
- [ ] `createIssue` creates a test issue successfully
- [ ] `searchIssues` with JQL returns expected results
- [ ] Clean up: delete the test issue

### 4. Mattermost
- [ ] Bot can post to the team channel
- [ ] Bot can send a DM to a test user
- [ ] Bot can create a thread and reply to it
- [ ] DM reply from a user is received by the gateway

### 5. RBAC & Permissions
- [ ] Admin user can trigger `sprint-kickoff` command
- [ ] Non-admin user is rejected from `sprint-kickoff` with a polite message
- [ ] Non-admin user can use `check-sprint-status` (all_users allowlist)
- [ ] Write-approval gate prevents unauthorized skill modifications

### 6. Sprint Kickoff (End-to-End)
- [ ] Submit a test sprint plan via Mattermost
- [ ] Agent validates and reports any issues
- [ ] Jira tasks are created/updated correctly
- [ ] Sprint folder scaffolded in the vault
- [ ] Kickoff summary posted in team channel

### 7. Nightly Audit (Simulated)
- [ ] Manually trigger the nightly audit skill
- [ ] Verify it cross-checks Jira ↔ GitLab correctly
- [ ] Verify DMs are consolidated (one per developer)
- [ ] Verify DM tone matches SOUL.md guidelines
- [ ] Verify audit log written to `01_Daily_Clarifications.md`

### 8. Daily Report (Simulated)
- [ ] Manually trigger the daily report skill
- [ ] Verify Mermaid pie chart renders correctly in Mattermost
- [ ] Verify blocker dependency graph appears when blockers exist
- [ ] Verify developer clarifications are included (not raw silence)
- [ ] Verify report archived in `02_Daily_Reports/`

### 9. Agent Backlog Groomer
- [ ] `backlog add: test idea` creates a new BL-NNN entry
- [ ] `backlog refine: BL-NNN` enters Grill Mode (one question at a time)
- [ ] `backlog stage: BL-NNN` creates a Git branch + MR
- [ ] Admin receives Mattermost notification with MR link
- [ ] Admin can request edits via chat and agent applies them

## Post-Verification

- [ ] Delete test Jira issues
- [ ] Delete test Git branches
- [ ] Clear test entries from `backlog.md`
- [ ] Verify container logs are clean (no recurring errors)
