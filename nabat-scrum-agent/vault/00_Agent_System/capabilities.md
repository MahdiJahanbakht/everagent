# Nabat-Scrum-Agent — Active Capabilities

> Registry of approved skills and their operational status. Only skills listed here with status `active` are available for execution. New skills must pass admin MR review before being added.

---

## Core Skills

| Skill | Status | Trigger | Schedule | Description |
|-------|--------|---------|----------|-------------|
| `sprint-kickoff` | active | admin-only command | manual | Parse sprint plan, validate, sync to Jira, scaffold vault, post kickoff |
| `sprint-lifecycle` | active | admin-only command + cron | `5 0 * * *` | Create/start/end/update Scrum/Kanban sprints; auto-transition and 14-day rollover |
| `check-sprint-status` | active | all-users command | manual | Read-only sprint list/status for any team member |
| `nightly-audit-and-ping` | active | cron | `0 20 * * *` | Jira ↔ GitLab audit, consolidated developer DMs |
| `daily-management-report` | active | cron | `0 12 * * *` | 48-hour management report with Mermaid diagrams |
| `agent-backlog-groomer` | active | admin-only command | manual | Capture & refine improvement requests via Grill Mode |

## Built-in Capabilities

| Capability | Status | Description |
|------------|--------|-------------|
| Vault Git sync | active | Batch commit/push per skill execution |
| RBAC enforcement | active | Admin vs. user permission separation |
| Permission-failure reporting | active | Immediate partial-completion report to the requester and management: what succeeded, what was denied, exact state, and a fix when known |
| Write-approval gate | active | Core memory/skill mutations require admin MR |
| Conflict resolution | active | Rebase-retry on vault push conflicts |
| DM consolidation | active | Max one DM per developer per audit cycle |
| Message queue | active | Inbound messages queued during scheduled skills |

## Pending / Backlog

See [backlog.md](backlog.md) for proposed capabilities awaiting refinement and approval.
