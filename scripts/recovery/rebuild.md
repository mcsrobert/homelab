# Rebuilding a lost cluster

This is an unverified replacement-cluster procedure. For a drill use a
separate repository and network, block production peers, webhooks, DNS
updates and backup targets, and point the bootstrap Flux instance at that
repository. Never run two writers against the same disks, NAS or archive.

## Independent access

1. From a clean workstation without the NAS, phone or Vaultwarden, recover
   Git access, Hetzner access and second factors from offline custody. Use
   [the inventory](inventory.md) to match age identities, OpenBao seal
   generation and recovery material. Keep keys out of Git, logs and reports.
2. Optionally test desktop recovery by downloading one complete task
   folder. Open it with Hyper Backup Explorer using the offline password
   or key. Restore a known file to scratch and compare its checksum with
   the original.
3. If the NAS is lost too, provision replacement storage, restore share
   permissions and stage longhorn, garage and immich from one locked cluster
   version. Follow [the staging checks](longhorn.md). Verify NAS addresses, exports,
   time and DNS from replacement nodes. Keep the staged copy separate from
   writable production targets. With an intact NAS, protect its existing
   copies before connecting a replacement cluster.

## Hold applications before bootstrap

Only on a replacement with the previous cluster fenced, start from a
fresh checkout, install mise tools and run workspace-setup. Rebuild nodes
and k3s following [Ansible](../../ansible/README.md). Check the new context,
node identities, disks, time and DNS. Do not start Flux against normal main.

1. Check instance.sync.url, ref and path in the
   [Flux instance values](../../kubernetes/apps/flux-system/flux-operator/instance/helm-values.yaml).
   Change the production main defaults in both the bootstrap checkout and
   the replacement Git source to the fenced recovery repository. Check the
   source again before releasing flux-instance. Run `mise run recovery:hold`.
   Append the printed entries **inside**
   `cluster-apps.spec.patches` in [ks.yaml](../../kubernetes/cluster/ks.yaml),
   preserving its substitution patch. Merge this temporary change in the
   replacement's source before
   [bootstrapping Flux](../../kubernetes/bootstrap/README.md).
   Confirm the synced revision and check every child Kustomization is
   suspended. Namespaces and cluster-meta still reconcile. Suspension
   does not stop existing workloads or previously created HelmReleases.
2. For each stage replace only the temporary entries in a reviewed PR.
   Pass the cumulative list including earlier stages. The task checks
   declared dependencies only. Confirm all released components are healthy
   before proceeding. Start with the first six names below and confirm
   Kyverno policies are active. Before adding Longhorn, point its
   defaultBackupStore.backupTarget at an independent staged store and
   verify production exports are unreachable. Restore production volumes in
   the Longhorn UI with 3 replicas, as in step 4 of
   [restoring one app](app.md). `mise run recovery:longhorn default` only
   renders single-replica scratch volumes. The off-site Job refuses a staged
   target. Suspending longhorn-jobs alone does not stop Longhorn accessing
   its configured target.

   ```sh
   mise run recovery:hold coredns prometheus-operator-crds gateway-api-crds \
     external-snapshotter-crds kyverno kyverno-policies \
     longhorn local-path-provisioner cert-manager
   ```

3. Confirm the restored backup target is readable and the expected IDs exist. A
   restored volume is not backed up until it is in the `backup` group. Label
   every production volume you restore from here on, including OpenBao's and
   garage-meta, as in step 4 of [restoring one app](app.md). Keep
   longhorn-jobs suspended until production data is verified. Confirm
   cert-manager is ready. Restore the OpenBao volume under a new name. Prebind
   a retained PV and security/data-openbao-0 PVC matching the StatefulSet
   template. Both must be Bound before releasing OpenBao or it can dynamically
   provision an empty directory. Verify the CSI handle, filesystem, claim UID
   and Retain policy. Stop if the directory is empty. Remove
   self-initialization in the recovery PR, match the seal generation, and
   verify unsealing and existing Raft data in isolation. Never initialize a
   fresh store over the recovery attempt.
4. Release external-secrets, external-secrets-stores, cert-manager-issuers,
   cloudnative-pg and plugin-barman-cloud. Verify the store and
   ExternalSecret status without printing values. Create drill-meta from the
   `mise run recovery:longhorn default BACKUP_ID` output, start
   [scratch Garage](garage.md) with its own copy of the blocks, and restore
   the [scratch database](cnpg.md). Garage is only validated once that restore
   passes. Do not change garage-meta's volumeHandle in Git before then: the
   tasks read the source volume from it.
5. Release keda and keda-add-ons-http, restore garage-meta under its original
   name and start production Garage with a second copy of the same blocks.
   Hold Immich and remove ScheduledBackup from the CNPG component. Before
   releasing immich-cnpg, require an explicit bootstrap.recovery with the
   verified backupID and externalClusters pointing to the old archive in
   cluster.yaml. Set the archiver plugin serverName to a new unused prefix.
   Stop if the rendered bootstrap is absent or the destination matches the
   source. Restore ScheduledBackup once WAL lands in the new archive.
   Match original media to the replay point. Verify replication and the first
   new base backup before allowing application writes.
6. Restore each remaining volume before releasing its app. Restore under the
   original name, so the PVs in Git bind unchanged. Habitica's volumes have
   generated names: match them by the offline inventory and prebind them like
   OpenBao's. Keep the Zigbee stick and MQTT bridges disconnected while the old
   cluster can still run. Check login, media access, integrations and
   monitoring. Re-enable backup schedules only against the intended targets.
   Remove temporary patches in a final PR once every remaining workload is safe
   to start. Confirm fresh backups and record gaps and elapsed time.

If any gate fails, stop advancing. Preserve copies and isolate any started
writers before retrying. Reverting a patch cannot undo writes to a volume.
