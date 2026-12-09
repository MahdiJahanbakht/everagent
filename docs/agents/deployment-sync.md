# Deployment sync

After every change, the image, the running container, and the GitLab vault match
the committed repo state. Two repos are involved: this code repo (`everagent`)
and the vault (`nabat/nabat-knowledge`).

## What "in sync" means

- `everagent` `main` contains the change and matches `origin/main`.
- The image was built from the committed files. A change to anything the
  Dockerfile copies needs a rebuild: `Dockerfile`, `entrypoint.sh`, `verify.sh`,
  `run_offline_gate.sh`, `config.yaml`, `requirements.txt`,
  `mattermost_scope.py`, `sync_keycloak_team.py`, `certs/`, `vault/`.
- The running container was recreated from that image.
- `nabat/nabat-knowledge` `main` contains the vault content under
  `nabat-scrum-agent/vault/`, and the live vault is clean at `origin/main`.

Runtime-only vault files stay out of this mirror: `01_Sprints/sprint-registry.yaml`
(sprint state), `01_Sprints/.task-feature.yaml` (the admin-written feature
switch, intentionally uncommitted per D16), `01_Sprints/.scheduler-state.yaml`
(tick bookkeeping), `01_Sprints/<sprint>/drafts/` (per-user Drafts), every
`.locks/` directory (`01_Sprints/.locks/`,
`01_Sprints/<sprint>/planning/.locks/`, `02_Daily_Reports/team-metrics/.locks/`)
together with the `*.lock` files written beside a locked record, and
`02_Daily_Reports/` (generated reports) and `__pycache__/`. Do not restore
the feature switch with `git checkout`: it is not tracked, so re-run
`task feature mode` (or restore a backup) instead. See
`docs/runbooks/task-management-rollout.md` §7.

## Sync a change

1. Commit and push the code repo.

   ```bash
   git push origin main
   ```

   Done when `git status` shows `## main...origin/main` with no ahead/behind.

2. If vault content changed, push it, then mirror it back into the repo so the
   image scaffold stays identical. Run vault git as `hermes`, which keeps
   `/tmp/.git-credentials` owned by the agent (a root-run git rewrites it as
   `root:root` and the agent loses push access):

   ```bash
   docker exec -u hermes nabat-scrum-agent sh -lc \
     'cd /workspace/vault && git add -A && git commit -m "<message>" && git push origin main'
   ```

   Copy changed tracked files to `nabat-scrum-agent/vault/`. Done when
   `diff -r --exclude=.git --exclude=__pycache__ nabat-scrum-agent/vault <live vault>`
   reports only the runtime-only files above.

3. Rebuild and recreate.

   ```bash
   cd nabat-scrum-agent
   docker compose build
   docker compose up -d --force-recreate
   ```

   `docker compose build` stops at the `runtime` target: the 845-test suite is a
   `gate` stage that CI and `verify.sh` run, so it is not on the deploy path.
   Build it explicitly when you want the image-layout proof (a few seconds when
   everything else is warm, ~90s cold):

   ```bash
   docker build --target gate -t nabat-scrum-agent:gate .
   ```

   Done when `docker inspect` reports `healthy` and the image ID of the
   container equals the image tag.

4. Verify.

   ```bash
   docker compose exec -T nabat-scrum-agent /app/verify.sh
   ```

   Done when the suite reports `0 failed`. Its git section proves vault
   `HEAD == origin/main`, a clean vault worktree, and hermes-owned credentials.

## Gotchas

- Vault git commands run as `hermes`. If a root command does re-own the
  credentials, restore them with
  `docker exec nabat-scrum-agent chown hermes:hermes /tmp/.git-credentials`.
- Space out recreates: more than ~5 gateway starts in 120 seconds logs the
  respawn-storm backoff warnings in `errors.log`.
- The vault lives on a volume, so a rebuild alone does not change its content;
  push vault edits to GitLab and let the entrypoint pull them.
