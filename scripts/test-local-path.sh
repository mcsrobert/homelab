#!/usr/bin/env bash
set -euo pipefail

release=$(dirname "$0")/../kubernetes/apps/storage/local-path-provisioner/app/helm-release.yaml
image=$(yq '.spec.values.helperImage | .repository + ":" + .tag' "$release")
nodes=$(yq '.spec.values.storageClass.allowedTopologies[].matchLabelExpressions[] |
  select(.key == "kubernetes.io/hostname") | .values[]' "$release")
[[ $image == *@sha256:* && -n $nodes ]] || { echo "Missing helper image or nodes" >&2; exit 1; }
run="$(date +%s)-$RANDOM-$RANDOM"

cleanup() {
  local status=$?
  kill "$watcher" 2>/dev/null || true
  if (( status != 0 )) && [[ -n ${active:-} ]]; then
    if [[ -z $pv ]]; then
      pv=$("${cluster[@]}" get pvc "$active" -o jsonpath='{.spec.volumeName}' 2>/dev/null || true)
    fi
    awk -v node="$node" -v pv="$pv" '
      $2 == node && $1 ~ /^helper-pod-/ && (!pv || index($1, pv))
    ' "$events" | tail -20 >&2 || true
    [[ -z $pv ]] || echo "Check pv/$pv manually for deletion" >&2
  fi
  rm -f "$events"
  if [[ -n ${active:-} ]]; then
    for kind in pod pvc; do
      "${cluster[@]}" delete "$kind" -l "test.home.arpa/run=$run" \
        --field-selector "metadata.name=$active" --ignore-not-found --timeout=90s ||
        echo "Check storage/$kind/$active manually" >&2
    done
  fi
}

if (( $# )); then
  [[ $# == 2 && $1 == --context && -n $2 ]] || { echo "Usage: $0 [--context CONTEXT]" >&2; exit 2; }
  cluster=(kubectl --context "$2" -n storage)
  policy=harden-local-path-helper
  "${cluster[@]}" get mutatingadmissionpolicy "$policy" -o name
  "${cluster[@]}" get mutatingadmissionpolicybinding "$policy" -o json |
    jq -e --arg policy "$policy" '.spec.policyName == $policy' >/dev/null
  "${cluster[@]}" get storageclass local-path -o json | jq -e '.reclaimPolicy == "Delete"' >/dev/null
  # Helpers disappear immediately after completion.
  events=$(mktemp)
  columns='name:.metadata.name,node:.spec.nodeName,phase:.status.phase'
  security='.spec.containers[0].securityContext'
  columns+=",ro:$security.readOnlyRootFilesystem,escalate:$security.allowPrivilegeEscalation"
  columns+=",seccomp:$security.seccompProfile.type,drop:$security.capabilities.drop[*],add:$security.capabilities.add[*]"
  columns+=',token:.spec.volumes[*].projected.sources[*].serviceAccountToken.path'
  columns+=",uid:$security.runAsUser,gid:$security.runAsGroup"
  "${cluster[@]}" get pods -l app.kubernetes.io/instance=local-path-provisioner \
    --watch --no-headers -o "custom-columns=$columns" > "$events" &
  watcher=$!
  trap cleanup EXIT
  trap 'exit 130' INT TERM
  for _ in {1..50}; do
    [[ -s $events ]] && break
    sleep 0.1
  done
  [[ -s $events ]] || { echo "No provisioner pod events" >&2; exit 1; }
fi

for node in $nodes; do
  name=check-local-path-$node-$run
  manifest=$(cat <<YAML
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: $name
  namespace: storage
  labels:
    test.home.arpa/run: "$run"
spec:
  storageClassName: local-path
  accessModes: [ReadWriteOnce]
  resources:
    requests:
      storage: 16Mi
---
apiVersion: v1
kind: Pod
metadata:
  name: $name
  namespace: storage
  labels:
    test.home.arpa/run: "$run"
spec:
  automountServiceAccountToken: false
  restartPolicy: Never
  nodeSelector:
    kubernetes.io/hostname: $node
  securityContext:
    runAsNonRoot: true
    runAsUser: 26
    runAsGroup: 26
    fsGroup: 26
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: check
      image: $image
      command: [sh, -ec]
      args:
        - |
          umask 077
          mkdir -m 0700 /data/private
          echo check > /data/private/test
          grep -qx check /data/private/test
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: [ALL]
      resources:
        requests:
          cpu: 5m
          memory: 16Mi
        limits:
          memory: 64Mi
      volumeMounts:
        - name: data
          mountPath: /data
  volumes:
    - name: data
      persistentVolumeClaim:
        claimName: $name
YAML
)
  if (( ! $# )); then
    printf '%s\n' "$manifest"
    continue
  fi
  echo "Testing $node with storage/$name"
  pv=
  active=$name
  "${cluster[@]}" create -f - <<<"$manifest"
  deadline=$((SECONDS + 180))
  while true; do
    phase=$("${cluster[@]}" get pod "$name" -o jsonpath='{.status.phase}')
    [[ $phase != Succeeded ]] || break
    if [[ $phase == Failed || $SECONDS -ge $deadline ]]; then
      echo "$name ended in phase $phase" >&2
      "${cluster[@]}" logs "$name" --tail=20 >&2 || true
      exit 1
    fi
    sleep 2
  done
  pv=$("${cluster[@]}" get pvc "$name" -o jsonpath='{.spec.volumeName}')
  "${cluster[@]}" get pv "$pv" -o json | jq -e --arg name "$name" '
    .spec.local.path != null and .spec.claimRef.name == $name and
    .spec.claimRef.namespace == "storage" and .spec.persistentVolumeReclaimPolicy == "Delete"' >/dev/null
  "${cluster[@]}" delete pod "$name" --timeout=90s
  "${cluster[@]}" delete pvc "$name" --timeout=90s
  "${cluster[@]}" wait --for=delete "pv/$pv" --timeout=180s
  active=
  deadline=$((SECONDS + 10))
  until awk -v pv="$pv" -v node="$node" '
    $2 == node && $3 == "Succeeded" && $4 == "true" && $5 == "false" &&
    $6 == "RuntimeDefault" && $7 == "ALL" && $9 == "<none>" && $10 == "0" && $11 == "0" {
      if ($1 == "helper-pod-create-" pv && $8 == "<none>") created = 1
      if ($1 == "helper-pod-delete-" pv && $8 == "DAC_OVERRIDE") deleted = 1
    }
    END { exit !(created && deleted) }
  ' "$events"; do
    if ! kill -0 "$watcher" 2>/dev/null || (( SECONDS >= deadline )); then
      echo "Missing or unexpected helper events for $pv on $node" >&2
      grep -F -- "$pv" "$events" >&2 || true
      exit 1
    fi
    sleep 0.2
  done
  echo "Verified creation and deletion on $node"
done
