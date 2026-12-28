# Ansible

From the repository root, run `mise install`. It runs
`mise run ansible:install-collections` when Ansible or Python is installed. Run
that task yourself after changing `requirements.*` or if it warned.

Run `mise tasks ls | grep '^ansible:'` to find the cluster tasks in
[mise.toml](../mise.toml). The [inventory](./inventory/hosts.yaml) and
[group vars](./inventory/group_vars/) configure the nodes.

```bash
mise run ansible:site -- --check --diff
mise run ansible:upgrade-os -- --limit raspberrypi
```

## Fixed cluster token

Use the full existing k3s server token from
`/var/lib/rancher/k3s/server/token` on a server, including the CA hash and
`::server:` separator. Store it as the quoted `token` value using
`mise exec -- sops ansible/inventory/group_vars/k3s_cluster.sops.yaml` and
commit the encrypted file. Use the mise tasks for token validation.

## Rotate the cluster token

Run `mise run ansible:rotate-token` with the new SOPS age identity in
`SOPS_AGE_KEY_FILE` and a committed inventory file. It rotates the token on the
servers, then restarts every node one at a time. Commit the updated SOPS file
afterwards.

Etcd snapshots taken before rotation need the old token from Git history.
Commits from before the post-quantum age rollover are encrypted to the legacy
identity, so decrypt them with it. Keep a copy of the old token next to any
snapshot that still needs it.

Before restoring a snapshot with `k3s server --cluster-reset`, remove
`server:` from `/etc/rancher/k3s/config.yaml` on the restore server.

`ansible:site` restarts k3s only on nodes where its version, configuration or
service files changed. Force a restart with
`mise run ansible:site -- -e k3s_force_restart=true`, for example after all
servers were down at once: that restores embedded registry peering, because k3s
checks for peers only at startup.

## Flash an RK1

Both RK1 tasks erase eMMC and NVMe. Pass the published image as
`ghcr.io/mcsrobert/armbian-turing-rk1:<tag>`, or the `*_Turing-rk1_*.img` from
`mise run armbian:build`, and run Ansible on a Mac with `tpi` on PATH. Add the
BMC password to Keychain with
`security add-generic-password -s turingpi-bmc -a root -w`.
Get the certificate fingerprint over a trusted connection and set
`turingpi_bmc_sha256` in [turingpi_rk1.yaml](./inventory/group_vars/turingpi_rk1.yaml).
Check the pin again after BMC firmware updates.

```bash
printf '' | openssl s_client -connect turingpi.local:443 |
  openssl x509 -outform DER | shasum -a 256
```

Use `mise run ansible:flash-rk1 <node> <image>` for a module already removed
from Kubernetes, Longhorn and etcd. Use `-- --check` to run the preflight
checks without flashing.

## Rebuild a node

Use `mise run ansible:reimage-rk1 <node> <image>` to remove, flash and rejoin
one RK1 server in a healthy cluster. Use `-- --check` for preflight checks.

If the preflight reports a strict-local Longhorn volume or a `local-path`
volume, annotate the node with `ansible.home.arpa/rk1-reimage-cordon=true`,
cordon it and move the workload before rerunning. For CloudNativePG, switch
over if the instance is primary, then use
`kubectl cnpg destroy -n <namespace> <cluster> <instance>`.

If the node is NotReady without the `ansible.home.arpa/rk1-reimage-drained`
marker, bring it back before rerunning. If it cannot come back, verify etcd
quorum and recover or relocate affected Longhorn replicas before removing
the node manually. Follow [Flash an RK1](#flash-an-rk1), then run
`mise run ansible:site -- --limit <node>` to rejoin it.

Once `site.yaml` has rejoined the node, finish the Longhorn and workload
readiness checks by hand. A rerun would remove the node again.

## Choose an RK1's kernel

`rk1_kernel` in the [inventory](./inventory/hosts.yaml) selects Rockchip's
kernel (`vendor`, the default) or Armbian's mainline kernel (`current`). Change
it, then run `mise run ansible:upgrade-os -- --limit <node>`. That drains the
node, reboots it into the other kernel and then removes the old one. The image
always contains `vendor`, so do the same after reimaging a node that uses
`current`.

Only `vendor` has the drivers for Jellyfin's hardware transcoding and Immich's
RKNN. Keep at least one node on it.

If the playbook is interrupted while it installs packages, do not reboot the
node. Run `sudo dpkg --configure -a` on it, then run the playbook again.

If the node does not boot after a switch, the old kernel is still on its eMMC.
An upgrade within `vendor` or `current` replaces the old kernel, so a node that
does not boot after that needs a reimage. To go back after a switch:

1. On the BMC, [mount the eMMC](https://docs.turingpi.com/docs/tpi-accessing-nodes-filesystems)
   with `tpi advanced msd --node <slot>` and `mount /dev/sda1 /mnt`.
2. In `/mnt/boot`, point the `Image`, `dtb` and `uInitrd` links back at the old
   kernel's files.
3. In `/mnt/boot/armbianEnv.txt`, delete the `serialcon` line for `vendor` or
   set `serialcon=ttyS0` for `current`.
4. Unmount it and power-cycle the node.
5. Change `rk1_kernel` back and run the playbook again. It uncordons the node and
   removes the kernel that did not boot.

## Reimage the Raspberry Pi

Use `mise run ansible:reimage-rpi` to drain, shut down and remove `raspberrypi`,
pause while you flash 64-bit Raspberry Pi OS Lite (`trixie`) onto its USB drive,
and rejoin it with `site.yaml`. Use `-- --check` for preflight checks.

Configure the image in Raspberry Pi Imager with hostname `raspberrypi`, user
`maurice`, SSH public-key authentication and password authentication disabled.
While the Pi is down, `zigbee2mqtt` stays pending (ConBee II dongle) and
`blocky` runs with one replica on the Turing Pi nodes.

If `site.yaml` fails after the node has left the cluster, fix the issue, verify
Longhorn setting `create-default-disk-labeled-nodes` is still `true`, and
rejoin it with `mise run ansible:site -- --limit raspberrypi`. Once rejoined,
confirm `raspberrypi` has no `node.longhorn.io/create-default-disk` label and
zero Longhorn disks, and finish any remaining readiness checks by hand instead
of rerunning `ansible:reimage-rpi`.
