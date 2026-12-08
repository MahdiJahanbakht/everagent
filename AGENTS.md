## Agent skills

### Issue tracker

Issues are tracked as GitHub Issues in `MahdiJahanbakht/everagent` via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default triage labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (`GLOSSARY.md` and `docs/adr/` at the repo root). See `docs/agents/domain.md`.

### Deployment sync

The image, the running container, and the GitLab vault match the committed repo state after every change. Apply when editing `nabat-scrum-agent/`, its `vault/`, or when building, recreating, or verifying the container. See `docs/agents/deployment-sync.md`.

### Language

The team is spoken to, and its docs, tasks and reports are written, in Persian. Agent-owned files, skills, code and engineering docs stay English. Stored dates are Gregorian ISO; people see the Jalali date in parentheses and may enter Jalali dates. See `docs/agents/language.md` for the exact boundary, the software-jargon rule, and the date rules.
