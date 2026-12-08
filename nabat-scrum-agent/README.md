# Nabat-Scrum-Agent

Autonomous AI Scrum Master agent — a servant-leader, facilitator, and process guardian for engineering teams.

## Quick Start

```bash
# 1. Configure
cp .env.example .env              # fill in real values
mkdir -p certs
cp /path/to/company-ca.crt certs/ # your corporate CA

# 2. Edit team mapping
vim vault/00_Agent_System/team-mapping.yaml

# 3. Build & run
docker compose up -d

# 4. Verify
docker compose exec nabat-scrum-agent /app/verify.sh
```

See [VERIFICATION.md](VERIFICATION.md) for the full verification checklist.

## Troubleshooting

### `docker compose build` fails downloading `glab` (HTTP 403)

If the build stops at the `glab` download step with a `403`, the build host is being blocked from `gitlab.com` (for example, by a country/IP block). Keep the Dockerfile's apt layer unchanged: the base image already includes OS `tzdata`, and adding it again changes an earlier layer, invalidating the cached `glab` layer and forcing the blocked download. `tzdata` remains in `requirements.txt` so Python's `zoneinfo` can still resolve zones such as `Asia/Tehran`.

## Architecture

```
nabat-scrum-agent/
├── Dockerfile                    # Container image with glab, git, CA trust
├── entrypoint.sh                 # Startup: CA, git auth, vault clone, hermes
├── docker-compose.yml            # PoC orchestration
├── config.yaml                   # Hermes: LLM, MCP, documentation-only RBAC notes, cron
├── .env.example                  # Required environment variables
├── verify.sh                     # Automated smoke tests
├── VERIFICATION.md               # Manual verification checklist
├── certs/                        # Corporate CA certificate
│   └── company-ca.crt
└── vault/                        # Obsidian vault (Git-backed)
    ├── 00_Agent_System/
    │   ├── SOUL.md               # Agent persona & guardrails
    │   ├── team-mapping.yaml     # Cross-platform identity map
    │   ├── backlog.md            # Agent improvement backlog
    │   ├── capabilities.md       # Active skill registry
    │   └── skills/
    │       ├── sprint-kickoff/
    │       ├── sprint-lifecycle/
    │       ├── task-intake/
    │       ├── task-approval/
    │       ├── task-scheduler/
    │       ├── tasklib/          # shared task helper runtime
    │       ├── check-sprint-status/
    │       ├── nightly-audit-and-ping/
    │       ├── daily-management-report/
    │       └── agent-backlog-groomer/
    ├── 01_Sprints/               # Per-sprint data + sprint registry
    ├── 02_Daily_Reports/         # Archived reports
    └── 99_Templates/             # Input templates
```

## Runtime Security

- Hermes runs as the unprivileged `hermes` user (UID 1000). The entrypoint starts as root only long enough to trust the runtime CA and repair named-volume ownership, then drops privileges with `setpriv`.
- `/home/hermes/.hermes` is backed by the `hermes-home` named volume, so sessions, memory, skills, cron jobs, and auth survive container recreation.
- `vault-data`, `scope-state`, and `hermes-home` are chowned to `hermes:hermes` on startup.
- On upgrade from the previous root-based layout, back up `/root/.hermes` **before** recreating the container. That path was ephemeral in the container filesystem; the new `hermes-home` volume starts fresh and does not import it automatically. The vault and scope-state volumes are unchanged.

Verify the posture:

```bash
docker exec nabat-scrum-agent grep '^Uid' /proc/1/status        # 1000
docker exec nabat-scrum-agent grep ' /home/hermes/.hermes ' /proc/mounts
docker exec nabat-scrum-agent cat /home/hermes/.hermes/logs/errors.log
```

## Skills

| Skill | Trigger | Schedule | Description |
|-------|---------|----------|-------------|
| sprint-kickoff | Admin command | Manual | Register metadata, scaffold vault, post neutral "planning opened" (no Scrum task writes) |
| task-intake | All users | Manual | Draft intake, dedup, capacity, submit, peer/ad-hoc/carry, private `my metrics` |
| task-approval | Admin command | Manual | Review decisions, manager-assigned work, escalation, carry, post-approval edits |
| task-scheduler | Cron | 09:00, 12:00, 17:00 | One global reminder sweep and metrics replay; private DMs only |
| sprint-lifecycle | Admin command + cron | 00:05 daily | Create/start/end/update Scrum/Kanban sprints; auto transition + 14-day rollover |
| check-sprint-status | All users | Manual | Read-only sprint list/status |
| nightly-audit-and-ping | Cron | 20:00 daily | Jira ↔ GitLab audit, polite developer DMs |
| daily-management-report | Cron | 12:00 daily | 48h report with Mermaid diagrams |
| agent-backlog-groomer | Admin command | Manual | Capture/refine/stage improvements |

## Integrations

- **LiteLLM** — OpenAI-compatible LLM proxy (qwen-chat)
- **Jira** — MCP server (task management)
- **GitLab** — glab CLI (code activity, MRs)
- **Mattermost** — Built-in Hermes connection (inbound + outbound)
- **Obsidian Vault** — Git-backed shared source of truth
