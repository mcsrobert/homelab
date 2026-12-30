#!/bin/sh
set -eu

if [ ! -s "${OPENBAO_JWT_FILE}" ]; then
  echo "OpenBao service account token missing or empty: ${OPENBAO_JWT_FILE}" >&2
  exit 1
fi

BAO_TOKEN="$(bao write -field=token auth/kubernetes/login \
  role="${OPENBAO_K8S_ROLE}" \
  jwt="@${OPENBAO_JWT_FILE}")"
if [ -z "${BAO_TOKEN}" ]; then
  echo "OpenBao Kubernetes auth returned an empty token" >&2
  exit 1
fi
export BAO_TOKEN

echo "Taking OpenBao Raft snapshot from ${BAO_ADDR}"
bao operator raft snapshot save "${BACKUP_ARCHIVE}"

if [ ! -s "${BACKUP_ARCHIVE}" ]; then
  echo "Snapshot archive missing or empty: ${BACKUP_ARCHIVE}" >&2
  exit 1
fi

gzip -t "${BACKUP_ARCHIVE}"

entries="$(tar -tzf "${BACKUP_ARCHIVE}")"
for required in meta.json state.bin SHA256SUMS; do
  if ! printf '%s\n' "${entries}" | grep -Fxq "${required}"; then
    echo "Snapshot archive missing required member: ${required}" >&2
    exit 1
  fi
done

size="$(wc -c < "${BACKUP_ARCHIVE}" | tr -d ' ')"
echo "Verified OpenBao Raft snapshot (${size} bytes)"
