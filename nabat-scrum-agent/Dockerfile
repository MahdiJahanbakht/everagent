# =============================================================================
# Nabat-Scrum-Agent — Dockerized Hermes Agent
# =============================================================================
# Builds an image with:
#   - Hermes agent runtime (Python)
#   - glab CLI for GitLab integration
#   - Corporate CA certificate trust (baked + overridable)
#   - Git configured for non-interactive HTTPS auth
# =============================================================================

ARG BASE_IMAGE=docker.arvancloud.ir/library/python:3.11-slim
FROM ${BASE_IMAGE} AS base

# ── Build arguments ──────────────────────────────────────────────────────────
ARG GLAB_VERSION=1.46.1

# ── System dependencies ──────────────────────────────────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
        git \
        curl \
        ca-certificates \
        jq \
    && rm -rf /var/lib/apt/lists/*

# ── Corporate CA certificate (baked-in default) ─────────────────────────────
# Override at runtime by mounting a different cert to the same path.
COPY certs/company-ca.crt /usr/local/share/ca-certificates/company-ca.crt
RUN update-ca-certificates

# ── glab CLI ─────────────────────────────────────────────────────────────────
RUN ARCH=$(dpkg --print-architecture | sed 's/amd64/x86_64/') && \
    curl -fsSL "https://gitlab.com/gitlab-org/cli/-/releases/v${GLAB_VERSION}/downloads/glab_${GLAB_VERSION}_Linux_${ARCH}.tar.gz" \
    | tar -xz -C /tmp && \
    install -m 755 "$(find /tmp -name glab -type f | head -n1)" /usr/local/bin/glab && \
    rm -rf /tmp/*

# ── Unprivileged runtime user ────────────────────────────────────────────────
# Placed after glab so the cached glab download layer stays valid. The
# entrypoint starts as root only long enough to trust the runtime CA and
# repair volume ownership, then drops to this user with setpriv (util-linux,
# already present in the base image) before running Hermes.
RUN groupadd --gid 1000 hermes \
    && useradd --uid 1000 --gid 1000 --create-home \
        --home-dir /home/hermes --shell /bin/bash hermes \
    && mkdir -p /home/hermes/.hermes \
    && chown -R hermes:hermes /home/hermes

# ── Python dependencies ─────────────────────────────────────────────────────
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# ── Application layout ──────────────────────────────────────────────────────
WORKDIR /workspace
COPY config.yaml /app/config.yaml
COPY entrypoint.sh /app/entrypoint.sh
COPY verify.sh /app/verify.sh
COPY sync_keycloak_team.py /app/sync_keycloak_team.py
COPY sync_mattermost_team.py /app/sync_mattermost_team.py
COPY mattermost_scope.py /app/mattermost_scope.py
RUN chmod +x /app/entrypoint.sh /app/verify.sh /app/sync_keycloak_team.py /app/sync_mattermost_team.py \
    && mkdir -p /var/lib/nabat-scope /home/hermes/.hermes \
    && chown -R hermes:hermes /var/lib/nabat-scope /home/hermes

# ── Mattermost scope guard (inbound/outbound/allowlist enforcement) ─────────
# Hermes has no outbound allowlist and no runtime allowlist management, so the
# guard module is appended to the Mattermost adapter at build time. Rebuilds
# re-apply it; the marker keeps the append idempotent.
RUN python3 -c "\
from pathlib import Path; \
adapter = Path('/usr/local/lib/python3.11/site-packages/plugins/platforms/mattermost/adapter.py'); \
src = adapter.read_text(); \
marker = '# ===== NABAT SCOPE GUARD (appended at build) ====='; \
src = src if marker in src else src.rstrip() + '\n\n' + marker + '\n' + Path('/app/mattermost_scope.py').read_text(); \
adapter.write_text(src)"

# ── Initial vault scaffold (used for auto-scaffolding new/empty vault repos) ─
COPY --chown=hermes:hermes vault/ /app/vault-scaffold/
COPY --chown=hermes:hermes vault/ /workspace/vault/

# ── Helper unit suite (offline build gate) ──────────────────────────────────
# Runs against the vault copy above, before the entrypoint is installed. The
# suite uses temp vaults and fake data: no network, tokens, or Jira. Both
# discover targets and the strict artifact check must pass; a broken contract
# or a command without its owner fails the image build.
RUN cd /workspace/vault/00_Agent_System/skills/tasklib \
    && python3 -m unittest discover -s . -p 'test_*.py' \
    && cd ../sprint-lifecycle \
    && python3 -m unittest discover -s . -p 'test_*.py' \
    && cd ../tasklib \
    && python3 cli.py templates verify --all --strict --vault /workspace/vault

# ── Runtime configuration ────────────────────────────────────────────────────
ENV REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    GIT_SSL_CAINFO=/etc/ssl/certs/ca-certificates.crt \
    PYTHONUNBUFFERED=1 \
    HOME=/home/hermes \
    HERMES_HOME=/home/hermes/.hermes \
    MATTERMOST_ALLOW_ALL_USERS=false \
    NABAT_SCOPE_STATE_PATH=/var/lib/nabat-scope/mattermost_scope.json

ENTRYPOINT ["/app/entrypoint.sh"]
