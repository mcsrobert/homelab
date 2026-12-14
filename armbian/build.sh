#!/usr/bin/env bash
set -euo pipefail

# renovate: datasource=git-refs depName=armbian/build packageName=https://github.com/armbian/build
armbian_build_ref=v26.11
armbian_build_commit=9785444db509fd962d4588a518bfba08038b840e

armbian_build_url=https://github.com/armbian/build
config=turing-rk1

armbian_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cache_dir=$armbian_dir/.build
src=$cache_dir/armbian-build
lock=$cache_dir/.lock
stamp=$cache_dir/.build-started
image_link=$cache_dir/$config.img

mkdir -p "$cache_dir"
chmod 0700 "$cache_dir"
if ! mkdir "$lock" 2>/dev/null; then
  echo "Another build holds $lock. Remove it if no build is running." >&2
  exit 1
fi
trap 'rm -f "$stamp"; rmdir "$lock"' EXIT
rm -f "$image_link"

echo "Using armbian/build $armbian_build_ref ($armbian_build_commit)"
[[ -d $src/.git ]] || git init -q "$src"
git -C "$src" config remote.origin.url "$armbian_build_url"
if ! git -C "$src" cat-file -e "$armbian_build_commit^{commit}" 2>/dev/null; then
  git -C "$src" fetch --depth=1 origin "$armbian_build_commit"
fi
git -C "$src" -c advice.detachedHead=false checkout -q --force --detach "$armbian_build_commit"

rsync -a --delete "$armbian_dir/userpatches/" "$src/userpatches/"
touch "$stamp"
(cd "$src" && ./compile.sh build "$config" "$@")

images=()
while IFS= read -r image; do
  images+=("$image")
done < <(find "$src/output/images" -type f -name '*_Turing-rk1_*.img' -newer "$stamp")
if [[ ${#images[@]} -ne 1 ]]; then
  echo "Expected one new raw Turing-rk1 .img under $src/output/images, found ${#images[@]}." >&2
  echo "A BOARD= override builds another board, and options such as COMPRESS_OUTPUTIMAGE or MAKE_FOLDERS change which images the build leaves there." >&2
  exit 1
fi

ln -sfn "${images[0]}" "$image_link"
echo "Image: $image_link -> ${images[0]}"
