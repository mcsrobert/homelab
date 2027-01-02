#!/bin/bash
set -euo pipefail

# Armbian runs this hook inside the image chroot and bind-mounts userpatches/overlay at /tmp/overlay.

install -D -o root -g root -m 0644 /tmp/overlay/etc/default/armbian-ramlog /etc/default/armbian-ramlog
install -D -o root -g root -m 0644 /tmp/overlay/etc/default/armbian-zram-config /etc/default/armbian-zram-config
install -D -o root -g root -m 0644 /tmp/overlay/etc/ssh/sshd_config.d/00-hardening.conf /etc/ssh/sshd_config.d/00-hardening.conf
install -D -o root -g root -m 0440 /tmp/overlay/etc/sudoers.d/armbian /etc/sudoers.d/armbian
visudo -cf /etc/sudoers.d/armbian

# Armbian's first login needs passwords, so create the SSH-only user here and skip it.
rm -f /root/.not_logged_in_yet
useradd --create-home --shell /bin/bash --comment Armbian --user-group --groups sudo,systemd-journal armbian
install -d -o armbian -g armbian -m 0700 /home/armbian/.ssh
install -o armbian -g armbian -m 0600 /tmp/overlay/home/armbian/.ssh/authorized_keys /home/armbian/.ssh/authorized_keys
# "*" matches no password and replaces Armbian's 1234. A "!" lock would also refuse SSH keys if sshd ran without PAM.
usermod --password '*' root
usermod --password '*' armbian
systemctl enable systemd-networkd-wait-online.service

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends python3 python3-apt

# The published image must not carry host keys, so each node creates its own before sshd starts.
rm -f /etc/ssh/ssh_host_*
install -o root -g root -m 0644 /tmp/overlay/etc/systemd/system/ssh-host-keys.service /etc/systemd/system/ssh-host-keys.service
systemctl enable ssh-host-keys.service
