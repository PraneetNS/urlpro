#!/usr/bin/env bash
# Check or restore a backup from ./backups.
#   ./scripts/restore_db.sh --check FILE   prove that it can be restored, without touching the site
#   ./scripts/restore_db.sh FILE           replace the live data with it
set -euo pipefail
cd "$(dirname "$0")/.."

mode=live
confirmed=0
file=""
for arg in "$@"; do
  case "${arg}" in
    --check) mode=check ;;
    --yes) confirmed=1 ;;
    *) file="$(basename "${arg}")" ;;
  esac
done
[ -n "${file}" ] || { echo "Usage: $0 [--check] [--yes] FILE" >&2; exit 2; }

if [ "${mode}" = live ] && [ "${confirmed}" = 0 ]; then
  echo "This replaces ALL live data with ${file}. Everything saved after that backup is lost."
  read -r -p "Type 'restore' to continue: " answer
  [ "${answer}" = restore ] || { echo "Nothing was changed."; exit 1; }
fi
exec ./scripts/prod exec -T backup bash /scripts/restore.sh "${mode}" "${file}"
