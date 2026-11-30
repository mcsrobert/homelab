#!/bin/bash
set -euo pipefail

# Armbian runs this hook inside the image chroot and bind-mounts userpatches/overlay at /tmp/overlay.

install -D -o root -g root -m 0644 /tmp/overlay/etc/default/armbian-zram-config /etc/default/armbian-zram-config
install -D -o root -g root -m 0644 /tmp/overlay/etc/ssh/sshd_config.d/00-hardening.conf /etc/ssh/sshd_config.d/00-hardening.conf
install -D -o root -g root -m 0440 /tmp/overlay/etc/sudoers.d/armbian /etc/sudoers.d/armbian
visudo -cf /etc/sudoers.d/armbian

install -d -o root -g root -m 0700 /root/.ssh
install -o root -g root -m 0644 /tmp/overlay/root/.ssh/maurice.pub /root/.ssh/maurice.pub

if [[ -f /tmp/overlay/root/.not_logged_in_yet ]]; then
    install -o root -g root -m 0600 /tmp/overlay/root/.not_logged_in_yet /root/.not_logged_in_yet
elif [[ -f /root/.not_logged_in_yet ]]; then
    chown root:root /root/.not_logged_in_yet
    chmod 0600 /root/.not_logged_in_yet
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends python3 python3-apt
