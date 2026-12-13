# Nabat-Scrum-Agent — Active Capabilities

> Registry of approved skills and their operational status. Only skills listed here with status `active` are available for execution. New skills must pass admin MR review before being added.

---

## Core Skills

| Skill | Status | Trigger | Schedule | Description |
|-------|--------|---------|----------|-------------|
| `task-intake` | active | all-users command | manual | Draft intake and resume, dedup, capacity and declared days off, submit, peer/carry requests with decline and contest, Jalali dates in the person voice, and the caller's private `my metrics` view |
| `task-approval` | active | admin-only command | manual | Dedup decisions, the batched sprint/ad-hoc review, manager-assigned work, peer escalation and contest uphold, carry decisions, post-approval edits, `config check`, and manager metrics/faults |
| `task-scheduler` | active | cron | `config: task-sweep` | One global reminder sweep, the write retry, the metrics replay, `cron reconcile`, and the 12:00 totals-only `metrics digest`; private DMs otherwise. The ad-hoc proposal post is a management surface, not a team channel |
| `sprint-kickoff` | active | admin-only command | manual | Register sprint metadata, scaffold the vault folder, and post one neutral "planning opened"; no Scrum task parsing, validation, or Jira task writes |
| `sprint-lifecycle` | active | admin-only command + cron | `config: sprint-lifecycle-tick` | Create/start/end/update Scrum/Kanban sprints; auto-transition and 14-day rollover, plus the deterministic 00:05 tick |
| `check-sprint-status` | active | all-users command | manual | Read-only sprint list/status for any team member |
| `nightly-audit-and-ping` | active | cron | `config: nightly-audit` | Jira ↔ GitLab audit, consolidated developer DMs |
| `daily-management-report` | active | cron | `config: daily-report` | 48-hour management report with Mermaid diagrams, the admin-only leadership metrics table, then `metrics digest` |
| `agent-backlog-groomer` | active | admin-only command | manual | Capture & refine improvement requests via Grill Mode |

## Built-in Capabilities

| Capability | Status | Description |
|------------|--------|-------------|
| One config schema | active | `config check [--json]` validates the deployed `nabat:` zone, prints every effective value, source and reload class, and refuses an unknown, mistyped or out-of-range key. The README reference is generated from the schema and a drift test pins it |
| Declarative cron | active | `nabat.schedules` is the only cron definition; `cron reconcile [--dry-run]` creates, edits in place, or removes only the managed Hermes jobs. `verify.sh --section config` fails on drift or on a `TZ` that differs from `nabat.sprint.timezone` |
| Reader taxonomy | active | Every failure declares `person`, `operator` or `agent` on its class and carries `reader` beside `code` in the envelope. Person failures speak Persian in the «problem؛ action» voice, operator diagnostics stay English and framed, and agent errors are never relayed |
| Jalali dates | active | Every date-taking command accepts Gregorian and Jalali input, stores ISO, and shows the Jalali date in parentheses; a year-less date resolves inside the command's window or asks one clarifying question |
| Decline and contest | active | A target's decline carries a catalogued reason code whose coarse band the creator sees. The creator or an admin contests inside one working day; an admin upholds the decline or uses the marked override only in the allowed bands |
| Decision notices | active | Accept, edit, send-back and cancel each send one ledgered Persian DM to the developer, rebuilt from the review record and Draft after a deferral or a crash |
| Two metrics audiences | active | Town-square gets team totals with no names or vault paths, above the three-active-developer floor. The per-person table stays in the admin report and the append-only private log. The merged-MR column comes from a close-time GitLab read over the configured project scope; a skipped or failed read records `gitlab_read` and keeps the count `null` (`—`), while a successful empty read is `0` |
| Persian vault history | active | Every task-skill vault commit message is composed by `tasklib.language.vault_commit` with one of five fixed Persian subjects and Latin ids, dates, sprint names and paths. Deployment-level commits (vault scaffold, Keycloak and Mattermost team-mapping syncs) are operator metadata and stay English; they are an explicit allowlist in the structural test, recorded in `.out-of-scope/deployment-vault-commits.md` |
| Vault Git sync | active | Checkpoint commits at task boundaries (task ready, cancelled, declarations confirmed, submitted, day boundary, stop); the 00:05 tick makes its own single commit |
| RBAC enforcement | active | Helper-enforced: only `MM_ADMIN_USERS` grants admin power. The deleted `gateway.mattermost` block granted nothing, and no config list substitutes for the env allowlist |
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
