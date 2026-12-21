#!/usr/bin/env bash
set -euo pipefail

# Supply dummy Secrets so local renders need no SOPS or OpenBao access.
# https://github.com/home-operations/flate#supply-objects-from-outside-git
exec flate "$@" --strict-substitutions --api-versions gateway.networking.k8s.io/v1/HTTPRoute --supply - <<'EOF'
apiVersion: v1
kind: Secret
metadata:
  name: cluster-secrets
  namespace: flux-system
stringData:
  CLUSTER_DOMAIN: example.invalid
  ADMIN_EMAIL: admin@example.invalid
  ISP_CIDRv6: 3fff::/20
---
apiVersion: v1
kind: Secret
metadata:
  name: flux-web-client
  namespace: flux-system
stringData:
  client-id: flux-web
  client-secret: offline-dummy
EOF
