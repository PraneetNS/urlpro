#!/usr/bin/env bash
set -euo pipefail

# Backup PostgreSQL from docker-compose.prod.yml with optional AES-256 encryption & off-site copy.
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
POSTGRES_USER="${POSTGRES_USER:?POSTGRES_USER must be set}"
POSTGRES_DB="${POSTGRES_DB:?POSTGRES_DB must be set}"

mkdir -p "${BACKUP_DIR}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"

if [ -n "${BACKUP_ENCRYPTION_KEY:-}" ]; then
  OUT_FILE="${BACKUP_DIR}/receipts_${TIMESTAMP}.dump.enc"
  echo "Creating encrypted PostgreSQL backup: ${OUT_FILE}"
  docker compose -f "${COMPOSE_FILE}" exec -T db \
    pg_dump -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" --format=custom --compress=6 \
    | openssl enc -aes-256-cbc -pbkdf2 -salt -pass env:BACKUP_ENCRYPTION_KEY \
    > "${OUT_FILE}"
else
  OUT_FILE="${BACKUP_DIR}/receipts_${TIMESTAMP}.dump"
  echo "Creating PostgreSQL backup: ${OUT_FILE}"
  docker compose -f "${COMPOSE_FILE}" exec -T db \
    pg_dump -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" --format=custom --compress=6 \
    > "${OUT_FILE}"
fi

test -s "${OUT_FILE}"
echo "Backup created successfully ($(wc -c < "${OUT_FILE}") bytes)."

if [ -n "${OFFSITE_UPLOAD_CMD:-}" ]; then
  echo "Uploading backup off-site..."
  OUT_FILE="${OUT_FILE}" bash -c "${OFFSITE_UPLOAD_CMD}"
fi

find "${BACKUP_DIR}" -type f \( -name 'receipts_*.dump' -o -name 'receipts_*.dump.enc' \) \
  -mtime +"${RETENTION_DAYS}" -delete || true
echo "${OUT_FILE}"
