#!/usr/bin/env bash
# Back up the production database now. Prints the file name on the last line.
set -euo pipefail
exec "$(dirname "$0")/prod" exec -T backup bash /scripts/backup.sh once
