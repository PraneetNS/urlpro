#!/usr/bin/env bash
set -euo pipefail

# Backup PostgreSQL via the direct connection (DIRECT_DATABASE_URL) in the backup container,
# with optional AES-256 encryption & off-site copy.
COMPOSE_ARGS=()
if [ -n "${COMPOSE_FILE:-}" ]; then
  IFS=':' read -ra _files <<< "${COMPOSE_FILE}"
  for f in "${_files[@]}"; do
    COMPOSE_ARGS+=(-f "$f")
  done
else
  COMPOSE_ARGS+=(-f docker-compose.prod.yml)
fi

BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
DIRECT_URL="${DIRECT_DATABASE_URL:?DIRECT_DATABASE_URL must be set}"
PG_URL="${DIRECT_URL/postgresql+psycopg:\/\//postgresql:\/\/}"

mkdir -p "${BACKUP_DIR}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"

if [ -n "${BACKUP_ENCRYPTION_KEY:-}" ]; then
  OUT_FILE="${BACKUP_DIR}/receipts_${TIMESTAMP}.dump.enc"
  echo "Creating encrypted PostgreSQL backup: ${OUT_FILE}"
  docker compose "${COMPOSE_ARGS[@]}" exec -T backup \
    pg_dump --dbname="${PG_URL}" --format=custom --compress=6 --no-owner --no-privileges \
    | openssl enc -aes-256-cbc -pbkdf2 -salt -pass env:BACKUP_ENCRYPTION_KEY \
    > "${OUT_FILE}"
else
  OUT_FILE="${BACKUP_DIR}/receipts_${TIMESTAMP}.dump"
  echo "Creating PostgreSQL backup: ${OUT_FILE}"
  docker compose "${COMPOSE_ARGS[@]}" exec -T backup \
    pg_dump --dbname="${PG_URL}" --format=custom --compress=6 --no-owner --no-privileges \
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
