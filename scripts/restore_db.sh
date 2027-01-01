#!/usr/bin/env bash
set -euo pipefail

# Restore a PostgreSQL custom-format dump (plain .dump or AES-256 encrypted .dump.enc).
CHECK_ONLY=0
AUTO_YES=0
BACKUP_FILE=""

for arg in "$@"; do
  case "${arg}" in
    --check) CHECK_ONLY=1 ;;
    --yes) AUTO_YES=1 ;;
    *) BACKUP_FILE="${arg}" ;;
  esac
done

if [ -z "${BACKUP_FILE}" ]; then
  echo "Usage: $0 [--check|--yes] <backup_file.dump|backup_file.dump.enc>" >&2
  exit 1
fi

test -s "${BACKUP_FILE}" || { echo "Backup file not found or empty: ${BACKUP_FILE}" >&2; exit 1; }

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
POSTGRES_USER="${POSTGRES_USER:?POSTGRES_USER must be set}"
POSTGRES_DB="${POSTGRES_DB:?POSTGRES_DB must be set}"

_stream_dump() {
  if [[ "${BACKUP_FILE}" == *.enc ]]; then
    : "${BACKUP_ENCRYPTION_KEY:?BACKUP_ENCRYPTION_KEY must be set to restore an encrypted backup}"
    openssl enc -d -aes-256-cbc -pbkdf2 -pass env:BACKUP_ENCRYPTION_KEY -in "${BACKUP_FILE}"
  else
    cat "${BACKUP_FILE}"
  fi
}

if [ "${CHECK_ONLY}" = "1" ]; then
  echo "Verifying backup archive ${BACKUP_FILE}..."
  _stream_dump | docker compose -f "${COMPOSE_FILE}" exec -T db pg_restore --list >/dev/null
  echo "Backup archive verified."
  exit 0
fi

if [ "${AUTO_YES}" != "1" ]; then
  echo "Restoring ${BACKUP_FILE} into '${POSTGRES_DB}' (pass --yes to skip confirmation)."
fi

echo "Restoring ${BACKUP_FILE} into database '${POSTGRES_DB}'..."
docker compose -f "${COMPOSE_FILE}" exec -T db \
  psql -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -c \
  "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid(); DROP SCHEMA public CASCADE; CREATE SCHEMA public; CREATE EXTENSION IF NOT EXISTS vector;"
_stream_dump | docker compose -f "${COMPOSE_FILE}" exec -T db \
  pg_restore -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" --no-owner --no-privileges

echo "Restore complete. Verifying row counts..."
docker compose -f "${COMPOSE_FILE}" exec -T db \
  psql -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -c \
  "SELECT 'links' AS tbl, count(*) FROM links UNION ALL SELECT 'snapshots', count(*) FROM snapshots UNION ALL SELECT 'changes', count(*) FROM changes;"
