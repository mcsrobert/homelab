#!/usr/bin/env bash
# Usage: rk1-playbook.sh <flash|reimage> <node> <image> [ansible-playbook args...]
set -euo pipefail

if [[ $# -lt 3 ]]; then
  echo "Usage: $(basename "$0") <flash|reimage> <node> <image> [ansible-playbook args...]" >&2
  exit 1
fi

action=$1 node=$2 image_arg=$3
shift 3

ansible_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ansible_dir"

case $action in
  flash)
    playbook=playbooks/rk1_flash.yaml
    if ! node=$node yq -e '.turingpi_rk1.hosts | has(strenv(node))' inventory/hosts.yaml >/dev/null; then
      echo "$node is not a host in the turingpi_rk1 group of ansible/inventory/hosts.yaml." >&2
      exit 1
    fi
    ;;
  reimage)
    playbook=playbooks/rk1_reimage.yaml
    if ! node=$node yq -e '(.turingpi_rk1.hosts | has(strenv(node))) and (.k3s_cluster.children.server.hosts | has(strenv(node)))' \
      inventory/hosts.yaml >/dev/null; then
      echo "$node is not a host in both the turingpi_rk1 and server groups of ansible/inventory/hosts.yaml." >&2
      exit 1
    fi
    ;;
  *)
    echo "Unknown RK1 action: $action (expected flash or reimage)." >&2
    exit 1
    ;;
esac

pull=true
for arg in "$@"; do
  case $arg in
    -C | --check | -D | --diff | -v | -vv | -vvv | -vvvv) ;;
    --list-tasks | --list-hosts | --syntax-check) pull=false ;;
    *)
      echo "Only --check, --diff, -v to -vvvv, --list-tasks, --list-hosts and --syntax-check can follow --, not $arg." >&2
      exit 1
      ;;
  esac
done

if [[ $image_arg == ghcr.io/* ]]; then
  image=$image_arg
  [[ $pull == false ]] || image=$(../armbian/pull.sh "$image_arg")
else
  image=$(cd "${MISE_ORIGINAL_CWD:-$PWD}" && realpath -- "$image_arg")
fi

exec ansible-playbook "$playbook" "$@" --limit "$node" \
  --extra-vars "$(jq -n --arg image "$image" '{rk1_image: $image}')"
