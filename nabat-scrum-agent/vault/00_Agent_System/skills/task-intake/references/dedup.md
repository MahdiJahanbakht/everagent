# Deduplication

**When to check.** Run `dedup search` after the title and cause are captured,
before asking for the proposed solution. Run it again whenever the title or
cause changes, and before a task becomes ready. The corpus is the configured
Jira project (standard types, open plus Done/Closed updated in the last 90
days), every current-sprint Draft, and every peer request in them. There is no
prior-sprint Draft scan.

**What comes back.** The helper returns at most three ranked candidates, each
with a key or Draft task id, status, assignee, sprint, `why`, and one label:
`likely duplicate`, `possible`, or `same-key`. Raw scores stay in the log, not
the DM. The task holds `needs_clarification` while a choice is open.

**Present, then choose.** One message per task: name the task, list the
candidates compactly, and offer exactly `new`, `update <KEY>`, and `cancel`.
Never choose for the developer. `new` keeps the task; `update` records the
existing issue or the developer's own task id as the target; `cancel` ends the
task with the reason `duplicate`. A changed decision before ready is a new log
entry, never an edit of the old one.

**Hard collisions.** A Jira key already referenced by another developer's Draft
task, or a strong cross-developer Draft-only match, is a hard collision. The
task is `escalated`, the developer is offered no `update`, and the manager
decides privately with `dedup decide` in `task-approval`. Never take another
developer's work unilaterally, and never merge.

**Update is not automatic.** `update` is valid only for the same project, not
linked to another Draft task, assigned to this developer (or approved by a
manager), not Done, and not already in another sprint. A Done issue, another
sprint, or another developer's task escalates instead. The update is recorded as
`update_existing` plus `dedup_resolution_key`; the scheduler-owned `task-scheduler`
writer performs the write.

**Jira unavailable.** If Jira cannot be read, the helper sets
`dedup_status: needs_clarification`, `dedup_reason: jira_unavailable`, and holds
the task. Never mark it clear, never retry in a loop, and never create a Jira
issue. Tell the developer the check is blocked and that a manager has been
notified.

**The log.** Every search and decision appends to
`01_Sprints/<Sprint>/planning/dedup-log.md`. It is append-only and hash-chained;
corrections are new entries. Never edit it by hand and never post it in a team
channel.

**The ready gate.** A task cannot become `ready` while dedup is
`needs_clarification` or `escalated`, or while any candidate lacks a resolution.
`submit` will not report the plan ready, and `task confirm` refuses. A manager
decision or a settled search is the only way through; there is no timeout that
resolves to `new`.
