#!/usr/bin/env bash
# Runs in the "backup" container.
#   backup.sh loop   back up whenever the newest backup is older than BACKUP_INTERVAL_HOURS
#   backup.sh once   back up now; the last line printed is the file name
# Uses DIRECT_DATABASE_URL (direct Neon connection) when set, or standard PG* env vars.
set -euo pipefail
# Backups hold email addresses and private page text: only root may read them.
umask 077

BACKUP_DIR="${BACKUP_DIR:-/backups}"
INTERVAL_HOURS="${BACKUP_INTERVAL_HOURS:-24}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

_pg_conn_url() {
  if [ -n "${DIRECT_DATABASE_URL:-}" ]; then
    echo "${DIRECT_DATABASE_URL/postgresql+psycopg:\/\//postgresql:\/\/}"
  fi
}

backup_once() {
  # A manual backup and the scheduled one take turns.
  exec 9>"${BACKUP_DIR}/.lock"
  flock 9

  local name partial conn_url
  name="receipts_$(date -u +%Y%m%dT%H%M%SZ).dump"
  partial="${BACKUP_DIR}/.partial"
  conn_url="$(_pg_conn_url)"
  if [ -n "${conn_url}" ]; then
    pg_dump --dbname="${conn_url}" --format=custom --compress=6 --no-owner --no-privileges --file="${partial}"
  else
    pg_dump --format=custom --compress=6 --no-owner --no-privileges --file="${partial}"
  fi
  # A file only gets its real name once it is complete and readable.
  pg_restore --list "${partial}" > /dev/null
  mv "${partial}" "${BACKUP_DIR}/${name}"

  # Old backups go only after a new one has succeeded.
  find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'receipts_*.dump' \
    -mtime "+${RETENTION_DAYS}" -delete
  echo "Backup complete ($(wc -c < "${BACKUP_DIR}/${name}") bytes)."
  echo "${name}"
}

backup_is_due() {
  local minutes=$((INTERVAL_HOURS * 60 - 5))
  [ -z "$(find "${BACKUP_DIR}" -maxdepth 1 -name 'receipts_*.dump' -mmin "-${minutes}")" ]
}

case "${1:-}" in
  once)
    backup_once
    ;;
  loop)
    trap 'exit 0' TERM INT
    echo "Backing up every ${INTERVAL_HOURS} h and keeping ${RETENTION_DAYS} days."
    while true; do
      if backup_is_due; then
        # A separate process, so one failure does not end the schedule.
        "${BASH}" "$0" once || echo "Backup FAILED. Trying again in 5 minutes." >&2
      fi
      sleep 300 &
      wait $!
    done
    ;;
  *)
    echo "Usage: $0 once|loop" >&2
    exit 2
    ;;
esac
