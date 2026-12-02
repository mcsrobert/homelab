# Ansible

A collection a playbooks to manage the cluster. Wraps around the amazing
[k3s_ansible](https://github.com/k3s-io/k3s-ansible/) for most of work.

## How to install

Ansible is installed by [mise](https://mise.jdx.dev) (see the root
[mise.toml](../mise.toml)). It uses a private Python 3.14 runtime because
[ansible-core 2.21 supports Python 3.12-3.14](https://docs.ansible.com/projects/ansible/latest/reference_appendices/release_and_maintenance.html#ansible-core-support-matrix),
independently of the project's default Python. Mise 2026.10.25 or newer manages
this tool-specific runtime without changing Python for other tools.

Before you can run the playbooks, install Ansible and the required
controller-side Python dependencies and collections. Run both commands again
after pulling changes to Ansible's version or interpreter:

```bash
mise install
mise run install-ansible-collections
```

This also runs as part of `mise run setup`. Run it again after upgrading Ansible
to install the dependencies into the new Ansible environment. Collections
install into `ansible/.ansible/collections`. Ansible still searches the default
`~/.ansible/collections` and `/usr/share/ansible/collections` after it.

## How to run

The [playbooks/](./playbooks/) directory contains the playbooks. Run them
through the mise tasks in the root [mise.toml](../mise.toml), which pass the
options they need:

| Task                            | Runs                                                         |
| ------------------------------- | ------------------------------------------------------------ |
| `mise run ansible-site`         | `playbooks/site.yaml --forks=1`                              |
| `mise run ansible-upgrade-os`   | `playbooks/apt_upgrade.yaml`                                 |
| `mise run ansible-upgrade-k3s`  | `playbooks/upgrade.yaml`                                     |
| `mise run ansible-rotate-token` | `playbooks/rotate-token.yaml`, then `k3s.orchestration.site` |
| `mise run ansible-flash-rk1`    | `playbooks/rk1_flash.yaml` for one RK1 outside the cluster   |
| `mise run ansible-reimage-rk1`  | `playbooks/rk1_reimage.yaml` for one RK1 server              |

Arguments after `--` are passed on to `ansible-playbook`, for example:

```bash
mise run ansible-site -- --check --diff
mise run ansible-upgrade-os -- --limit raspberrypi
```

| Upgrade     | How                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ----------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| k3s         | Bump `k3s_version` in [group_vars/k3s_cluster.yaml](./inventory/group_vars/k3s_cluster.yaml) (Renovate does this), then run `mise run ansible-upgrade-k3s`. It upgrades the servers one at a time, then the agents.                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| OS packages | `mise run ansible-upgrade-os` upgrades one node at a time and drains and reboots a node when a kernel package was installed since its last boot, or when `/var/run/reboot-required` or the fan playbook's `/run/rk1-fan-reboot-required` exists. It drains and uncordons the node from the controller, using the `cluster_context` context in `~/.kube/config`, and stops before the first node when that context cannot reach the cluster. Before draining a node and before moving on to the next one, it waits for Longhorn volumes and for every Deployment, StatefulSet and CloudNativePG cluster to be ready, and stops if they do not recover. |
| kube-vip    | The image is pinned in [kube-vip.yaml.j2](./playbooks/templates/kube-vip.yaml.j2) (Renovate bumps it). Run `mise run ansible-site`, or `ansible-playbook playbooks/kube-vip.yaml` from this directory. It updates one server at a time and waits for the API server to answer on the VIP before it moves on.                                                                                                                                                                                                                                                                                                                                          |

The OS upgrade marks the cordons it sets. Before it upgrades any node, a rerun
after an interrupted run uncordons every node that still carries the marker
once that node is Ready, even when `--limit` leaves it out. It leaves cordons
you set yourself alone, and stops before draining a node you cordoned:
Longhorn does not restart its instance manager there, and pods that need the
node's replicas or devices could not run anywhere else. When a step fails, it uncordons
the node only if the node is Ready, then stops. The old
drain venv in `/opt/ansible_venv` on the servers is no longer used and can be
deleted by hand.

## Inventory and fixed cluster token

[Inventory](./inventory/hosts.yaml) retains the `k3s_cluster`, `server` and
`agent` groups. Hardware groups `turingpi_rk1` and `raspberry_pi` set SSH users.
Variables live in adjacent `inventory/group_vars/` so collection playbooks also
load them. `server.yaml` holds server configuration; `k3s_cluster.yaml` holds
shared settings and the Renovate-managed version.

Before running any local playbook, preserve the existing cluster token:

1. On turingpi-rk1-1, run `sudo cat /var/lib/rancher/k3s/server/token`
   privately. Use the **full** `K10...::server:...` string, including the
   cluster CA hash. K3s accepts this secure format for joining the existing
   cluster; do not replace it with a new secret or strip the prefix.
2. From the repository root, run
   `mise exec -- sops ansible/inventory/group_vars/k3s_cluster.sops.yaml`.
   In the editor replace the sample content with a single YAML `token` key whose
   quoted value is the full token. Save and exit; commit only the encrypted
   file. The dedicated creation rule encrypts every value in `*.sops.yaml`
   files under `inventory/group_vars/` and `inventory/host_vars/`, preserving
   Kubernetes rules.
3. Test with `mise run ansible-site -- --check --diff`, then
   `mise run ansible-site -- --check --diff --limit raspberrypi`.

The `community.sops.sops` vars plugin reads `*.sops.yaml` alongside ordinary
inventory vars, including for collection playbooks. It needs `sops` on PATH;
mise provides it and sets `SOPS_AGE_KEY_FILE` to the controller's age key file.
The playbooks that install, upgrade or rotate k3s (site, upgrade,
rotate-token) fail before contacting nodes when the token is missing or invalid.
Calling `k3s.orchestration.site` or `k3s.orchestration.upgrade` directly
bypasses that assertion: use the mise tasks. Never publish
`ansible-inventory --list` output after adding the encrypted token: it can
include decrypted values.

[Token formats](https://docs.k3s.io/cli/token) distinguish secure tokens from
short passwords: a brand-new cluster with self-signed CAs must initially use a
short token because its CA hash does not yet exist. This runbook preserves an
existing cluster, rather than bootstrapping a new one.

## Rotate the cluster token

```bash
mise run ansible-rotate-token
```

The task keeps the CA hash of the current token and generates a new passphrase.
It writes the new token to `k3s_cluster.sops.yaml` before anything touches the
nodes, runs [`k3s token rotate`](https://docs.k3s.io/cli/token#rotate) on the
first server and then `k3s.orchestration.site --forks=1`, which writes the new
token to every node and restarts the servers one at a time, then the agents.
Commit the updated SOPS file afterwards.

If the rotation itself fails, the file holds the new token while the servers
may still use the old one; the task prints how to restore it. Etcd snapshots
taken before a rotation need the old token to restore. It stays in the git
history of the encrypted file.

## Flash an RK1

`mise run ansible-flash-rk1 <node> <image>` installs a fresh Armbian image on
an RK1 that is no longer a Kubernetes node, Longhorn node or etcd member.
`<image>` is the `*_Turing-rk1_*.img` that
`mise run armbian-build` links to, with both GPT headers intact. The playbook
first checks that the `cluster_context` context has the other servers Ready at
their inventory IPs and no node at this RK1's address, and reads the etcd
member list on the first other server in the inventory.

The playbook reaches the BMC through
[scripts/tpi.sh](./scripts/tpi.sh), which runs
[`tpi`](https://github.com/turing-machines/tpi) against the address
`turingpi_bmc_host` resolved to at the start of the run. Before each call it
checks that the BMC presents the certificate pinned in `turingpi_bmc_sha256`
(`tpi` accepts any certificate), and reads the password of
`turingpi_bmc_user` from the macOS Keychain into `tpi`'s environment only.
These settings live in
[group_vars/turingpi_rk1.yaml](./inventory/group_vars/turingpi_rk1.yaml).
Store the login once:

```bash
security add-generic-password -s turingpi-bmc -a root -w
```

Read the certificate's SHA-256 once over a path you trust, for example with
the Mac plugged straight into the Turing Pi and nothing else on that link:

```bash
printf '' | openssl s_client -connect turingpi.local:443 |
  openssl x509 -outform DER | shasum -a 256
```

On the BMC itself, the same hash is
`sed '/-----/d' /etc/ssl/certs/bmcd_cert.pem | base64 -d | sha256sum`.

Put the hash in `turingpi_bmc_sha256`. A BMC firmware update can replace the
certificate; read it again after one.

Modules flashed from one image look alike over SSH, so before it flashes and
again before it wipes the NVMe, the playbook proves the slot: it writes a
random nonce to the node's serial console (the `ttyS*` entry in
`/proc/consoles`) over SSH and requires `tpi uart get` for that slot to show
it. If the node does not answer SSH before the flash, the BMC must report the
slot off and nothing may answer SSH at its address.

The playbook shuts the node down, has the BMC write the image to its eMMC and
power it on, then waits for Armbian's first login to create the `armbian` user.
It removes the node's name and IP from `~/.ssh/known_hosts` and trusts the
first ED25519 host key that accepts that login, and prints its fingerprint.
Armbian generates the host keys on first boot, so there is no earlier copy to
compare against. To check it, read it on the node's serial console:

```bash
tpi uart set --node <slot> --cmd 'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub'
tpi uart get --node <slot>
```

Before it touches the NVMe, the playbook proves the slot again, requires `/`
on the eMMC with `/boot` on the same filesystem, and waits until first login
has deleted `/root/.not_logged_in_yet`, which holds the preset passwords. It
then waits for NTP to synchronise the clock and stops if the wait expires.
It does what `armbian-install` does for boot from eMMC and system on NVMe:
one ext4 partition on the NVMe, two passes copying `/` with Armbian's
excludes, an fstab that binds the eMMC's `/boot`, and `rootdev` in the eMMC's
`armbianEnv.txt`. It reboots and checks that `/` is on NVMe.
After `--`, the task passes only `--check`, `--diff`, `-v` to `-vvvv`,
`--list-tasks`, `--list-hosts` and `--syntax-check` on to `ansible-playbook`,
so options such as `-i`, `-e`, `--tags` or `--step` cannot bypass the checks.
With `-- --check` the playbook runs only the checks.

## Rebuild a node

When configuring the replacement, the package refresh retries if another
APT process holds the lock. It reports repository errors and continues if
another repository refreshed successfully. A failed refresh of every
repository or an unavailable required package stops the run.

`mise run ansible-reimage-rk1 <node> <image>` reinstalls one RK1 server
without losing etcd quorum or Longhorn data, using the BMC setup from
[Flash an RK1](#flash-an-rk1). As there, only `--check`, `--diff`, `-v` to
`-vvvv`, `--list-tasks`, `--list-hosts` and `--syntax-check` can follow `--`.

1. It refuses to start unless the cluster is fully healthy:
   - the etcd member list on the first other server has exactly the three servers,
     none a learner, and the other members report a leader and no alarms and
     have an active peer connection to each other;
   - every other RK1 is a Ready, schedulable Longhorn node with schedulable
     disks, and no Longhorn volume is faulted or, while the node is Ready,
     degraded;
   - no other node carries a reimage or `apt-upgrade-cordon` marker, and the
     node itself is not cordoned without the reimage marker;
   - the `cluster_context` context uses the API server VIP.

   A surviving server checks the Debian package repositories for the image's
   release, the Mali package and the k3s installer, checksum and ARM64
   binary. The download checks also run in check mode and when the Node
   is already gone.

   It also refuses a node that holds a strict-local Longhorn volume, since
   Longhorn cannot move one. Cordon the node with
   `kubectl annotate node <node> ansible.home.arpa/rk1-reimage-cordon=true`
   and `kubectl cordon <node>`, move the workload off it, and rerun. For a
   CloudNativePG instance, switch over if it is the primary and run
   `kubectl cnpg destroy -n <namespace> <cluster> <instance>`. Any other
   strict-local volume loses its data when you delete its PVC and pod.
2. It cordons the node with the `ansible.home.arpa/rk1-reimage-cordon` marker,
   requests Longhorn eviction and waits until each volume with a replica on
   the node has as many usable replicas on the other nodes as they can hold:
   a 3-replica volume keeps its third replica on the node, since no other node
   may take it. A replica of an attached volume counts only while its engine
   has it in `RW` mode, and only one per node counts. It drains the node,
   checks etcd and the replicas again, adds the
   `ansible.home.arpa/rk1-reimage-drained` marker and saves an etcd snapshot
   named `pre-reimage-<node>` on the first other server.
3. It proves the slot over the serial console as the flash does, then shuts
   the node down, powers it off through the BMC and deletes its Node, which
   makes k3s remove its etcd member and node password. A node that does not
   answer SSH is not powered off: the BMC must already report its slot off and
   nothing may answer at its address. Once the member is gone, it deletes the
   replicas left on the node and its Longhorn node, so the wiped disk comes
   back as a new default disk.
4. It runs `rk1_flash.yaml` and `site.yaml` for the node. If the running fan
   curve differs from the configured one, the fan playbook reboots the fresh
   node and verifies the curve before k3s is installed. An existing k3s
   installation or data directory defers any fan reboot to the OS upgrade.
5. It waits for the node to be a Ready etcd voter, lets Longhorn schedule on
   it and waits for the replicas to rebuild and the workloads.

If a step fails while the node is Ready, the playbook restores Longhorn
scheduling, uncordons the node and removes its markers. A rerun starts over
with a Ready node, continues with a NotReady node only if it carries the
drained marker and an off slot, and goes straight to the Longhorn cleanup and
the flash once the Node is gone. Do not rerun once `site.yaml` has rejoined
the node: the rerun would take it out again. Finish the remaining waits by
hand instead.

Any RK1 server can be rebuilt in the existing inventory order. The playbook
requires the API VIP as the join address before flashing, and k3s uses it
with the fixed token to join on an empty disk, including on the first server.
To rebuild by hand, take the node out of the cluster, reinstall the OS and
run `mise run ansible-site -- --limit <node>`.

To bootstrap a genuinely new cluster, remove `server:` from the first
server's config because there is no cluster to join yet. Use a separate
bootstrap plan and token handling for that initial install.

To restore an etcd snapshot with `k3s server --cluster-reset`, first remove
`server:` from `/etc/rancher/k3s/config.yaml` on the server you restore on;
k3s refuses the reset while it is set. The next `site.yaml` run puts it back.

After all servers were down at once, run `mise run ansible-site`. k3s's
embedded registry asks the join address for peers only once at startup and
stays off if no server answers yet; the run restarts k3s on one server at a
time. Until then, nodes pull images from the upstream registries.
