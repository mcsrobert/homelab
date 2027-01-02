#!/bin/sh
set -eu

if [ ! -s "${BACKUP_ARCHIVE}" ]; then
  echo "Backup archive missing or empty: ${BACKUP_ARCHIVE}" >&2
  exit 1
fi

gzip -t "${BACKUP_ARCHIVE}"

case "${RETENTION_COUNT}" in
  ''|0*|*[!0-9]*)
    echo "RETENTION_COUNT must be a positive integer: ${RETENTION_COUNT}" >&2
    exit 1
    ;;
esac

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
object="openbao-raft-${timestamp}.snap"
size="$(wc -c < "${BACKUP_ARCHIVE}" | tr -d ' ')"

echo "Uploading ${object} (${size} bytes) to garage:${BACKUP_BUCKET}/"
rclone copyto --immutable "${BACKUP_ARCHIVE}" "garage:${BACKUP_BUCKET}/${object}"

backups="$(rclone lsf --files-only --include 'openbao-raft-*.snap' "garage:${BACKUP_BUCKET}")"
sorted="$(printf '%s\n' "${backups}" \
  | grep -E '^openbao-raft-[0-9]{8}T[0-9]{6}Z\.snap$' \
  | LC_ALL=C sort -ru)"

if [ "$(printf '%s\n' "${sorted}" | head -n 1)" != "${object}" ]; then
  echo "Upload ${object} missing or older than another backup, skipping prune" >&2
  exit 1
fi

printf '%s\n' "${sorted}" \
  | awk -v keep="${RETENTION_COUNT}" 'NR > keep' \
  | while IFS= read -r old; do
      echo "Pruning old backup: ${old}"
      rclone deletefile "garage:${BACKUP_BUCKET}/${old}"
    done

echo "Backup complete: ${object}"
