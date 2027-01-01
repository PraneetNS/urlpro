#!/usr/bin/env bash
set -euo pipefail

# Restore a PostgreSQL custom-format dump (plain .dump or AES-256 encrypted .dump.enc)
# via DIRECT_DATABASE_URL using the backup container's matching pg_restore/psql tools.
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

COMPOSE_ARGS=()
if [ -n "${COMPOSE_FILE:-}" ]; then
  IFS=':' read -ra _files <<< "${COMPOSE_FILE}"
  for f in "${_files[@]}"; do
    COMPOSE_ARGS+=(-f "$f")
  done
else
  COMPOSE_ARGS+=(-f docker-compose.prod.yml)
fi

DIRECT_URL="${DIRECT_DATABASE_URL:?DIRECT_DATABASE_URL must be set}"
PG_URL="${DIRECT_URL/postgresql+psycopg:\/\//postgresql:\/\/}"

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
  _stream_dump | docker compose "${COMPOSE_ARGS[@]}" exec -T backup pg_restore --list >/dev/null
  echo "Backup archive verified."
  exit 0
fi

if [ "${AUTO_YES}" != "1" ]; then
  echo "Restoring ${BACKUP_FILE} via DIRECT_DATABASE_URL (pass --yes to skip confirmation)."
fi

echo "Restoring ${BACKUP_FILE}..."
docker compose "${COMPOSE_ARGS[@]}" exec -T backup \
  psql "${PG_URL}" -c \
  "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid(); DROP SCHEMA public CASCADE; CREATE SCHEMA public; CREATE EXTENSION IF NOT EXISTS vector;"
_stream_dump | docker compose "${COMPOSE_ARGS[@]}" exec -T backup \
  pg_restore --dbname="${PG_URL}" --no-owner --no-privileges

echo "Restore complete. Verifying row counts..."
docker compose "${COMPOSE_ARGS[@]}" exec -T backup \
  psql "${PG_URL}" -c \
  "SELECT 'links' AS tbl, count(*) FROM links UNION ALL SELECT 'snapshots', count(*) FROM snapshots UNION ALL SELECT 'changes', count(*) FROM changes;"
