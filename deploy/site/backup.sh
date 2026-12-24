#!/bin/sh
# One encrypted backup of the site's databases, taken while the site runs. Settings and set-up: ../ACCOUNTS.md, "Nightly backup".
set -eu
umask 077
: "${DATA:?the site's data directory}" "${RESTIC_REPOSITORY:?}" "${RESTIC_PASSWORD_FILE:?}"
export RESTIC_REPOSITORY RESTIC_PASSWORD_FILE
[ -f "$DATA/cloud.sqlite" ] || { echo "no databases in $DATA" >&2; exit 1; }
exec 9> /run/lock/tripwright-backup
flock -n 9 || { echo "another backup is running" >&2; exit 1; }
copies=/var/lib/tripwright-backup  # always the same path: restoring names it
rm -rf "$copies"  # left behind when the last run was killed
mkdir "$copies"
trap 'rm -rf "$copies"' EXIT
trap 'exit 1' HUP INT TERM
for file in "$DATA"/*.sqlite; do
  copy="$copies/${file##*/}"
  sqlite3 -cmd '.timeout 30000' "$file" ".backup '$copy'"
  [ "$(sqlite3 "$copy" 'PRAGMA integrity_check')" = ok ] || { echo "damaged copy: $file" >&2; exit 1; }
done
restic backup --quiet --tag tripwright "$copies"
[ -z "${KEEP_DAYS:-}" ] || restic forget --quiet --tag tripwright --group-by tags --keep-within "${KEEP_DAYS}d" --prune --max-unused 0
