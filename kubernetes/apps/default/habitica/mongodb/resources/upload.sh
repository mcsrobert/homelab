#!/bin/sh
set -eu

if [ ! -s "${BACKUP_ARCHIVE}" ]; then
  echo "Backup archive missing or empty: ${BACKUP_ARCHIVE}" >&2
  exit 1
fi

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
object="habitica-mongodb-${timestamp}.archive.gz"
size="$(wc -c < "${BACKUP_ARCHIVE}" | tr -d ' ')"

echo "Uploading ${object} (${size} bytes) to garage:${BACKUP_BUCKET}/"
rclone copyto "${BACKUP_ARCHIVE}" "garage:${BACKUP_BUCKET}/${object}"

backups="$(rclone lsf --files-only --include 'habitica-mongodb-*.archive.gz' "garage:${BACKUP_BUCKET}")"
printf '%s\n' "${backups}" \
  | grep -E '^habitica-mongodb-[0-9]{8}T[0-9]{6}Z\.archive\.gz$' \
  | sort -r \
  | tail -n "+$((RETENTION_COUNT + 1))" \
  | while IFS= read -r old; do
      [ -n "${old}" ] || continue
      echo "Pruning old backup: ${old}"
      rclone deletefile "garage:${BACKUP_BUCKET}/${old}"
    done

echo "Backup complete: ${object}"
