# Commands

Helper: `python3 /workspace/vault/00_Agent_System/skills/task-approval/helper.py`

Always pass `--vault /workspace/vault` unless the container provides
`VAULT_PATH`. Read the one JSON envelope on stdout; logs stay on stderr. Every
`<admin>` below is `admin whoami.data.sender`, never a name recalled from the
conversation.

| Intent | Command |
|---|---|
| Confirm who is speaking | `admin whoami` |
| Read the feature switch and where it came from | `feature show --vault /workspace/vault` |
| Read which path owns one sprint | `feature guard --sprint "<Sprint name or number>" --vault /workspace/vault` |
| Change the feature switch (admin, audited) | `feature mode --mode <off\|dry_run\|live> --actor <admin> [--cutover-sprint-number <N>] [--reason "<why>"] [--dry-run]` |
| Read one task's dedup state and history | `dedup show --sprint "<Sprint name>" --developer <developer> --task-id <id> --actor <admin>` |
| Decide an escalated or candidate task | `dedup decide --sprint "<Sprint name>" --admin <admin> --task-id <id> --choice <new\|update\|cancel> [--key <KEY>] [--override] [--rationale "<why>"]` |
| Send the primary or a supplemental manager report | `review open --sprint "<Sprint name>" --actor <admin> [--developer <dev>] [--now <ISO>] [--send\|--no-send] [--dry-run]` |
| Open one developer's ad-hoc (mid-sprint) review | `review open --kind adhoc --sprint "<Sprint name>" --developer <dev> --actor <admin> [--now <ISO>] [--send\|--no-send]` |
| Accept one developer's batch | `review accept --sprint "<Sprint name>" --admin <admin> --developer <dev> [--now <ISO>] [--base-revision <n>]` |
| Accept every open batch | `review accept-all --sprint "<Sprint name>" --admin <admin>` |
| Edit one task's content in the open batch | `review edit --sprint "<Sprint name>" --admin <admin> --task-id <id> --field <title\|cause\|proposed_solution\|acceptance_criteria\|hours_needed> --value "<new>"` |
| Send a whole batch back for refinement | `review send-back --sprint "<Sprint name>" --admin <admin> --developer <dev> --note "<what to fix>"` |
| Withdraw one task from the open batch | `review cancel-task --sprint "<Sprint name>" --admin <admin> --task-id <id> --reason "<why>"` |
| Edit a written task after approval | `tasks post-approve --sprint "<Sprint name>" --admin <admin> --task-id <id> --field <title\|cause\|proposed_solution\|acceptance_criteria\|hours_needed> --value "<new>"` |
| Cancel a written task after approval | `tasks cancel --sprint "<Sprint name>" --admin <admin> --task-id <id> --reason "<why>"` |
| Read the review record | `review show --sprint "<Sprint name>" [--developer <dev>]` |
| Read batch/exception counts | `review status --sprint "<Sprint name>"` |
| Exempt a developer with a reason | `review exempt --sprint "<Sprint name>" --admin <admin> --developer <dev> --reason "<why>"` |
| Expire undecided batches at close (scheduler) | `review expire --sprint "<Sprint name>" [--now <ISO>] [--dry-run]` |
| Override a missed peer deadline | `request override --sprint "<Sprint name>" --admin <admin> --request-id <creator-Rn> --reason "<why>" [--base-revision <n>] [--dry-run]` |
| Uphold a contested decline | `request uphold --sprint "<Sprint name>" --admin <admin> --request-id <creator-Rn> --reason "<why>" [--dry-run]` |
| Assign work directly to a developer | `task assign --sprint "<Sprint name>" --admin <admin> --assignee <dev> --title "<title>" --cause "<why>" --proposed-solution "<how>" --criterion "<one criterion>" [--criterion "..."] --hours <n> [--now <ISO>] [--dry-run]` |
| Extend a missed peer deadline once | `request extend --sprint "<Sprint name>" --admin <admin> --request-id <creator-Rn> [--dry-run]` |
| Cancel an escalated peer request | `request cancel --sprint "<Sprint name>" --admin <admin> --request-id <creator-Rn> --reason "<why>" [--dry-run]` |
| Open the closing sprint's carry-over review | `carry open --sprint "<Sprint name>" [--now <ISO>] [--send\|--no-send]` |
| Supply a proposal for an absent developer | `carry propose --sprint "<Sprint name>" --admin <admin> --developer <dev> --task-id <id> --kind <valid\|reduced\|extend\|blocked\|scope_changed> [--hours <n>] [--note "<reason>"]` |
| Read the carry-over review | `carry status --sprint "<Sprint name>" [--now <ISO>]` |
| Decide one task's carry-over estimate | `carry decide --sprint "<Sprint name>" --admin <admin> --task-id <id> --decision <approve\|modify\|reject\|cancel> [--hours <n>] [--reason "<why>"] [--base-revision <proposal_version>]` |
| Apply approved estimates to Jira | `carry apply --sprint "<Sprint name>" --actor <admin> [--task-id <id>] [--now <ISO>] [--dry-run]` |
| Import carried tasks into the successor | `carry import --sprint "<Sprint name>" [--successor <name-or-number>] [--actor <admin>] [--now <ISO>] [--dry-run]` |
| Read one developer's metrics (admin) | `metrics show --user <username> --actor <admin> [--sprint "<Sprint name>" \| --last <n>] [--json]` |
| Read one developer's metrics (admin, alias) | `metrics user --user <username> --actor <admin> [--sprint "<Sprint name>" \| --last <n>] [--json]` |
| Read one sprint's team counters (admin) | `metrics sprint --actor <admin> [--sprint "<Sprint name>"]` |
| Read team totals and developer rows (admin) | `metrics team --actor <admin> [--sprint "<Sprint name>"]` |
| Render the daily process-metrics section (admin) | `metrics daily --actor <admin> [--sprint "<Sprint name>"] [--now <ISO>]` |
| List open fault proposals (admin) | `faults pending --actor <admin> [--now <ISO>]` |
| Record or dismiss a fault proposal (admin) | `faults decide --proposal <id> --decision <record\|dismiss> --actor <admin> [--severity <low\|medium\|high>] [--reason-code <code>] [--now <ISO>] [--dry-run]` |
| Correct or retract a recorded fault (admin) | `faults correct --proposal <id> --actor <admin> [--severity <low\|medium\|high> \| --retract] [--reason-code <code>] [--now <ISO>] [--dry-run]` |
| Read every task's write state (admin) | `tasks show --sprint "<Sprint name>" --actor <admin>` |
| Prune old metrics events (admin or scheduler) | `metrics prune --actor <scheduler\|admin> [--apply] [--now <ISO>]` |
