#!/usr/bin/env bash
# Start a self-hosted Langfuse (free, MIT) for local tracing.
# Fetches the official docker-compose.yml, generates secrets once, and seeds a
# project + API keys so the app can trace without any manual UI setup.
set -euo pipefail
cd "$(dirname "$0")"
# Homebrew's standalone docker-compose (with Colima) if present, else the `docker compose` plugin.
compose() { if command -v docker-compose >/dev/null; then docker-compose "$@"; else docker compose "$@"; fi; }

REF="${LANGFUSE_COMPOSE_REF:-main}"
if [[ ! -f docker-compose.yml ]]; then
  curl -fsSL "https://raw.githubusercontent.com/langfuse/langfuse/${REF}/docker-compose.yml" -o docker-compose.yml
fi

if [[ ! -f .env ]]; then
  rnd() { openssl rand -hex "${1:-24}"; }
  PG_PW=$(rnd); MINIO_PW=$(rnd); ADMIN_PW=$(rnd 12)
  PK="pk-lf-$(rnd 16)"; SK="sk-lf-$(rnd 16)"
  cat > .env <<ENV
TELEMETRY_ENABLED=false
NEXTAUTH_SECRET=$(rnd)
SALT=$(rnd)
ENCRYPTION_KEY=$(rnd 32)
POSTGRES_PASSWORD=${PG_PW}
DATABASE_URL=postgresql://postgres:${PG_PW}@postgres:5432/postgres
CLICKHOUSE_PASSWORD=$(rnd)
REDIS_AUTH=$(rnd)
MINIO_ROOT_PASSWORD=${MINIO_PW}
LANGFUSE_S3_EVENT_UPLOAD_SECRET_ACCESS_KEY=${MINIO_PW}
LANGFUSE_S3_MEDIA_UPLOAD_SECRET_ACCESS_KEY=${MINIO_PW}
LANGFUSE_S3_BATCH_EXPORT_SECRET_ACCESS_KEY=${MINIO_PW}
LANGFUSE_INIT_ORG_ID=fpl
LANGFUSE_INIT_ORG_NAME=fpl
LANGFUSE_INIT_PROJECT_ID=fpl-agent
LANGFUSE_INIT_PROJECT_NAME=fpl-agent
LANGFUSE_INIT_PROJECT_PUBLIC_KEY=${PK}
LANGFUSE_INIT_PROJECT_SECRET_KEY=${SK}
LANGFUSE_INIT_USER_EMAIL=admin@fpl.local
LANGFUSE_INIT_USER_NAME=admin
LANGFUSE_INIT_USER_PASSWORD=${ADMIN_PW}
ENV
  echo "Generated infra/langfuse/.env"
  echo "UI login: admin@fpl.local / ${ADMIN_PW}"
  echo "Add to the project .env:"
  echo "  LANGFUSE_HOST=http://localhost:3000"
  echo "  LANGFUSE_PUBLIC_KEY=${PK}"
  echo "  LANGFUSE_SECRET_KEY=${SK}"
fi

compose up -d
echo "Langfuse starting at http://localhost:3000 (first boot takes ~1-2 min)"
