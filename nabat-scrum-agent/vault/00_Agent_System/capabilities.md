# Nabat-Scrum-Agent — Active Capabilities

> Registry of approved skills and their operational status. Only skills listed here with status `active` are available for execution. New skills must pass admin MR review before being added.

---

## Core Skills

| Skill | Status | Trigger | Schedule | Description |
|-------|--------|---------|----------|-------------|
| `task-intake` | active | all-users command | manual | Draft intake and resume, dedup, capacity and declared days off, submit, peer/ad-hoc/carry requests, and the caller's private `my metrics` view |
| `task-approval` | active | admin-only command | manual | Dedup decisions, the batched sprint/ad-hoc review, manager-assigned work, peer escalation, carry decisions, post-approval edits, and manager metrics/faults |
| `task-scheduler` | active | cron | `config: task-sweep` | One global reminder sweep, the write retry, the metrics replay, and the 12:00 totals-only town-square digest; private DMs otherwise. The ad-hoc proposal post is a management surface, not a team channel |
| `sprint-kickoff` | active | admin-only command | manual | Register sprint metadata, scaffold the vault folder, and post one neutral "planning opened"; no Scrum task parsing, validation, or Jira task writes |
| `sprint-lifecycle` | active | admin-only command + cron | `config: sprint-lifecycle-tick` | Create/start/end/update Scrum/Kanban sprints; auto-transition and 14-day rollover, plus the deterministic 00:05 tick |
| `check-sprint-status` | active | all-users command | manual | Read-only sprint list/status for any team member |
| `nightly-audit-and-ping` | active | cron | `config: nightly-audit` | Jira ↔ GitLab audit, consolidated developer DMs |
| `daily-management-report` | active | cron | `config: daily-report` | 48-hour management report with Mermaid diagrams, the admin-only leadership metrics table, then `metrics digest` |
| `agent-backlog-groomer` | active | admin-only command | manual | Capture & refine improvement requests via Grill Mode |

## Built-in Capabilities

| Capability | Status | Description |
|------------|--------|-------------|
| Vault Git sync | active | Checkpoint commits at task boundaries (task ready, cancelled, declarations confirmed, submitted, day boundary, stop); the 00:05 tick makes its own single commit |
| RBAC enforcement | active | Helper-enforced: only `MM_ADMIN_USERS` grants admin power, and the `gateway.mattermost.rbac` lists in `config.yaml` are documentation only and grant nothing |
| Identity binding | active | `whoami` / `admin whoami` read the gateway-authenticated sender; the helper refuses an `--actor` that differs, and startup fails if `team-mapping.yaml` is still the scaffold |
| Cutover guard | active | `feature guard --sprint` names the owner of a sprint: the new task flow at or above the cutover, the legacy path below it or when the feature is off, or neither when no sprint can be named |
| Single-writer gate | active | Only `tasks write` may create, update, or attach a Scrum Jira task; post-approval edits, cancellations, ad-hoc, peer, and carry changes all become a `pending_action` for that one writer, and `verify.sh` fails on any other reference |
| Feature switch | active | `off` / `dry_run` / `live` in `01_Sprints/.task-feature.yaml`, fail-closed on a missing, unreadable, or unknown value; removing both cron jobs is the emergency stop |
| Permission-failure reporting | active | Immediate partial-completion report to the requester and management: what succeeded, what was denied, exact state, and a fix when known |
| Write-approval gate | active | Core memory/skill mutations require admin MR |
| Conflict resolution | active | Rebase-retry on vault push conflicts |
| DM consolidation | active | Max one DM per developer per audit cycle |
| Message queue | active | Inbound messages queued during scheduled skills |

## Pending / Backlog

See [backlog.md](backlog.md) for proposed capabilities awaiting refinement and approval.
