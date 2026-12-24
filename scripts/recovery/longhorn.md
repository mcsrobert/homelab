# Stage a Garage metadata volume

Run from the repository root. The script only reads the current context and
prints a manifest or resource list. Review the context, NAS path, generation
and destination before each separately approved create operation. Never
apply or replace. On a retry, inspect existing resources before resuming.

This tests a Hetzner copy staged on the home NAS. The off-site Job needs
Longhorn's backup target in Git to be the production store. If the target is
the staged copy itself, as in [a rebuild](rebuild.md), use the local backup
steps. Before starting, verify the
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
   `mount_smbfs -o rdonly //USER@NAS/recovery DIR` instead, which makes
   STORE `DIR/longhorn`.
   Run `mise run recovery:longhorn list --store STORE --volume garage-meta`
   and select by UTC snapshot time and ID. COMPLETED-UTC must be before the
   Hyper Backup version started. Save the output of the following command as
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

## Inspect another volume

`list --store STORE` shows historical claim names and volume IDs from every
staged backup. A dash means no usable claim label. Match a dated inventory
by ID, especially for dynamic OpenBao and MongoDB claims. The size comes
from the store's volume.cfg. Backup Size counts data blocks, not capacity.
After a resize, the stored capacity may exceed the original filesystem.

For a separate inspection use the exact volume ID and a capacity ceiling.
Omitting both options keeps the Garage workflow. These examples are
alternatives, each requiring an empty recovery destination.

```sh
mise run recovery:longhorn offsite BACKUP_ID --volume VOLUME_ID --max-size 2Gi \
  --store STORE
mise run recovery:longhorn default BACKUP_ID --volume VOLUME_ID --max-size 2Gi
```

The off-site Job checks and repairs a disposable ext4 image and writes
`volume.raw` and `generation.json` to the drill-inspect claim. Mount it
read-only in an isolated inspection environment after the Job completes.
Check the generation before opening the image. Use read-only debugfs
`ls -l /path` and `dump /path/file /scratch/file` for known non-secret files.
Never print credentials. Do not boot a database from individually extracted
files. For a database drill preserve the whole image and filesystem ownership.

The local command only renders a detached Longhorn volume named
drill-inspect. Confirm restoration completed before binding a separate
retained PV and claim to that handle. Never reuse production claim names.
After inspection remove the consumer, scratch claim and any retained PV,
then check detachment before removing the local drill volume. Remove the
off-site Job and policy, and revoke the temporary NFS export after cleanup.

The Job uses Longhorn's standalone raw restore and extracts ext4 in userspace.
For a synthetic Docker round trip run
`uv run --with pyyaml scripts/recovery/offsite_roundtrip.py`.
