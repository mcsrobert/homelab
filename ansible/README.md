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
`mise run ansible:site -- -e k3s_force_restart=true`.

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

## Cold cluster bootstrap

The operational playbooks (`ansible:site`, `ansible:flash-rk1`,
`ansible:reimage-rk1`) assume a running cluster and a fixed CA-bound token in
`k3s_cluster.sops.yaml`. To build a brand-new cluster from bare metal (as in
[Rebuild the cluster](../scripts/recovery/rebuild.md)), use the fenced cold
bootstrap tasks instead:

1. Before running any Ansible task (SOPS decrypts inventory at load time), place
   the SOPS age identity at `~/.config/sops/age/keys.txt` (or override
   `SOPS_AGE_KEY_FILE` in `mise.local.toml`, since `mise.toml` sets it), ensure
   the SSH private key matching the Armbian image's authorized key
   ([armbian/README.md](../armbian/README.md)) is loaded on the workstation, and
   add the Turing Pi BMC password to Keychain (see [Flash an RK1](#flash-an-rk1)).
2. Fence and power off the old cluster, then flash the three RK1 servers onto
   eMMC and move their root filesystems to NVMe:

   ```bash
   mise run ansible:bootstrap-rk1 <image>
   ```

   Pass `-- --check` first to run the image, BMC and safety checks without
   flashing, or `-- --limit <node>` to resume a single slot.
3. Flash 64-bit Raspberry Pi OS Lite (`trixie`) onto `raspberrypi`'s USB drive
   as in [Reimage the Raspberry Pi](#reimage-the-raspberry-pi) and boot it. If
   your workstation still trusts the old Raspberry Pi SSH host key, remove it
   (`ssh-keygen -R 192.168.178.10 && ssh-keygen -R raspberrypi`), then verify
   and accept the freshly generated host key over SSH before running Ansible.
4. Configure all four nodes and bootstrap k3s:

   ```bash
   mise run ansible:bootstrap
   ```

   Both tasks prompt for confirmation via `mise` (direct `ansible-playbook` runs
   require `-e confirm_cold_bootstrap=true`) and refuse to run if the
   control-plane API VIP accepts any connection during a 5-second probe, or if
   any server has an active `k3s` service or `/var/lib/rancher/k3s/server/db/etcd`
   (unreachable servers during RK1 flashing are accepted only when the BMC
   confirms their slots are powered off). `ansible:bootstrap` initializes
   `turingpi-rk1-1` with `--cluster-init` and a fresh passphrase, captures the
   CA-bound token into `ansible/inventory/group_vars/k3s_cluster.sops.yaml`,
   then runs `playbooks/k3s.yaml` to join the remaining servers and
   `raspberrypi`, converge `turingpi-rk1-1` onto steady-state config, record
   `/etc/rancher/k3s/ansible-state` and verify all nodes are Ready. Commit
   `ansible/inventory/group_vars/k3s_cluster.sops.yaml` afterwards.

If `ansible:bootstrap` fails after k3s files (`/usr/local/bin/k3s`,
`/etc/rancher/k3s/config.yaml`, or etcd state) have been written to
`turingpi-rk1-1`, do not rerun it: the safety fence blocks a second run. (The
k3s roles run with `no_log: true` so the cluster token cannot leak in `--diff`
or verbose output; check `journalctl -u k3s` or `journalctl -u k3s-agent` on
the affected node if a start fails.)

- If `k3s_cluster.sops.yaml` was already updated, fix the issue and finish with:

  ```bash
  mise run ansible:site -- --limit 'server[1:],agent'
  mise run ansible:site -- --tags all,kubeconfig -e k3s_require_etcd_quorum=true
  KUBECONFIG="$HOME/.kube/config" kubectl --context homelab wait \
    --for=create --for=condition=Ready --timeout=300s \
    node/turingpi-rk1-1 node/turingpi-rk1-2 node/turingpi-rk1-3 \
    node/raspberrypi
  ```

  (Using `all,kubeconfig` ensures kubeconfig fetch/merge runs even if an earlier
  copy task already wrote the remote file.)
- If it failed before `k3s_cluster.sops.yaml` was updated and
  `/var/lib/rancher/k3s/server/token` exists on `turingpi-rk1-1`, either copy
  that token into SOPS per [Fixed cluster token](#fixed-cluster-token) and
  finish with the commands above, or power off `turingpi-rk1-1` and reflash it
  with `mise run ansible:bootstrap-rk1 <image> -- --limit turingpi-rk1-1`. If
  k3s never started and no server token exists, reflash `turingpi-rk1-1`.
