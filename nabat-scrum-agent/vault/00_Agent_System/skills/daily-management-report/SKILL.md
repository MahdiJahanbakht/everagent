---
name: daily-management-report
description: Generate a concise 48-hour management report combining Jira movement, GitLab deliveries, blockers/risks, and developer DM clarifications. Includes Mermaid diagrams. Archive in vault and publish to Mattermost.
trigger: scheduled
schedule: config            # nabat.schedules.daily-report
---

# Daily Management Report

You are executing the **daily-management-report** skill. This runs automatically at 12:00 daily via the Hermes scheduler. It produces a factual, concise management report that prioritizes verified developer context over raw metrics.

## Core Principles

1. **Developer words beat silence.** If a developer explained a stall in a DM, quote or paraphrase their explanation — don't just report "stalled for 30h."
2. **No blame, no judgment.** Present facts and context, not evaluations of individuals.
3. **Actionable blockers.** Every blocker in the report must include a recommended next step.
4. **Visual clarity.** Include Mermaid diagrams for sprint status and blocker dependencies.

## Language and dates

The report is Persian (`docs/agents/language.md`). Render every date as the
Gregorian ISO date followed by the Jalali date in parentheses with Persian
digits — `2026-12-08 (۱۷ آذر)` — and keep identifiers, MR numbers, status
values and command names in their original Latin form.

## Procedure

### Step 1 — Gather Data

Collect data from four sources:

#### 1a. Jira Sprint Status
Use `getActiveSprintTasks` and `getSprintBoard` MCP tools to get:
- Task count by status (To Do, In Progress, In Review, Done)
- Tasks that changed status in the last 48 hours
- Tasks assigned but not started
- Sprint goal and progress percentage

#### 1b. GitLab Activity (Last 48h)
Use `glab` CLI:
```bash
# Merged MRs in last 48h
glab mr list --state merged --updated-after "<48h_ago>"

# Open MRs and their review status
glab mr list --state opened

# Recent pipeline results (optional — enrich if available)
glab ci list --status failed 2>/dev/null || true
```

#### 1c. Developer Clarifications
Read the active sprint's `01_Daily_Clarifications.md`. Look for:
- DM replies from the last 48 hours (entries marked with 💬)
- Blocker explanations developers provided
- Status updates from developers

#### 1d. Previous Report
Read the last report in `02_Daily_Reports/` (if it exists) to identify:
- Previously reported blockers — have they been resolved?
- Trends: are the same issues recurring?

#### 1e. Agent-Side Operational Failures
Read any notes in `02_Daily_Reports/agent-failures/` from the last 48 hours. These record permission or integration failures that left the agent's own work partially complete (for example, a sprint in the vault but not on the Jira board). Include unresolved items in the report so management sees them even if the immediate alert was missed.

#### 1f. Fault Proposals (12:00, no new cron)
This run is also the **only** fault-detection trigger. Do not wait for a separate job and do not add one.

1. Refresh the private logs first: `metrics sync --actor scheduler --sprint "<Sprint name>"`.
2. Run `faults propose --sprint "<Sprint name>" --actor scheduler --now <ISO>`. It detects the three repeated patterns, appends evidence-only proposals to the manager-only ledger, expires stale proposals, and DMs every admin except the subject. Relay one line: how many proposals were created or expired. Never reveal a proposal, a subject, a type, or an evidence id in the report body or a team channel.
3. Continue the report even when `faults propose` reports a warning: a failed DM leaves the proposal in the ledger, so tell an admin to read `faults pending`; do not resend by hand. Do not invent a proposal, decide one, or record a fault here.

#### 1g. Mid-sprint proposals
Run `review status --sprint "<Sprint name>"`. Its `data.proposals` lists every
undecided mid-sprint proposal: developer, review id, task ids, hours, waiting
since, working days waited, `escalated`, and the sprint close date. Carry one
line per proposal into the report (see "Undecided proposals" below). Do not
decide one, remind an admin by hand, or claim a delivery; the 09:00/17:00 DMs
are the sweep's job.

Its `data.unsent_notices` lists every decision DM the sweep still has not
delivered: recipient, action, review id, state, due time, attempts, last error.
Carry each one into Agent Operational Blockers (below). Do not resend it by hand
and do not claim the developer was told.

### Step 2 — Build the Report

Use the template from `99_Templates/daily-management-report-template.md` and fill it in:

#### Sprint Status Overview (Mermaid Pie Chart)

Generate a Mermaid pie chart with actual task counts:
```mermaid
pie title Task Status Distribution
    "Done" : <actual_count>
    "In Review" : <actual_count>
    "In Progress" : <actual_count>
    "To Do" : <actual_count>
```

#### Key Deliveries
List tasks completed (moved to Done) or MRs merged in the last 48h. Include:
- Jira key + title
- Assignee
- GitLab MR link (if applicable)

#### Active Work
List tasks currently In Progress or In Review. Include:
- Hours in current status
- Any developer clarification (marked with 💬)
- Risk signals (approaching stall threshold)

#### Blockers & Risks

