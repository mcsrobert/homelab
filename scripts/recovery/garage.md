# Start a scratch Garage

Runs a second, isolated Garage on a restored index and a copy of the blocks, so
a database can be restored from it. Production Garage is not touched.

## Before you start

- [Restore `garage-meta`](longhorn.md) to `drill-meta`.
- Put a writable copy of the matching blocks in `recovery/garage` on the NAS.
  Staging a Hyper Backup version already does this.
- The blocks must be from the same moment as the index. Stop if they are older
  than the index snapshot, or come from another Hyper Backup version.
- Garage writes to both copies. Make new ones to start over.

## Start it

1. Run the task with the same source and backup ID as the volume:

   ```sh
   mise run recovery:garage default BACKUP_ID
   mise run recovery:garage offsite BACKUP_ID
   ```

2. Compare the snapshot time with the blocks. `default` prints it, `offsite`
   has it in the restore Job's logs. Check that the printed Garage image is
   compatible with the version that made the backup.
3. Create it. If that fails halfway, create only what is missing. Never replace
   an existing PV.
4. Check that the `check` container in the `garage` pod succeeded. It verifies
   the index and lists the database backups in it, with their IDs and server
   names.
5. Wait until the pod is ready, then
   [restore the database](cnpg.md). Only that proves the data is good.

To clean up, remove the pod and service, then
[the volume](longhorn.md#clean-up).
