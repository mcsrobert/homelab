#!/usr/bin/env bash
# Usage: sudo smoke-test.sh <image>
# shellcheck disable=SC2329 # check calls the helpers.
set -euo pipefail

if [[ $# -ne 1 || $EUID -ne 0 ]]; then
  echo "Usage: sudo $(basename "$0") <image>" >&2
  exit 1
fi

overlay=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/userpatches/overlay
root=$(mktemp -d)
loop=$(losetup --find --show --partscan --read-only "$1")
trap 'umount "$root" 2>/dev/null || true; losetup -d "$loop"; rmdir "$root"' EXIT
mount -o ro "${loop}p1" "$root"

failed=0
check() {
  local name=$1
  shift
  if "$@"; then
    echo "ok: $name"
  else
    echo "FAILED: $name" >&2
    failed=1
  fi
}
password() { awk -F: -v user="$1" '$1 == user { print $2 }' "$root/etc/shadow"; }
none() { ! compgen -G "$1" >/dev/null; }
mode() { stat -c '%u %a' "$root/home/armbian/$1"; }
# shellcheck disable=SC2016
serial_console() {
  grep -q 'setenv serialcon "ttyS9"' "$root/boot/boot.scr" &&
    grep -q 'console=${serialcon},115200' "$root/boot/boot.scr"
}
uid=$(awk -F: '$1 == "armbian" { print $3 }' "$root/etc/passwd")

check "armbian is a user" test -n "$uid"
check "armbian is in sudo" grep -Eq '^sudo:.*[:,]armbian(,|$)' "$root/etc/group"
check "root has no password" test "$(password root)" = '*'
check "armbian has no password" test "$(password armbian)" = '*'
check "armbian has the authorized key" cmp -s "$overlay/home/armbian/.ssh/authorized_keys" "$root/home/armbian/.ssh/authorized_keys"
check "armbian owns its .ssh directory" test "$(mode .ssh)" = "$uid 700"
check "armbian owns its authorized keys" test "$(mode .ssh/authorized_keys)" = "$uid 600"
check "armbian can sudo without a password" cmp -s "$overlay/etc/sudoers.d/armbian" "$root/etc/sudoers.d/armbian"
check "sshd is hardened" cmp -s "$overlay/etc/ssh/sshd_config.d/00-hardening.conf" "$root/etc/ssh/sshd_config.d/00-hardening.conf"
check "no first login presets" test ! -e "$root/root/.not_logged_in_yet"
check "no console autologin" none "$root/etc/systemd/system/*getty@*.service.d/override.conf"
check "no SSH host keys" none "$root/etc/ssh/ssh_host_*"
check "SSH host keys are created at boot" test -L "$root/etc/systemd/system/ssh.service.wants/ssh-host-keys.service"
check "firstrun keeps the host keys" grep -qx 'OPENSSHD_REGENERATE_HOST_KEYS=false' "$root/etc/default/armbian-firstrun"
check "serial console is ttyS9 at 115200" serial_console

exit "$failed"
