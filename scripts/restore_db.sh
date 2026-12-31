#!/usr/bin/env bash
set -euo pipefail

# Restore a PostgreSQL custom-format dump created by backup_db.sh.
if [ "$#" -lt 1 ]; then
  echo "Usage: $0 <backup_file.dump>" >&2
  exit 1
fi

BACKUP_FILE="$1"
test -s "${BACKUP_FILE}" || { echo "Backup file not found or empty: ${BACKUP_FILE}" >&2; exit 1; }

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
POSTGRES_USER="${POSTGRES_USER:?POSTGRES_USER must be set}"
POSTGRES_DB="${POSTGRES_DB:?POSTGRES_DB must be set}"

echo "Restoring ${BACKUP_FILE} into database '${POSTGRES_DB}'..."
docker compose -f "${COMPOSE_FILE}" exec -T db \
  pg_restore -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" --clean --if-exists --no-owner --no-privileges \
  < "${BACKUP_FILE}"

echo "Restore complete. Verifying row counts..."
docker compose -f "${COMPOSE_FILE}" exec -T db \
  psql -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -c \
  "SELECT 'links' AS tbl, count(*) FROM links UNION ALL SELECT 'snapshots', count(*) FROM snapshots UNION ALL SELECT 'changes', count(*) FROM changes;"
