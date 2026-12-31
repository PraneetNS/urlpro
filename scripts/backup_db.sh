#!/usr/bin/env bash
set -euo pipefail

# Backup PostgreSQL from docker-compose.prod.yml (or a specified container).
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
POSTGRES_USER="${POSTGRES_USER:?POSTGRES_USER must be set}"
POSTGRES_DB="${POSTGRES_DB:?POSTGRES_DB must be set}"

mkdir -p "${BACKUP_DIR}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/receipts_${TIMESTAMP}.dump"

echo "Creating PostgreSQL backup: ${OUT_FILE}"
docker compose -f "${COMPOSE_FILE}" exec -T db \
  pg_dump -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" --format=custom --compress=6 \
  > "${OUT_FILE}"

test -s "${OUT_FILE}"
echo "Backup created successfully ($(wc -c < "${OUT_FILE}") bytes)."

# Prune old backups beyond retention window.
find "${BACKUP_DIR}" -type f -name 'receipts_*.dump' -mtime +"${RETENTION_DAYS}" -delete || true
echo "${OUT_FILE}"
