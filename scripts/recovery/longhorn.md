# Restore a scratch volume from Longhorn

Restores one Longhorn backup next to production, without touching the original
volume. By default this is Garage's index, `garage-meta`, for the
[scratch Garage](garage.md).

Use `default` for a backup in Longhorn's configured store, or `offsite` for a
Hyper Backup version staged on the NAS. In a [rebuild](rebuild.md) the
configured store is the staged copy itself, so use `default` there.

The tasks need a cluster with Longhorn and no `recovery` namespace. The later
Garage and database steps also need External Secrets with OpenBao, CloudNativePG
and its Barman plugin.

## From Longhorn's store

1. Find the backup ID with `mise run recovery:inventory garage-meta`.
2. Run `mise run recovery:longhorn default BACKUP_ID`. Check the URL and
   snapshot time, then create it.
3. Wait until the Longhorn volume `drill-meta` is restored and detached.

## From a Hyper Backup version

Stage the version once:

1. On the NAS, create a shared folder `recovery` without a recycle bin, with
   the folders `longhorn`, `garage` and `immich`.
2. In Backup Explorer, open one locked `cluster` version. Copy the contents of
   each share into the matching folder. Never use the restore wizard, which
   overwrites the live shares.
3. Check that `recovery/longhorn` contains `backupstore/` and
   `recovery/garage` contains `garage-marker`.
4. Export `recovery` over NFS to every node: read/write, squash "Map all users
   to admin", with access to mounted subfolders. Without that squash setting,
   Garage cannot read the copy.

Then restore the volume:

1. Mount the staged `longhorn` folder read-only on the workstation. On macOS,
   Finder mounts read/write, so use
   `mount_smbfs -o rdonly //USER@NAS/recovery DIR`. STORE is then
   `DIR/longhorn`.
2. List the backups. Pick one with a COMPLETED-UTC before the Hyper Backup
   version started.

   ```sh
   mise run recovery:longhorn list --store STORE --volume garage-meta
   ```

3. Print the restore Job, check it and create it.

   ```sh
   mise run recovery:longhorn offsite BACKUP_ID --store STORE
   ```

4. Wait for the `drill-meta` Job in `recovery`. Its logs must show the backup ID
   and snapshot time you picked. If it fails, delete the namespace and start
   again. Never reuse a half-filled claim.

## Inspect another volume

For any volume other than `garage-meta`, pass its exact volume ID and a maximum
size. Without `--volume`, `list` shows every staged backup with its volume ID
and original claim. A dash means the claim is unknown: look the volume ID up in
the [offline inventory](inventory.md#offline-access).

```sh
mise run recovery:longhorn offsite BACKUP_ID --volume VOLUME_ID --max-size 2Gi \
  --store STORE
mise run recovery:longhorn default BACKUP_ID --volume VOLUME_ID --max-size 2Gi
```

- **`offsite`** writes a disk image, `volume.raw`, and `generation.json` to the
  claim `drill-inspect`. Check the generation, then mount the claim read-only
  in an isolated pod. Copy files out with `debugfs`: `ls -l /path` and
  `dump /path/file /scratch/file`.
- **`default`** creates a detached Longhorn volume `drill-inspect`. Wait for the
  restore, then bind it to a new PV with the Retain policy and a new claim.
  Never reuse a production claim name.

Never print credentials. Do not start a database from separately copied files.
Use the whole image and keep its file ownership.

## Clean up

1. Remove whatever uses the volume first, such as the scratch Garage.
2. **`offsite`:** remove the Job, its policy and the claim. Check that the
   backing volume is gone. Empty `recovery` on the NAS and remove its NFS
   export.
3. **`default`:** remove the claim, then the retained PV. Once the volume is
   detached, delete it in Longhorn.

Keep the tested Hyper Backup version locked.

## Test the restore Job

A round trip with made-up data in Docker:
`uv run --with pyyaml scripts/recovery/offsite_roundtrip.py`.
