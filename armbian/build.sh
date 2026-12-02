#!/usr/bin/env bash
set -euo pipefail

unset root_password user_password
root_password=${ROOT_PASSWORD-}
user_password=${USER_PASSWORD-}
unset ROOT_PASSWORD USER_PASSWORD

# renovate: datasource=git-refs depName=armbian/build packageName=https://github.com/armbian/build
armbian_build_ref=v26.11
armbian_build_commit=9785444db509fd962d4588a518bfba08038b840e

armbian_build_url=https://github.com/armbian/build
config=turing-rk1
keychain_service=rk1-armbian-k3s

armbian_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cache_dir=$armbian_dir/.build
src=$cache_dir/armbian-build
lock=$cache_dir/.lock
stamp=$cache_dir/.build-started
image_link=$cache_dir/$config.img
presets=userpatches/overlay/root/.not_logged_in_yet

# armbian-firstlogin sources the presets as shell and pipes each password through echo.
check_password() {
  if [[ -z $2 || $2 == *[[:cntrl:]\"\$\`\\]* || $2 =~ ^-[neE]+$ ]]; then
    echo "The $1 password is empty, contains a control character, \", \$, \` or \\, or is only echo options such as -n." >&2
    exit 1
  fi
}

# `security -w` prints a password with any byte outside printable ASCII as hex, which looks
# like a valid password. `-g` quotes it only when every byte is printable ASCII other than \.
keychain_password() {
  local out
  if ! out=$(security find-generic-password -s "$keychain_service" -a "$1" -g 2>&1 >/dev/null); then
    echo "$out" >&2
    return 1
  fi
  if [[ $out != 'password: "'?*'"' ]]; then
    echo "The $1 password in the $keychain_service Keychain item must be non-empty printable ASCII without \\." >&2
    return 1
  fi
  out=${out#'password: "'}
  printf '%s' "${out%'"'}"
}

mkdir -p "$cache_dir"
chmod 0700 "$cache_dir"
if ! mkdir "$lock" 2>/dev/null; then
  echo "Another build holds $lock. Remove it if no build is running." >&2
  exit 1
fi
trap 'rm -f "$src/$presets" "$stamp"; rmdir "$lock"' EXIT
rm -f "$image_link"

# shellcheck disable=SC2016
if [[ $(grep '^PRESET_ROOT_PASSWORD=' "$armbian_dir/$presets") != 'PRESET_ROOT_PASSWORD="$ROOT_PASSWORD"' ||
  $(grep '^PRESET_USER_PASSWORD=' "$armbian_dir/$presets") != 'PRESET_USER_PASSWORD="$USER_PASSWORD"' ]]; then
  echo "armbian/$presets must set each password once, to its \$ROOT_PASSWORD or \$USER_PASSWORD placeholder." >&2
  echo "Restore it if it was modified locally:" >&2
  echo "  git update-index --no-skip-worktree armbian/$presets" >&2
  echo "  git restore armbian/$presets" >&2
  exit 1
fi

[[ -n $root_password ]] || root_password=$(keychain_password root)
[[ -n $user_password ]] || user_password=$(keychain_password user)
check_password root "$root_password"
check_password user "$user_password"

echo "Using armbian/build $armbian_build_ref ($armbian_build_commit)"
[[ -d $src/.git ]] || git init -q "$src"
git -C "$src" config remote.origin.url "$armbian_build_url"
if ! git -C "$src" cat-file -e "$armbian_build_commit^{commit}" 2>/dev/null; then
  git -C "$src" fetch --depth=1 origin "$armbian_build_commit"
fi
git -C "$src" -c advice.detachedHead=false checkout -q --force --detach "$armbian_build_commit"

rsync -a --delete "$armbian_dir/userpatches/" "$src/userpatches/"
rm -f "$src/$presets"
# shellcheck disable=SC2016
(umask 077 && ROOT_PASSWORD=$root_password USER_PASSWORD=$user_password \
  envsubst '$ROOT_PASSWORD $USER_PASSWORD' <"$armbian_dir/$presets" >"$src/$presets")
unset root_password user_password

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
