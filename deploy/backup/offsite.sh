#!/bin/sh
# Runs in the "offsite" container: copies finished backups to an rclone remote.
# Copies are never deleted from the remote. Set an expiry rule there instead.
trap 'exit 0' TERM INT
while true; do
  if rclone copy /backups "${BACKUP_OFFSITE_REMOTE:?}" --include 'receipts_*.dump' --include 'receipts_*.dump.enc'; then
    # The worker raises an alert when this gets old.
    touch /backups/.offsite-ok
  else
    echo "Off-server copy FAILED. Trying again in 15 minutes." >&2
  fi
  sleep 900 &
  wait $!
done
