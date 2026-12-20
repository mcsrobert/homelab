# Stage a Garage metadata volume

Run from the repository root. The script only reads the current context and
prints a manifest or resource list. Review the context, NAS path, generation
and destination before each separately approved create operation. Never
apply or replace. On a retry, inspect existing resources before resuming.

This drill tests a Hetzner copy staged on the home NAS. Full site loss
requires a separate bootstrap procedure. Before starting, verify the
existing cluster has Longhorn, network policy enforcement, External Secrets
with a working OpenBao store and matching Garage credentials, CNPG, the
Barman Cloud plugin and the storage class in the Immich Cluster. Check nodes
can mount the scratch exports from the configured NAS. For a local drill
also prepare an independent writable copy of the Garage blocks.

Record the Garage and PostgreSQL image digests in use at backup time.
Compare them with the rendered images. Stop on a format or major version
mismatch and use compatible pinned images before starting either workload.

## Local backup

Run `mise run recovery:longhorn default BACKUP_ID`. Check the URL
and snapshot timestamp. After creation inspect the drill-meta Longhorn
volume. Require completed restore and detached state before binding it.

## Hetzner backup

1. Restore one locked Hyper Backup version under `/volume1/recovery/`
   using Backup Explorer's copy-to-folder option. Never restore to the
   original shared folders. That overwrites live `longhorn` and `garage`.
   Keep the matching Garage blocks separate. Check that
   `/volume1/recovery/longhorn` contains `backupstore/`.
2. Export the `recovery` share over NFS to the cluster nodes read/write
   with the same squash settings as `longhorn` and `garage`. The Job and
   Garage must be able to write as Garage's UID and GID.
   No second cluster or BackupTarget is needed.
3. Mount the restored Longhorn store read-only on the workstation as STORE.
   Run `mise run recovery:longhorn list --store STORE` and select by UTC
   snapshot time and ID. Save the output of the following command as
   reviewed.json and check the Job, claim and namespace before creation.

   ```sh
   mise run recovery:longhorn offsite BACKUP_ID --store STORE
   ```

4. After creation wait for the drill-meta Job in recovery to complete.
   Record the snapshot timestamp and ID from its logs. Compare them with
   the staged generation before starting Garage. On failure discard the
   partial claim and start fresh. Never reuse a partially populated claim.
5. After the drill remove Garage and the Job before deleting the disposable
   claim and namespace. Check the backing volume was removed.

The Job uses Longhorn's standalone raw restore and extracts ext4 in userspace.
For a synthetic Docker round trip run
`uv run --with pyyaml scripts/recovery/test_offsite.py`.
