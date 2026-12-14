#!/usr/bin/env bash
# Usage: pull.sh ghcr.io/<owner>/armbian-turing-rk1:<tag>
# Verifies the published image's attestation, unpacks it and prints the raw image's path.
set -euo pipefail

repository=mcsrobert/homelab
workflow=$repository/.github/workflows/armbian-image-publish.yaml

if [[ $# -ne 1 || $1 != ghcr.io/* ]]; then
  echo "Usage: $(basename "$0") ghcr.io/<owner>/armbian-turing-rk1:<tag>" >&2
  exit 1
fi

name=${1%@*}
[[ ${name##*/} != *:* ]] || name=${name%:*}
digest=$(oras resolve "$1")
if [[ ! $digest =~ ^sha256:[0-9a-f]{64}$ ]]; then
  echo "Could not resolve $1 to a digest: $digest" >&2
  exit 1
fi

gh attestation verify "oci://$name@$digest" --repo "$repository" --signer-workflow "$workflow" >&2

cache=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/.build/images
dir=$cache/${digest#sha256:}
if [[ ! -e $dir/.complete ]]; then
  rm -rf "$dir"
  mkdir -p "$dir/download"
  oras pull --output "$dir/download" "$name@$digest" >&2
  tar -xf "$dir/download/turing-rk1.img.tar.xz" -C "$dir"
  rm -rf "$dir/download"
  touch "$dir/.complete"
fi
find "$cache" -mindepth 1 -maxdepth 1 ! -name "${digest#sha256:}" -exec rm -rf {} +

images=("$dir"/*_Turing-rk1_*.img)
if [[ ${#images[@]} -ne 1 || ! -f ${images[0]} ]]; then
  echo "Expected one raw Turing-rk1 .img in $dir." >&2
  exit 1
fi
echo "${images[0]}"
