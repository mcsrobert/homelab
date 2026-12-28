#!/usr/bin/env bash
# Build ort-rocket for the vendor NPU driver and fetch the models and photos.
set -euo pipefail

scripts=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cd "${WORK:-/work}"

checkout() {
  git init -q "$1"
  git -C "$1" fetch -q --depth 1 "https://github.com/gregordinary/$1" "$2"
  git -C "$1" checkout -q --detach FETCH_HEAD
}
checkout ort-rocket 72fc4e4f17c6629b244e795ddc7d83224e97762a
checkout rknpu-submit 19fdd922d60e2ed7d636b986d10d8424d99d3ef0
checkout rocket-userspace b53e6d7f0b2dbea215f02eabbbb10307291f6651

python3 -m venv venv
venv/bin/pip install --quiet --no-cache-dir --no-deps --only-binary :all: --require-hashes \
  --requirement "$scripts/requirements.txt"

venv/bin/cmake -S rknpu-submit -B build-rknpu -DCMAKE_BUILD_TYPE=Release \
  -DROCKETNPU_INCLUDE_DIR="$PWD/rocket-userspace/include"
venv/bin/cmake --build build-rknpu -j 4
venv/bin/cmake -S ort-rocket -B build -DCMAKE_BUILD_TYPE=Release \
  -DROCKETNPU_DIR="$PWD/rocket-userspace" \
  -DROCKETNPU_PROVIDER=external \
  -DROCKETNPU_PROVIDER_LIB="$PWD/build-rknpu/librknpu-submit.a"
venv/bin/cmake --build build --target ort_rocket -j 4

while read -r sha path url; do
  mkdir -p "$(dirname "$path")"
  curl -fsSL --retry 5 --retry-all-errors --output "$path" "$url"
  sha256sum --check <<<"$sha  $path"
done <"$scripts/downloads.txt"

mkdir images
tar -xzf images.tgz -C images
rm images.tgz
venv/bin/python -I "$scripts/convert.py" ViT-*/visual
