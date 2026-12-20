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

1. Create a `recovery` shared folder without a recycle bin, with
   `longhorn`, `garage` and `immich` folders in it. In Backup Explorer,
   open one locked `cluster` version, select the contents of each share
   and copy them into the matching folder. Shares themselves cannot be
   copied. Never use the restore wizard: it overwrites the live shares.
   Check that `/volume1/recovery/longhorn` contains `backupstore/` and
   `/volume1/recovery/garage` contains `garage-marker`.
2. Export `recovery` over NFS to every node, read/write, squash
   "Map all users to admin", with access to mounted subfolders. The copy
   belongs to the DSM user who made it, so Garage's UID and GID cannot
   read it otherwise. No second cluster or BackupTarget is needed.
3. Mount the restored Longhorn store read-only on the workstation as STORE.
   Finder mounts SMB shares read/write; on macOS use
   `mount_smbfs -o rdonly //USER@NAS/recovery DIR` instead.
   Run `mise run recovery:longhorn list --store STORE` and select by UTC
   snapshot time and ID. Save the output of the following command as
   reviewed.json and check the Job, claim and namespace before creation.

   ```sh
   mise run recovery:longhorn offsite BACKUP_ID --store STORE
   ```

4. After creation wait for the drill-meta Job in recovery to complete.
   Record the snapshot timestamp and ID from its logs. Compare them with
   the staged generation before starting Garage. On failure delete the
   recovery namespace and render again. The task refuses an existing
   namespace. Never reuse a partially populated claim.
5. After the drill remove Garage and the Job before deleting the disposable
   claim and namespace. Check the backing volume was removed. Keep the
   tested version locked and empty `recovery` on the NAS.

The Job uses Longhorn's standalone raw restore and extracts ext4 in userspace.
For a synthetic Docker round trip run
`uv run --with pyyaml scripts/recovery/offsite_roundtrip.py`.
