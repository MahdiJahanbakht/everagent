## Agent skills

### Issue tracker

Issues are tracked as GitHub Issues in `MahdiJahanbakht/everagent` via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default triage labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (`GLOSSARY.md` and `docs/adr/` at the repo root). See `docs/agents/domain.md`.

### Deployment sync

The image, the running container, and the GitLab vault match the committed repo state after every change. Apply when editing `nabat-scrum-agent/`, its `vault/`, or when building, recreating, or verifying the container. See `docs/agents/deployment-sync.md`.
