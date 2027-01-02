#!/usr/bin/env bash
# Back up the production database now. The last line printed is the file.
set -euo pipefail
cd "$(dirname "$0")/.."
./scripts/prod exec -T backup bash /scripts/backup.sh once | sed '$ s|^|backups/|'
