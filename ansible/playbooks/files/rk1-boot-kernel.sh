#!/bin/bash
# Usage: rk1-boot-kernel.sh <branch>-<family>, such as vendor-rk35xx
# Boots an installed Armbian kernel next. Changes nothing unless that kernel is complete.
set -euo pipefail

read -r status release < <(dpkg-query -W -f='${db:Status-Status} ${Armbian-Kernel-Version-Family}\n' "linux-image-$1")
if [[ $status != installed || $release != *-"$1" ]]; then
  echo "linux-image-$1 is not completely installed (status: $status)." >&2
  exit 1
fi

cd /boot
for file in armbianEnv.txt "vmlinuz-$release" "uInitrd-$release" "dtb-$release/rockchip/rk3588-turing-rk1.dtb"; do
  if [[ ! -s $file ]]; then
    echo "/boot/$file is missing." >&2
    exit 1
  fi
done

link() {
  if [[ $(readlink "$1") != "$2" ]]; then
    ln -sfT "$2" "$1"
    echo "$1 -> $2"
  fi
}
link Image "vmlinuz-$release"
link uInitrd "uInitrd-$release"
link dtb "dtb-$release"

# UART9 is ttyS9 on the vendor kernel, the boot script's default, and ttyS0 on mainline.
case $1 in
  vendor-*) console= ;;
  *) console=serialcon=ttyS0 ;;
esac
if [[ $(grep '^serialcon=' armbianEnv.txt || true) != "$console" ]]; then
  {
    grep -v '^serialcon=' armbianEnv.txt
    [[ -z $console ]] || echo "$console"
  } >armbianEnv.txt.new
  mv armbianEnv.txt.new armbianEnv.txt
  echo "armbianEnv.txt: ${console:-no serialcon}"
fi
