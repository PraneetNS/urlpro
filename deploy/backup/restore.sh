#!/usr/bin/env bash
# Runs in the "backup" container.
#   restore.sh check FILE   restore into a temporary database, count rows, throw it away
#   restore.sh live FILE    replace the contents of the live database
# "live" happens in one transaction: if anything fails, the live data is left as it was.
set -euo pipefail
umask 077

MODE="${1:-}"
BACKUP_DIR="${BACKUP_DIR:-/backups}"
FILE="${BACKUP_DIR}/$(basename "${2:-}")"
. "$(dirname "$0")/common.sh"

[ "${MODE}" = check ] || [ "${MODE}" = live ] || { echo "Usage: $0 check|live FILE" >&2; exit 2; }
[ -f "${FILE}" ] && [ -s "${FILE}" ] || { echo "Backup not found or empty: ${FILE}" >&2; exit 1; }

WORK="$(mktemp -d)"
CHECK_DB="$(pg_database_name)_check"

run_sql() { psql --dbname="$1" --no-psqlrc --quiet --set=ON_ERROR_STOP=1 "${@:2}"; }
drop_check_db() {
  run_sql "$(pg_url)" --command="SET client_min_messages = warning" \
    --command="DROP DATABASE IF EXISTS \"${CHECK_DB}\" WITH (FORCE)"
}
cleanup() {
  rm -rf "${WORK}"
  if [ "${MODE}" = check ]; then drop_check_db 2> /dev/null || true; fi
}
trap cleanup EXIT

# The whole file is read and checked before any database is touched.
decrypt_to "${FILE}" "${WORK}/plain.dump"
pg_restore --no-owner --no-privileges --file="${WORK}/restore.sql" "${WORK}/plain.dump"

target="$(pg_url)"
if [ "${MODE}" = check ]; then
  drop_check_db
  run_sql "$(pg_url)" --command="CREATE DATABASE \"${CHECK_DB}\""
  target="$(pg_url_for "${CHECK_DB}")"
else
  # Open connections would hold locks that the restore has to wait for.
  run_sql "${target}" --output=/dev/null --command="SELECT pg_terminate_backend(pid)
    FROM pg_stat_activity
    WHERE datname = current_database() AND pid <> pg_backend_pid() AND usename = current_user"
fi

{
  echo "SET client_min_messages = warning; DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
  cat "${WORK}/restore.sql"
} > "${WORK}/all.sql"
run_sql "${target}" --single-transaction --output=/dev/null --file="${WORK}/all.sql"

echo "Rows in this backup:"
run_sql "${target}" --command="
  SELECT (SELECT version_num FROM public.alembic_version) AS schema_version,
         (SELECT count(*) FROM public.links) AS links,
         (SELECT count(*) FROM public.snapshots) AS snapshots,
         (SELECT count(*) FROM public.changes) AS changes,
         (SELECT max(created_at) FROM public.links) AS newest_link"

if [ "${MODE}" = check ]; then echo "This backup can be restored."; else echo "Restored."; fi
