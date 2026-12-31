#!/usr/bin/env bash
# Restore a backup from the backups folder.
#   ./scripts/restore_db.sh --check FILE   prove that a backup works; the live site is untouched
#   ./scripts/restore_db.sh FILE           replace the live database (asks first; --yes skips that)
set -euo pipefail

prod="$(dirname "$0")/prod"
mode=swap
confirmed=no
file=""
for arg in "$@"; do
  case "${arg}" in
    --check) mode=check ;;
    --yes) confirmed=yes ;;
    -*) echo "Unknown option: ${arg}" >&2; exit 2 ;;
    *) file="$(basename "${arg}")" ;;
  esac
done
[ -n "${file}" ] || { echo "Usage: $0 [--check | --yes] FILE" >&2; exit 2; }

if [ "${mode}" = check ]; then
  exec "${prod}" exec -T backup bash /scripts/restore.sh check "${file}"
fi

if [ "${confirmed}" != yes ]; then
  echo "This replaces the live database with ${file}. The site is down while it runs."
  read -r -p "Type 'restore' to continue: " answer
  [ "${answer}" = restore ] || { echo "Nothing was changed."; exit 1; }
fi

app=(api worker analytics webhooks)
start_app() { "${prod}" start "${app[@]}"; }
"${prod}" stop "${app[@]}"
# If anything below fails, bring the site back with whatever database is live.
trap start_app EXIT

"${prod}" exec -T backup bash /scripts/restore.sh swap "${file}"
# An older backup may need newer tables.
"${prod}" run --rm migrate

trap - EXIT
start_app
for _ in $(seq 60); do
  if "${prod}" exec -T api python -c \
    "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')" 2> /dev/null; then
    echo "The site is back up."
    exit 0
  fi
  sleep 1
done
echo "The database was restored, but the API is not healthy. See: ./scripts/prod logs api" >&2
exit 1
