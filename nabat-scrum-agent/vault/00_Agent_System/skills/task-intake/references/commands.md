# Commands

Helper: `python3 /workspace/vault/00_Agent_System/skills/task-intake/helper.py`

Always pass `--vault /workspace/vault` unless the container provides
`VAULT_PATH`; the helper falls back to it. Read the one JSON envelope on stdout;
logs are on stderr. Every `<sender>` below is `whoami.data.sender` from Step 0,
never a name recalled from the conversation or copied from configuration.

`<date>` accepts Gregorian ISO (`2026-12-06`), slashed Gregorian
(`2026/12/06`), Jalali numeric (`1405/09/15`), or a month-name date (`۱۵ آذر`,
`۱۵ آذر ۱۴۰۵`). A year-less month name resolves inside the sprint window; the
helper stores ISO and renders the Jalali parenthetical. A two-digit year is
refused with one clarifying question.

| Intent | Command |
|---|---|
| Confirm who is speaking | `whoami` |
| Start or open my Draft | `draft init --sprint "<Sprint name>" --actor <sender>` |
| Open an unregistered sprint | add `--provisional` (only when the sender confirms no registry sprint fits) |
| Admin opens another's Draft | add `--developer <username>` (admin only) |
| Show my Draft and its state | `draft show --sprint "<Sprint name>" --actor <sender>` |
| Check my Draft is valid | `draft validate --sprint "<Sprint name>" --actor <sender>` |
| Add a task | `task add --sprint "<Sprint name>" --developer <sender> [--title "<t>"] [--cause "<c>"] [--proposed-solution "<s>"] [--criterion "<c>"]… [--hours <n>] --actor <sender>` |
| Add mid-sprint (ad-hoc) work | `adhoc request --sprint "<Sprint name>" --developer <sender> --title "<t>" --cause "<c>" --proposed-solution "<s>" --criterion "<c>"… --hours <n> --actor <sender> [--now <ISO>] [--send\|--no-send]` |
| List my tasks and what is missing | `task list --sprint "<Sprint name>" --developer <sender> --actor <sender>` |
| Show the open question | `pending show --sprint "<Sprint name>" --developer <sender> --actor <sender>` |
| Answer the open question | `pending answer --sprint "<Sprint name>" --developer <sender> --value "<answer>" [--confirm] [--task-id <id>] --actor <sender>` |
| Edit one field before review | `task edit --sprint "<Sprint name>" --developer <sender> --task-id <id> --field <field> --value "<value>" --actor <sender>` |
| Cancel a task before review | `task cancel --sprint "<Sprint name>" --developer <sender> --task-id <id> --reason "<why>" --actor <sender>` |
| Confirm a manager-seeded task | `task confirm --sprint "<Sprint name>" --developer <sender> --task-id <id> --actor <sender>` |
| Request a change to a manager-seeded task | `task request-change --sprint "<Sprint name>" --developer <sender> --task-id <id> --note "<what should change>" --actor <sender>` |
| Decline a manager-assigned task | `task decline --sprint "<Sprint name>" --developer <sender> --task-id <id> --reason "<why>" --actor <sender>` |
| Check one task for duplicates | `dedup search --sprint "<Sprint name>" --developer <sender> --task-id <id> --actor <sender>` |
| Record new/update/cancel | `dedup resolve --sprint "<Sprint name>" --developer <sender> --task-id <id> --choice <new\|update\|cancel> [--key <KEY-or-task-id>] [--rationale "<why>"] --actor <sender>` |
| Ask a manager to decide | `dedup escalate --sprint "<Sprint name>" --developer <sender> --task-id <id> [--reason "<why>"] --actor <sender>` |
| Read dedup state and history | `dedup show --sprint "<Sprint name>" --developer <sender> --task-id <id> --actor <sender>` |
| Request a change to a seeded task | `task request-change --sprint "<Sprint name>" --developer <sender> --task-id <id> --note "<what to change>" --actor <sender>` |
| Ingest a template chunk (admin) | `template ingest --sprint "<Sprint name>" --admin <sender> --chunk "<chunk>"` |
| Read the template buffer | `template status --sprint "<Sprint name>"` |
| Discard a collecting buffer (admin) | `template reset --sprint "<Sprint name>" --admin <sender>` |
| Submit readiness | `submit --sprint "<Sprint name>" --developer <sender> --actor <sender>` |
| Compute my capacity | `capacity compute --sprint "<Sprint name>" --developer <sender> --actor <sender>` |
| Declare a day off | `capacity declare --sprint "<Sprint name>" --developer <sender> --date <date> [--hours 4.5\|نیم روز] [--kind full\|partial] --actor <sender>` — a day form converts at the capacity day, so نیم روز leave is 4.5h |
| Remove a day off | `capacity remove --sprint "<Sprint name>" --developer <sender> --date <date> --actor <sender>` |
| Declare a team off day (admin) | `capacity holiday add --sprint "<Sprint name>" --actor <admin> --date <date> --hours <9\|4.5\|نیم روز> --reason "<why>" [--today <date>]` — today or later inside the sprint; a day form converts at the capacity day |
| Show my plan version and review gate | `plan show --sprint "<Sprint name>" --developer <sender> --actor <sender>` |
| Check whether review can open | `plan check --sprint "<Sprint name>" --developer <sender> --actor <sender>` |
| Consent to overload | `consent overload --sprint "<Sprint name>" --developer <sender> [--note "<why>"] --actor <sender>` |
| Propose work to a peer | `request create --sprint "<Sprint name>" --developer <sender> --target <username> --title "<t>" --cause "<c>" --proposed-solution "<s>" --criterion "<c>"… --hours <n> [--dedup new\|cancel] --actor <sender>` |
| Accept a peer request | `request accept --sprint "<Sprint name>" --request-id <creator-Rn> --actor <sender>` |
| Counter a peer request once | `request counter --sprint "<Sprint name>" --request-id <id> [--hours <n>] [--scope-note "<note>"] --actor <sender>` |
| Accept the counter | `request accept-counter --sprint "<Sprint name>" --request-id <id> --actor <sender>` |
| Decline a peer request | `request decline --sprint "<Sprint name>" --request-id <id> --reason-code capacity\|conflict\|skills\|scope_unclear\|other [--note "<private note>"] --actor <sender>` |
| Contest a decline (creator or admin) | `request contest --sprint "<Sprint name>" --request-id <id> --reason "<why>" --actor <sender>` |
| Ask the creator a question | `request question --sprint "<Sprint name>" --request-id <id> --question "<text>" --actor <sender>` |
| Withdraw my request | `request withdraw --sprint "<Sprint name>" --request-id <id> [--reason "<why>"] --actor <sender>` |
| Read one request | `request status --sprint "<Sprint name>" --request-id <id> --actor <sender>` |
| Answer a carry-over DM | `carry collect --sprint "<Sprint name>" --developer <sender> --reply "<text>" [--confirm] --actor <sender>` |
| Read my own process record | `my metrics --actor <sender> [--last 3] [--json]` |

`draft init` is idempotent: an existing Draft is returned unchanged with
`created: false`. `task add` also creates the Draft when capture starts first.
Never delete or rewrite a Draft to "start over".
