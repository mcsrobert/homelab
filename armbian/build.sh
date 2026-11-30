#!/usr/bin/env bash
set -euo pipefail

# renovate: datasource=git-refs depName=armbian/build packageName=https://github.com/armbian/build
armbian_build_ref=v26.11
armbian_build_commit=9785444db509fd962d4588a518bfba08038b840e

config=turing-rk1
keychain_service=rk1-armbian-k3s

armbian_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cache_dir=$armbian_dir/.build
src=$cache_dir/armbian-build
presets=userpatches/overlay/root/.not_logged_in_yet

if [[ $(git -C "$armbian_dir" ls-files -v "$presets") == S* ]]; then
  echo "armbian/$presets is marked skip-worktree. Clear it first:" >&2
  echo "  git update-index --no-skip-worktree armbian/$presets" >&2
  echo "  git restore armbian/$presets" >&2
  exit 1
fi

password() {
  if [[ -n ${!1-} ]]; then
    printf '%s' "${!1}"
  else
    security find-generic-password -s "$keychain_service" -a "$2" -w
  fi
}

root_password=$(password ROOT_PASSWORD root)
user_password=$(password USER_PASSWORD user)
if [[ -z $root_password || -z $user_password ]]; then
  echo "Empty root or user password" >&2
  exit 1
fi

echo "Using armbian/build $armbian_build_ref ($armbian_build_commit)"
mkdir -p "$cache_dir"
[[ -d $src/.git ]] || git init -q "$src"
if ! git -C "$src" cat-file -e "$armbian_build_commit^{commit}" 2>/dev/null; then
  git -C "$src" fetch --depth=1 https://github.com/armbian/build "$armbian_build_commit"
fi
git -C "$src" -c advice.detachedHead=false checkout -q --force --detach "$armbian_build_commit"

rsync -a --delete "$armbian_dir/userpatches/" "$src/userpatches/"
trap 'rm -f "$src/$presets"' EXIT
rm -f "$src/$presets"
# shellcheck disable=SC2016
(umask 077 && ROOT_PASSWORD=$root_password USER_PASSWORD=$user_password \
  envsubst '$ROOT_PASSWORD $USER_PASSWORD' <"$armbian_dir/$presets" >"$src/$presets")
unset root_password user_password

stamp=$cache_dir/.build-started
touch "$stamp"
(cd "$src" && ./compile.sh build "$config" "$@")

images=()
while IFS= read -r image; do
  images+=("$image")
done < <(find "$src/output/images" -maxdepth 1 -type f -name '*.img' -newer "$stamp")
if [[ ${#images[@]} -ne 1 ]]; then
  echo "Expected one new image in $src/output/images, found ${#images[@]}" >&2
  exit 1
fi

ln -sfn "${images[0]}" "$cache_dir/$config.img"
echo "Image: $cache_dir/$config.img -> ${images[0]}"
