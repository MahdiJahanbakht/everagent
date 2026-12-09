# Carry-over clarification

Two working days before the closing sprint ends, `task-approval` opens the
carry-over review and the helper sends each developer **one** DM listing their
own unfinished written tasks: task id, Jira key, title, original estimate, last
known remaining, and Jira status category, sorted by task id. An unmatched Jira
issue (`needs_vault_link`) or an unmapped assignee (`needs_assignee`) is never in
a developer's DM.

**The reply form.** One line per task, starting with the task id or Jira key:

```text
remain <hours> <valid|reduced|extend> [; done <note>] [; blocked <reason>] [; scope <note>]
```

- `valid` keeps the last known remaining; `reduced <h>` lowers it; `extend <h>`
  may exceed the original estimate.
- `done <note>` records progress; `blocked <reason>` reports a blocker without
  changing hours; `scope <note>` records changed scope and is never applied as an
  estimate edit.
- `blocked` and `scope` alone are accepted for that task. Anything else free-form
  is parsed only when unambiguous; otherwise the helper returns
  `CARRY_REPLY_INVALID` with `details.errors` and records nothing.

**Confirm reductions and extensions.** Send a `reduced` or `extend` reply
without `--confirm` first. The helper echoes `data.parsed` and
`data.confirmation_text` and records nothing. After the developer confirms, call
`carry collect` again with the same `--reply` and `--confirm`. A correction before
any admin decision replaces that task's proposal and gets a new
`proposal_version`; the earlier proposal is superseded, not edited in place.

**Partial and silent replies.** A reply may cover some tasks; the rest stay
unclarified until 17:00 on the last working day. After the deadline the helper
marks them `unclarified`, keeps the last known remaining, and writes no Draft and
no Jira: silence never means done, blocked, or changed. Never invent a reply for
a developer and never send an admin-supplied proposal from this skill; that is
`carry propose` in `task-approval`.

**The record and the result.** The helper writes
`01_Sprints/<Closing_Sprint>/planning/carry-over-review.md`, append-only at entry
level, under its own lock. It is admin-only and is never posted to the team
channel. This skill only collects the developer's answer; the admin decides and
applies it. An approved or last-known remaining later appears as a
pre-approved, `carried` task in the successor Draft (`consent_source:
previous_sprint`), and a rejected or undecided review keeps the last known
remaining with no estimate change. Never tell the developer their estimate
changed before `carry status` reports `apply_status: applied`.
