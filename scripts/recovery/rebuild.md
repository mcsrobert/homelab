# Rebuild the cluster

Not rehearsed yet. The sections match the steps of the
[Cluster path](README.md#cluster). If a check fails, stop there. Keep the
copies and isolate any started writers before retrying. Reverting a patch
cannot undo writes to a volume.

For a rehearsal, use a separate repository and network. Block production peers,
webhooks, DNS updates and backup targets, and point the bootstrap Flux instance
at that repository.

## 1. Get access and fence the old cluster

1. From a clean workstation without the NAS, phone or Vaultwarden, get into
   Git and Hetzner with the [offline kit](inventory.md#offline-access). Keep
   keys out of Git, logs and reports.
2. Match the age identities, OpenBao seal key and recovery material to the
   backups you will restore.
3. Make sure the old cluster cannot start again. Never run two writers against
   the same disks, NAS or archive.

## 2. Prepare the data

- **The NAS survived:** protect its existing copies before connecting a
  replacement cluster.
- **The NAS is lost too:** set up replacement storage and restore the share
  permissions. Stage `longhorn`, `garage` and `immich` from one locked
  `cluster` version, following [the staging checks](longhorn.md).

Keep the staged copy separate from writable production targets.

Desktop recovery is an optional extra test. Download one complete task folder,
open it with Hyper Backup Explorer using the offline password or key, restore a
known file and compare its checksum with the original.

## 3. Bootstrap with every app on hold

1. From a fresh checkout, install the mise tools and run workspace-setup.
   Rebuild the nodes and k3s with [Ansible](../../ansible/README.md). Check the
   new context, node identities, disks, time and DNS, and that the nodes reach
   the NAS addresses and exports. Do not start Flux against normal `main`.
2. Point `instance.sync.url`, `ref` and `path` in the
   [Flux instance values](../../kubernetes/apps/flux-system/flux-operator/instance/helm-values.yaml)
   at the fenced recovery repository, in both the bootstrap checkout and that
   repository. Check them again before releasing `flux-instance`.
3. Run `mise run recovery:hold`. Append the printed entries **inside**
   `cluster-apps.spec.patches` in [ks.yaml](../../kubernetes/cluster/ks.yaml),
   keeping its substitution patch. Merge this in the recovery repository.
4. [Bootstrap Flux](../../kubernetes/bootstrap/README.md). Confirm the synced
   revision and that every child Kustomization is suspended. Namespaces and
   `cluster-meta` still reconcile. Suspension does not stop existing workloads
   or HelmReleases.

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

2. Point Longhorn's `defaultBackupStore.backupTarget` at an independent staged
   store, and verify that the production exports are unreachable. Suspending
   `longhorn-jobs` alone does not stop Longhorn using its configured target.
3. Add `longhorn`, `local-path-provisioner` and `cert-manager`. Confirm that
   the backup target is readable, the expected backup IDs exist and
   cert-manager is ready. Keep `longhorn-jobs` suspended until production data
   is verified.
4. Restore the OpenBao volume under a new name, as described in
   [restoring volumes](#restoring-volumes). Prebind a retained PV and the
   `security/data-openbao-0` PVC, matching the StatefulSet template. Both must
   be Bound before releasing OpenBao, or it can provision an empty directory.
5. Verify the CSI handle, filesystem, claim UID and Retain policy. Stop if the
   directory is empty.
6. In the recovery PR, remove self-initialization and match the seal key
   generation. Release OpenBao and verify unsealing and the existing Raft data
   in isolation. Never initialize a fresh store over the recovery attempt.
7. Release `external-secrets`, `external-secrets-stores` and
   `cert-manager-issuers`. Verify the store and ExternalSecret status without
   printing values.

## 5. Restore Garage and Immich's database

First prove the copies with a scratch restore:

1. Release `cloudnative-pg` and `plugin-barman-cloud`.
2. Create `drill-meta` from the output of
   `mise run recovery:longhorn default BACKUP_ID`. The `offsite` Job refuses a
   staged target.
3. Start a [scratch Garage](garage.md) with its own copy of the blocks, and
   restore the [scratch database](cnpg.md). Garage is only validated once that
   passes. Do not change `garage-meta`'s `volumeHandle` in Git before then,
   because the tasks read the source volume from it.

Then restore production:

1. Release `keda` and `keda-add-ons-http`. Restore `garage-meta` under its
   original name and start production Garage with a second copy of the same
   blocks.
2. Hold Immich and remove `ScheduledBackup` from the CNPG component.
3. In `cluster.yaml`, set `bootstrap.recovery` with the verified `backupID`,
   and `externalClusters` pointing to the old archive. Set the archiver
   plugin's `serverName` to a new, unused name.
4. Release `immich-cnpg`. Stop if the rendered bootstrap is absent or the
   archiver's destination matches the source.
5. Put `ScheduledBackup` back once WAL lands in the new archive. Match the
   original media to the replay point. Verify replication and the first new
   base backup before starting Immich.

## 6. Restore the remaining apps

1. Restore each volume before releasing its app. Under the original name, the
   PVs in Git bind unchanged. Habitica's volumes have generated names: match
   them by the offline inventory and prebind them like OpenBao's.
2. Keep the Zigbee stick and MQTT bridges disconnected while the old cluster can
   still run.
3. Check login, media access, integrations and monitoring.
4. Re-enable the backup schedules, only against the intended targets.
5. Remove the temporary patches in a final PR once every remaining workload is
   safe to start. Confirm fresh backups. Record gaps and elapsed time.

## Restoring volumes

Restore production volumes in the Longhorn UI with 3 replicas, as in step 4 of
[restoring one app](app.md). `mise run recovery:longhorn default` only renders
single-replica scratch volumes.

A restored volume is not backed up until it is in the `backup` group. Label
every production volume you restore, including OpenBao's and `garage-meta`, as
in the same step.
