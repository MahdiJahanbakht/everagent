# =============================================================================
# Nabat-Scrum-Agent — Dockerized Hermes Agent
# =============================================================================
# Builds an image with:
#   - Hermes agent runtime (Python)
#   - glab CLI for GitLab integration
#   - Corporate CA certificate trust (baked + overridable)
#   - Git configured for non-interactive HTTPS auth
#
# Stages:
#   base     system deps, CA trust, glab, unprivileged user, Python packages
#   runtime  the deployable image (`docker compose build` stops here)
#   gate     the offline suite, built on demand and never on a deploy path
# =============================================================================

ARG BASE_IMAGE=docker.arvancloud.ir/library/python:3.13-slim
FROM ${BASE_IMAGE} AS base

# ── Build arguments ──────────────────────────────────────────────────────────
# glab comes from Debian, not from its release page: gitlab.com is blocked from
# this network (Cloudflare 1009), which made a clean build impossible and left
# the old layer working only because it was cached. Empty means "whatever
# trixie ships"; set it to pin a rebuild.
ARG GLAB_APT_VERSION=
# The corporate Nexus proxies pypi.org. Pinning every package (requirements.txt)
# makes the resolver do no backtracking, so this is one index read per package.
ARG PYPI_INDEX_URL=https://nexus.armantechhub.ir/repository/pypi-org-proxy/simple/

# ── System dependencies ──────────────────────────────────────────────────────
# glab is a single self-contained package: no extra dependencies, and no
# download from a host the network blocks.
RUN apt-get update && apt-get install -y --no-install-recommends \
        git \
        curl \
        ca-certificates \
        jq \
        "glab${GLAB_APT_VERSION:+=$GLAB_APT_VERSION}" \
    && rm -rf /var/lib/apt/lists/*

# ── Corporate CA certificate (baked-in default) ─────────────────────────────
# Override at runtime by mounting a different cert to the same path.
COPY certs/company-ca.crt /usr/local/share/ca-certificates/company-ca.crt
RUN update-ca-certificates

# ── Unprivileged runtime user ────────────────────────────────────────────────
# The entrypoint starts as root only long enough to trust the runtime CA and
# repair volume ownership, then drops to this user with setpriv (util-linux,
# already present in the base image) before running Hermes.
RUN groupadd --gid 1000 hermes \
    && useradd --uid 1000 --gid 1000 --create-home \
        --home-dir /home/hermes --shell /bin/bash hermes \
    && mkdir -p /home/hermes/.hermes \
    && chown -R hermes:hermes /home/hermes

# ── Python dependencies ─────────────────────────────────────────────────────
# The wheel cache lives in a BuildKit cache mount, not in an image layer: it
# survives requirement changes without growing the image, so the ~40s install
# is paid once per real upgrade instead of once per build.
COPY requirements.txt /app/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --disable-pip-version-check \
        --index-url "${PYPI_INDEX_URL}" \
        -r /app/requirements.txt

# =============================================================================
# Runtime image — the artifact you deploy
# =============================================================================
FROM base AS runtime

# ── Application layout ──────────────────────────────────────────────────────
WORKDIR /workspace
COPY config.yaml /app/config.yaml
COPY entrypoint.sh /app/entrypoint.sh
COPY verify.sh /app/verify.sh
COPY run_offline_gate.sh /app/run_offline_gate.sh
COPY sync_keycloak_team.py /app/sync_keycloak_team.py
COPY sync_mattermost_team.py /app/sync_mattermost_team.py
COPY mattermost_scope.py /app/mattermost_scope.py
RUN chmod +x /app/entrypoint.sh /app/verify.sh /app/run_offline_gate.sh \
        /app/sync_keycloak_team.py /app/sync_mattermost_team.py \
    && mkdir -p /var/lib/nabat-scope /home/hermes/.hermes \
    && chown -R hermes:hermes /var/lib/nabat-scope /home/hermes

# ── Mattermost scope guard (inbound/outbound/allowlist enforcement) ─────────
# Hermes has no outbound allowlist and no runtime allowlist management, so the
# guard module is appended to the Mattermost adapter at build time. Rebuilds
# re-apply it; the marker keeps the append idempotent.
RUN python3 -c "\
import sysconfig; \
from pathlib import Path; \
adapter = Path(sysconfig.get_paths()['purelib']) / 'plugins/platforms/mattermost/adapter.py'; \
src = adapter.read_text(); \
marker = '# ===== NABAT SCOPE GUARD (appended at build) ====='; \
src = src if marker in src else src.rstrip() + '\n\n' + marker + '\n' + Path('/app/mattermost_scope.py').read_text(); \
adapter.write_text(src)"

# ── Initial vault scaffold (used for auto-scaffolding new/empty vault repos) ─
COPY --chown=hermes:hermes vault/ /app/vault-scaffold/
COPY --chown=hermes:hermes vault/ /workspace/vault/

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

# =============================================================================
# Offline gate — validation, not compilation
# =============================================================================
# The same suite CI and verify.sh run, but against the image layout: the vault
# at /workspace/vault and the config at /app/config.yaml. That layout check is
# the one thing CI's checkout run cannot cover, so it stays — just off the
# deploy path. Build it when you want the proof:
#
#     docker build --target gate -t nabat-scrum-agent:gate .
#
# `docker compose build` stops at `runtime`, which is why a routine deploy no
# longer waits ~7 minutes for a suite CI already ran on the same commit.
FROM runtime AS gate

ARG GATE_JOBS=8
# The gate runs against the shipped /app/config.yaml, whose sprint timezone is
# `${SPRINT_TIMEZONE}`. Compose supplies it in production; supply the
# documented default here so the image-layout proof is not environment-blind.
ARG SPRINT_TIMEZONE=Asia/Tehran
ENV SPRINT_TIMEZONE=${SPRINT_TIMEZONE} \
    TZ=${SPRINT_TIMEZONE}
RUN /app/run_offline_gate.sh /workspace/vault /workspace/vault/00_Agent_System/skills "${GATE_JOBS}"
