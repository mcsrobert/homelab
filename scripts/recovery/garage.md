# Start a scratch Garage

Prepare a disposable writable copy of the matching Garage blocks in a
`recovery/` directory next to the production share, such as
`/volume1/recovery/garage`. Verify the export contains the expected blocks,
is independent of production and lets Garage write, as set up in
[Longhorn](longhorn.md). Use the same generation as the restored drill-meta
volume.
Confirm NetworkPolicy enforcement and the OpenBao store are operational.

Preserve hidden marker files. Compare the printed index snapshot time with
the block copy time before creation. Stop if the blocks predate the index
or the copies came from different Hyper Backup versions. Record the printed
image digest and check compatibility with the original Garage version.
The scratch configuration copies production's storage settings from
Garage's `garage.toml` and replaces its RPC secret and addresses. Garage
modifies both scratch copies.
Repeat staging and the Longhorn restore for pristine copies.

For a native restore run `mise run recovery:garage default BACKUP_ID`.
For a standalone restore wait for the recovery Job to finish and run
`mise run recovery:garage offsite BACKUP_ID`.
Check its logged snapshot time against the block copy. This path reuses the
Job's namespace and claim and checks the extracted generation marker.

Check the context and objects before a separately approved create operation.
On partial failure inspect the resources already created and resume only the
missing steps. Never replace an existing PV.

The init container runs SQLite integrity_check and requires a non-empty
object table, since an interrupted snapshot can be an empty database that
still passes the integrity check. Its log lists the PostgreSQL base backups
in the index, with their IDs and server names. Garage then starts with a
fresh RPC secret and loopback RPC. Inspect the check container exit status
and the garage pod's readiness in recovery. A ready socket alone does not
verify data. Require a successful database restore through this service.

For local drills remove the scratch workload and claim before the
retained PV. Confirm detachment before removing the Longhorn volume.
For off-site drills follow the standalone Job cleanup order.
