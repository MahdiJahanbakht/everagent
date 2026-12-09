# Job 1 — the Jira writer

### Step 1 — run the writer

```bash
python3 /workspace/vault/00_Agent_System/skills/tasklib/cli.py \
  tasks write --sprint Sprint-12
```

| Intent | Command |
|---|---|
| Write the active sprint's approved tasks | `tasks write --sprint <name-or-number>` |
| Write one task only (deliberate retry) | `tasks write --sprint <name-or-number> --task <id>` |
| Allow more in-run transient retries | `tasks write --sprint <name-or-number> --retries <n>` |
| Flag the write as late manager consent | `tasks write --sprint <name-or-number> --late` |
| Rehearse without creating or writing | `tasks write --sprint <name-or-number> --dry-run` |

- Use the sprint name or number the schedule names (the active sprint at sprint
  start). Never guess a different sprint.
- `--task <id>` writes one task only; use it for a deliberate retry.
- `--retries <n>` sets the in-run retry budget for a transient or unknown
  failure. The default is one retry; never raise it to paper over a repeated
  failure.
- `--late` flags the write as late manager consent on every task it writes.
- `--dry-run` performs the same preflight, marker search, and sprint read, and
  reports the planned calls without creating, updating, attaching, auditing, or
  writing an overview row. Use it to rehearse.

The helper processes tasks in numeric id order (`-T2` after `-T1`) across every
Draft in the sprint. One task's refusal never blocks the others — **except a
permission failure**, which stops the endpoint for the rest of the run; the next
run probes it once and resumes if the permission is fixed. Read the per-task
`status`, `gate_reason`, and `error_class` in the envelope.

### Step 2 — relay the envelope

The envelope's `data` has one result per task (`task_id`, `action`, `status`,
`gate_reason`, `jira_key`, `sprint_id`, `created`, `attached`, `adopted`,
`verified`, `error_class`, `stuck`, `deliverables`, `notifications`,
`planned_calls`) and a `counts` summary.

- `written` — the issue exists, is attached to the active sprint, and verified.
- `partial` — the issue exists and the key is retained, but a deliverable
  (attach, read-back, overview, git, or draft) is pending. The next run retries
  only the missing part; never tell anyone to create a new issue.
- `gated` — a wait-and-retry condition (`search_unavailable`, `sprint_missing`,
  `sprint_closed`, `sprint_not_active`, `wrong_sprint`, `permission`, …).
  Nothing was created. `permission` also means the endpoint stopped for the
  run.
- `blocked` — a refusal that needs a human (`consent_stale`, `conflict`,
  `hard_collision`, `update_target_missing`, `update_target_done`,
  `validation_content`, `validation_config`, `reporter_missing`,
  `multi_project`, `dedup_unresolved`). Do not retry it unchanged; relay the
  escalation.
- `failed` — a transient or unknown provider failure; the task stays approved
  for the next tick. Three consecutive retryable failures set `stuck: true`.
- `cancelled` — an authorized post-approval cancellation reached Jira.

#### Failure classes and retries

The writer inspects every response for `isError`, `operations_failed`, an
`error` key, a failure `message`, an unstructured list where a structured result
was expected, and a read-back mismatch. The class decides the behaviour:

| Class | Behaviour |
|---|---|
| `permission` (401/403, forbidden, insufficient scope, missing credential) | Stop the endpoint for the run, `gated: permission`, report the requester, the management channel, and the agent-failures note, then probe at the next tick. The report cools down for 24h until the state changes. A permission fix resumes without a new consent. |
| `transient` (timeout, 5xx, 429, reset) | Retry once in-run, then `failed`; the next tick increments `attempts`. |
| `validation` (400, JQL, field/screen rejection) | `blocked`; content goes to `needs_refinement`, configuration goes to the admins. Never retried automatically. |
| `not_found` (404 update target) | `blocked: update_target_missing`; never create a replacement and never reopen a Done issue. |
| `conflict` (multiple markers, wrong sprint, hard collision, project mismatch) | No write; escalate to the admins. |
| `partial` (`operations_failed`, `error` with `isError: false`, attach/vault/overview/verification failure) | Retry only the missing part. |
| `unknown` | Treat as `transient` once, then `failed`; it counts toward `write_stuck`. |

`attempts` resets on success. Three consecutive retryable failures set
`write_stuck` and notify the admins **once**; the task keeps retrying and is
never auto-cancelled. Permission, validation, not-found, and conflict do not
count as stuck.

Each result carries `deliverables` (`jira`, `attach`, `draft`, `overview`, `git`)
and `notifications` (recipient, channel, kind, deliverables, text) for the
manager and assignee. Repeated retries of the same class are deduplicated; a
permission failure also writes the agent-failures note. **Never post these to the
team channel.**

`task-approval/helper.py tasks show` returns the same state without writing,
plus the accepted review batches. Use it to answer "what happened to this task?".

Never reveal a task title, description, or developer note from an audit or
metric payload; the writer records enum-only details for exactly that reason.

### Step 3 — stop

Do not post a team-channel summary, do not DM a developer with blame, and do
not edit the Draft or Jira by hand. The next scheduled run picks up every
approved task that still needs a write, adopts an existing marker instead of
duplicating, and retries a partial attach.
