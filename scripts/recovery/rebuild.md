# Rebuild the cluster

Not rehearsed yet. The sections match the steps of the
[Cluster path](README.md#cluster). If a check fails, stop there. Keep the
copies and isolate any started writers before retrying. Reverting a patch
cannot undo writes to a volume.

## 1. Get access and fence the old cluster

1. From a clean workstation without the NAS, phone or Vaultwarden, get into
   Git and Hetzner with the [offline kit](inventory.md#offline-access). Keep
   keys out of Git, logs and reports.
2. Match the age identities, OpenBao seal key and recovery material to the
   backups you will restore.
3. Make sure the old cluster cannot start again. Never run two writers against
   the same disks, NAS or archive.

## 2. Prepare the data

- **The NAS survived:** lock the newest Hyper Backup `cluster` version. It is the
  way back if the rebuild damages something on the NAS.
- **The NAS is lost too:** restore the shares to a new NAS, as in
  [step 2 of replacing the NAS](nas.md#2-restore-the-shares). Longhorn can only
  check the backups there once it runs, in step 4.

In both cases, copy the contents of the `garage` share to `recovery/garage` for
the scratch Garage, and export `recovery` as described under
[staging](longhorn.md#from-a-hyper-backup-version).

## 3. Bootstrap with every app on hold

1. From a fresh checkout, install the mise tools and run
   `mise run workspace-setup`. Before running any Ansible command (SOPS loads
   inventory on startup), place the age identity from step 1 at
   `~/.config/sops/age/keys.txt` (or override `SOPS_AGE_KEY_FILE` in
   `mise.local.toml`, since `mise.toml` sets it), load the SSH private key
   matching the Armbian image's provisioned key
   ([armbian/README.md](../../armbian/README.md)) on this workstation, and add
   the Turing Pi BMC password to Keychain (see
   [Flash an RK1](../../ansible/README.md#flash-an-rk1)).
2. With the old cluster fenced and its RK1 slots powered off, flash fresh OS
   images onto bare metal:
   - Flash the three RK1 servers to eMMC and move their root filesystems to
     NVMe using the fenced cold-bootstrap flash task (run with `-- --check`
     first to verify the image, BMC and safety checks):

     ```sh
     mise run ansible:bootstrap-rk1 <image>
     ```

   - Flash 64-bit Raspberry Pi OS Lite (`trixie`) onto `raspberrypi`'s USB
     drive using
     [the Raspberry Pi guide](../../ansible/README.md#reimage-the-raspberry-pi),
     leaving the ConBee II disconnected until
     [section 6](#6-restore-the-remaining-apps), and boot it. If this
     workstation knew the old Raspberry Pi SSH host key, remove it
     (`ssh-keygen -R 192.168.178.10 && ssh-keygen -R raspberrypi`), then verify
     and accept the new host key over SSH.
3. Configure all four nodes and cold-bootstrap k3s with the fenced bootstrap
   task (run with `-- --check` first to verify preconditions):

   ```sh
   mise run ansible:bootstrap
   ```

   This initializes `turingpi-rk1-1` with `--cluster-init` and a fresh
   passphrase, writes the new CA-bound token into
   `ansible/inventory/group_vars/k3s_cluster.sops.yaml`, joins the other
   servers and `raspberrypi`, converges `turingpi-rk1-1` to steady-state
   config, records `/etc/rancher/k3s/ansible-state` and verifies etcd quorum
   and node readiness. See
   [Cold cluster bootstrap](../../ansible/README.md#cold-cluster-bootstrap) if
   a step fails mid-run.
4. Check the new `homelab` kubeconfig context, node identities, disks, time
   and DNS, and that the nodes reach the NAS addresses and exports. Confirm
   `mise run ansible:site -- --check` reports no k3s restarts needed.
5. Run `mise run recovery:hold`. Append the printed entries **inside**
   `cluster-apps.spec.patches` in [ks.yaml](../../kubernetes/cluster/ks.yaml),
   keeping its substitution patch. Commit both the hold patches and the updated
   `ansible/inventory/group_vars/k3s_cluster.sops.yaml` and merge to `main`
   before starting Flux, or apps start before their data is back.
6. [Bootstrap Flux](../../kubernetes/bootstrap/README.md). Confirm the synced
   revision and that every child Kustomization is suspended. Namespaces and
   `cluster-meta` still reconcile.

From here on, release apps in stages. For each stage, run `recovery:hold` with
the names of all earlier stages plus the new ones, and replace only the
temporary entries in a reviewed PR. The task checks declared dependencies only,
so confirm that everything released is healthy before the next stage.

## 4. Release storage and restore OpenBao

1. Release the base components and confirm the Kyverno policies are active:

   ```sh
   mise run recovery:hold coredns prometheus-operator-crds gateway-api-crds \
     external-snapshotter-crds kyverno kyverno-policies
   ```

2. Add `longhorn`, `local-path-provisioner` and `cert-manager`. Keep
   `longhorn-jobs` on hold until the end, so nothing is written to the old
   backups. Confirm that the backup target is available, the expected backup IDs
   exist and cert-manager is ready.
3. [Find the OpenBao backup by its claim, restore it and create the PV and
   claim](app.md#volumes-with-a-generated-name). The claim must be Bound before
   releasing OpenBao, or it starts with an empty volume.
4. Make the changes in Git from [step 4 of the OpenBao section](app.md#openbao).
   Then release OpenBao, and verify that it unseals and has the existing data.
   Never initialize a new store over the restored one. Compare its policies and
   roles with the `initialize` block you removed, and add or update those that
   differ.
5. Check that OpenBao has every property that a `PushSecret` in Git writes under
   `generated/`. One is missing if the OpenBao backup is older than the app.
   Releasing the app would then create a new value that does not match its
   restored data. If a newer OpenBao backup has the value,
   [stop OpenBao](app.md#2-stop-the-app), delete the restored volume with its PV
   and claim, and repeat steps 3 and 4 with that backup. If none has it, data
   encrypted with it is lost, but a database password can be reset.
6. Release `external-secrets`, `external-secrets-stores` and
   `cert-manager-issuers`. Verify the store and ExternalSecret status without
   printing values.

Restore OpenBao's and every later production volume in the Longhorn UI, as in
[step 4 of restoring one app](app.md#4-restore-the-volume). That includes the
label for the nightly backup. Until Traefik and the login are released, open the
UI with the port-forward from [step 2](app.md#2-stop-the-app) there.

## 5. Restore Garage and Immich's database

First prove the copies with a scratch restore:

1. Release `cloudnative-pg` and `plugin-barman-cloud`.
2. Create `drill-meta` from the output of
   `mise run recovery:longhorn default BACKUP_ID`.
3. Start a [scratch Garage](garage.md) and restore the
   [scratch database](cnpg.md). Garage is only validated once that passes.
4. [Clean up](drill.md) the scratch database, Garage and volume.

Then restore production:

1. Release `keda` and `keda-add-ons-http`. Restore `garage-meta` under its
   original name and release Garage.
2. Hold Immich and set `suspend: true` on its `ScheduledBackup`.
3. In `cluster.yaml`, set `bootstrap.recovery` with the verified `backupID`,
   and `externalClusters` pointing to the old archive. Set the archiver
   plugin's `serverName` to a new, unused name.
4. Render the manifests and check them before releasing anything. Stop if the
   recovery fields are missing, because CNPG then creates an empty database, or
   if the archiver's destination matches the source.
5. Release `immich-cnpg`. Match the original media to the replay point and
   verify replication.
6. Once WAL lands in the new archive, take a
   [base backup](cnpg.md#returning-to-production). Resume the `ScheduledBackup`
   and start Immich only after it completes.

## 6. Restore the remaining apps

1. Restore each volume before releasing its app. Under the original name, the
   PVs in Git bind unchanged. For Habitica's database, [find the backup by
   its claim and create the PV and claim](app.md#volumes-with-a-generated-name).
2. Keep the Zigbee stick and MQTT bridges disconnected while the old cluster can
   still run.
3. Check login, media access, integrations and monitoring.
4. Put OpenBao's `initialize` block back and release `longhorn-jobs`. On a new
   NAS, enable the Hyper Backup schedules.
5. Remove the temporary patches in a final PR once every remaining workload is
   safe to start. Confirm fresh backups. Record gaps and elapsed time.