If blockers exist, include a Mermaid dependency graph:
```mermaid
graph LR
    A["PROJ-XX: Blocked Task"] -->|blocked by| B["PROJ-YY: Dependency"]
    B -->|waiting on| C["External: API Team"]
```

For each blocker, provide:
- What is blocked
- What is blocking it
- What has been tried (from developer DM context)
- **Recommended action** (escalate to X, reassign, descope, etc.)

#### Agent Operational Blockers

List any unresolved permission or integration failure that leaves the agent's own work partially complete — for example, a sprint registered in the vault but missing from the Jira board, or a decision notice that `review status` reports in `unsent_notices`. For each item, state:
- What is out of sync (name the sprint, issue, board, file, or the developer waiting on a decision notice)
- The verbatim error and the likely cause
- The concrete fix an admin must apply
- Whether a retry is pending and when

Write "None" when there is nothing outstanding. Do not bury a permission failure inside a generic "tooling issue" line.

#### MR Review Status
List MRs waiting for review, sorted by wait time (longest first). Flag any exceeding the `mr_review_wait_hours` threshold.

#### Developer Clarifications
Synthesize DM replies from the last 48 hours. This section is the **most important** — it provides management with verified context, not guesses. Format:
- **[Developer Name]** on **PROJ-XX**: "[paraphrased or quoted developer input]"

#### Process Metrics (management)

Run `metrics daily --actor <admin> --sprint "<Sprint name>"` and paste its
`data.section` into the report. It carries the team totals, the 48-hour
movement, the full per-developer table ordered by username (planned, done,
committed hours, delivered hours, merged MRs), the crossed signals, and any
self-consent or refusal count. The table is deliberately unranked and has no
delta or "who improved" line: do not add one. Keep identifiers and vault
references out of any channel copy.

Fault proposals are **admin-only and DM-only**. Do not paste `faults pending`
into the report, the management channel, or a team channel. The 12:00 detection
step DMs admins directly; the report may say only that detection ran.

#### Undecided proposals

From `review status` (step 1g), one line per undecided mid-sprint proposal:

- `<developer>` — `<review-id>` — `<task ids>` — `<hours>` ساعت — waiting since
  `<date>` (`working_days` روز کاری).
- Mark a proposal `escalated` when `data.proposals` reports `escalated` true —
  one full working day has passed with no decision. Say it in Persian as
  «بیش از یک روز کاری بدون تصمیم».
  That is an exception line, not a warning about the person.
- State that sprint close is the only deadline and name the close date. Never
  invent a decision deadline and never say a proposal was approved, written, or
  carried unless the record shows it.
- If no proposal is undecided, write «None».

#### Town-square totals

After the management report, run `metrics digest --actor scheduler`. The helper
renders and posts the team digest — sprint identity, day-of-sprint,
committed-versus-done totals, remaining hours, and added/carried counts — to
the team channel from a fixed template. Never write or paraphrase that post:
the model chooses no words in town-square. A skipped digest (non-working day,
nothing happened, below three active developers) needs no message. A
`TEAM_CHANNEL_UNAVAILABLE` is an operator failure: the helper has already
ledgered it and DMed the admins with the channel and the fix; report it under
Agent Operational Blockers and do not re-post it anywhere.

#### Summary
Write a 2-3 sentence executive summary:
- What's on track
- What needs attention
- Any recommended management action

### Step 3 — Archive in Vault

Save the report to `02_Daily_Reports/YYYY-MM-DD_Daily_Report.md`.

### Step 4 — Git Commit & Push

1. `git add 02_Daily_Reports/YYYY-MM-DD_Daily_Report.md`
2. `git commit -m "گزارش روزانه: YYYY-MM-DD"`
3. `git push` (with rebase-retry on conflict)

### Step 5 — Publish to Mattermost

Post the full report to the **management channel** (`config.yaml → gateway.mattermost.listen_channels → management channel`). Never post the report, the per-developer table, or a metric to a team channel; the 12:00 team digest is the helper's separate, totals-only post.

Post via Hermes's built-in Mattermost channel messaging. Mattermost supports Mermaid rendering — include the diagrams directly.

If the report is too long for a single Mattermost message (>16KB), split into:
1. **Summary + pie chart + blockers** (always in the first message)
2. **Detailed tables** (as a threaded reply)

### Step 6 — Trend Detection (Optional Enhancement)

If previous reports exist, note trends:
- "This is the 3rd consecutive day PROJ-42 has been flagged as stalled"
- "MR review wait times have increased from avg 12h to 36h this sprint"

Add trend observations to the Summary section.

## Error Handling

- If Jira MCP is unavailable, produce a partial report from GitLab + vault data only. Note the gap prominently.
- If GitLab is unavailable, produce from Jira + vault data only.
- If both are unavailable, produce a report from vault data (clarifications, previous reports) and alert admin.
- If an integration is unavailable because of a permission or credential denial, state the denied call, the likely fix, and the retry state, and include it under **Agent Operational Blockers**; do not label it a generic outage.
- Always produce and archive a report, even if partial — a gap in the report history is worse than a thin report.
