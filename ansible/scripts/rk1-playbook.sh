#!/usr/bin/env bash
# Usage:
#   rk1-playbook.sh <flash|reimage> <node> <image> [ansible-playbook args...]
#   rk1-playbook.sh bootstrap <image> [ansible-playbook args...]
set -euo pipefail

action=${1:-}
ansible_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ansible_dir"

validate_rk1_host() {
  if ! node=$1 yq -e '.turingpi_rk1.hosts | has(strenv(node))' inventory/hosts.yaml >/dev/null; then
    echo "$1 is not a host in the turingpi_rk1 group of ansible/inventory/hosts.yaml." >&2
    exit 1
  fi
}

extra_args=()
case $action in
  flash | reimage)
    if [[ $# -lt 3 ]]; then
      echo "Usage: $(basename "$0") <flash|reimage> <node> <image> [ansible-playbook args...]" >&2
      exit 1
    fi
    node=$2 image_arg=$3
    shift 3
    if [[ $action == flash ]]; then
      playbook=playbooks/rk1_flash.yaml
      validate_rk1_host "$node"
    else
      playbook=playbooks/rk1_reimage.yaml
      if ! node=$node yq -e '(.turingpi_rk1.hosts | has(strenv(node))) and (.k3s_cluster.children.server.hosts | has(strenv(node)))' \
        inventory/hosts.yaml >/dev/null; then
        echo "$node is not a host in both the turingpi_rk1 and server groups of ansible/inventory/hosts.yaml." >&2
        exit 1
      fi
    fi
    extra_args+=(--limit "$node")
    ;;
  bootstrap)
    if [[ $# -lt 2 ]]; then
      echo "Usage: $(basename "$0") bootstrap <image> [ansible-playbook args...]" >&2
      exit 1
    fi
    if [[ ${CONFIRM_COLD_BOOTSTRAP:-} != true ]]; then
      echo "Refusing to run cold bootstrap without confirmation; use 'mise run ansible:bootstrap-rk1' or set CONFIRM_COLD_BOOTSTRAP=true." >&2
      exit 1
    fi
    image_arg=$2
    shift 2
    playbook=playbooks/bootstrap_rk1.yaml
    extra_args+=(-e confirm_cold_bootstrap=true)
    ;;
  *)
    echo "Unknown RK1 action: $action (expected flash, reimage or bootstrap)." >&2
    exit 1
    ;;
esac

pull=true
pass_args=()
while [[ $# -gt 0 ]]; do
  case $1 in
    -C | --check | -D | --diff | -v | -vv | -vvv | -vvvv)
      pass_args+=("$1")
      shift
      ;;
    --list-tasks | --list-hosts | --syntax-check)
      pull=false
      pass_args+=("$1")
      shift
      ;;
    -l | --limit | --limit=*)
      if [[ $action != bootstrap ]]; then
        echo "--limit is only permitted for bootstrap." >&2
        exit 1
      fi
      if [[ $1 == --limit=* ]]; then
        limit_val=${1#--limit=}
        pass_args+=("$1")
        shift
      else
        if [[ $# -lt 2 ]]; then
          echo "Missing host list after $1." >&2
          exit 1
        fi
        limit_val=$2
        pass_args+=("$1" "$2")
        shift 2
      fi
      if [[ $limit_val == *$'\n'* || $limit_val == *$'\r'* ]]; then
        echo "Multiline --limit values are not permitted." >&2
        exit 1
      fi
      IFS=',' read -ra hosts <<< "$limit_val"
      if [[ ${#hosts[@]} -eq 0 ]]; then
        echo "Empty --limit value." >&2
        exit 1
      fi
      for host in "${hosts[@]}"; do
        validate_rk1_host "$host"
      done
      ;;
    *)
      if [[ $action == bootstrap ]]; then
        allowed="--check, --diff, -v to -vvvv, --list-tasks, --list-hosts, --syntax-check and --limit <rk1>"
      else
        allowed="--check, --diff, -v to -vvvv, --list-tasks, --list-hosts and --syntax-check"
      fi
      echo "Only $allowed can follow --, not $1." >&2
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

exec ansible-playbook "$playbook" ${pass_args[@]+"${pass_args[@]}"} "${extra_args[@]}" \
  --extra-vars "$(jq -n --arg image "$image" '{rk1_image: $image}')"
