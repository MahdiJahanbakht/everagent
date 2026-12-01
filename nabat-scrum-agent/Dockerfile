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

# ── Python dependencies ─────────────────────────────────────────────────────
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# ── Application layout ──────────────────────────────────────────────────────
WORKDIR /workspace
COPY config.yaml /app/config.yaml
COPY entrypoint.sh /app/entrypoint.sh
COPY verify.sh /app/verify.sh
COPY sync_keycloak_team.py /app/sync_keycloak_team.py
RUN chmod +x /app/entrypoint.sh /app/verify.sh /app/sync_keycloak_team.py

# ── Initial vault scaffold (used for auto-scaffolding new/empty vault repos) ─
COPY vault/ /app/vault-scaffold/
COPY vault/ /workspace/vault/

# ── Runtime configuration ────────────────────────────────────────────────────
ENV REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    GIT_SSL_CAINFO=/etc/ssl/certs/ca-certificates.crt \
    PYTHONUNBUFFERED=1

ENTRYPOINT ["/app/entrypoint.sh"]
