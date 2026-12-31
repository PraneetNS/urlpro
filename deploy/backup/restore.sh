#!/usr/bin/env bash
# Runs in the "backup" container.
#   restore.sh check FILE   restore into a temporary database, count rows, throw it away
#   restore.sh swap FILE    restore into a new database, then put it in place of the live one
# The live database is not touched until the new one is complete. It is then kept under the
# name <database>_before_restore.
set -euo pipefail

MODE="${1:-}"
FILE="${BACKUP_DIR:-/backups}/$(basename "${2:-}")"
LIVE="${PGDATABASE:?}"
NEW="${LIVE}_restoring"
OLD="${LIVE}_before_restore"

admin() { psql --dbname=postgres --no-psqlrc --quiet --set=ON_ERROR_STOP=1 "$@"; }

[ "${MODE}" = check ] || [ "${MODE}" = swap ] || { echo "Usage: $0 check|swap FILE" >&2; exit 2; }
[ -f "${FILE}" ] || { echo "Backup not found: ${FILE}" >&2; exit 1; }
[ "${MODE}" = swap ] || NEW="${LIVE}_check"

discard_new() { admin --command="DROP DATABASE IF EXISTS \"${NEW}\" WITH (FORCE)" 2> /dev/null || true; }
trap discard_new EXIT

discard_new
admin --command="CREATE DATABASE \"${NEW}\""
pg_restore --dbname="${NEW}" --no-owner --no-privileges --exit-on-error "${FILE}"

echo "Rows in this backup:"
psql --dbname="${NEW}" --no-psqlrc --set=ON_ERROR_STOP=1 --command="
  SELECT (SELECT version_num FROM alembic_version) AS schema_version,
         (SELECT count(*) FROM links) AS links,
         (SELECT count(*) FROM snapshots) AS snapshots,
         (SELECT count(*) FROM changes) AS changes,
         (SELECT max(created_at) FROM links) AS newest_link"

if [ "${MODE}" = check ]; then
  echo "This backup can be restored."
  exit 0
fi

admin --command="DROP DATABASE IF EXISTS \"${OLD}\" WITH (FORCE)"
admin --command="SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '${LIVE}'" \
  > /dev/null
# Both renames happen together or not at all.
admin --single-transaction \
  --command="ALTER DATABASE \"${LIVE}\" RENAME TO \"${OLD}\"" \
  --command="ALTER DATABASE \"${NEW}\" RENAME TO \"${LIVE}\""
echo "Restored. The previous database is kept as ${OLD}."
