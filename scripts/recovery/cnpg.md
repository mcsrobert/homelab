# Restore a CNPG database in a scratch namespace

The examples use Immich. Substitute the app directory name for other apps.
Use the recovery namespace and isolated Garage service from the Garage drill.
Check the current context, the service endpoints and the selected generation.
Require CNPG, the Barman plugin, OpenBao and the storage class printed by
the renderer. It inherits the checked-out app manifest. With local-path
the claim can stay pending until a pod is scheduled. Check free space on
eligible nodes and keep the scratch pod on its selected node.
Confirm the credentials still match the restored Garage index.
Stop if drill-db, its PVCs or drill-store already exist.

1. Choose a completed base backup from before the index snapshot. The log of
   the scratch Garage's check container lists the IDs and server names in the
   index, which also works on a replacement cluster. It can include failed
   backups. In the original cluster,
   `mise run recovery:inventory --postgres default/immich-cnpg` adds the
   status and end LSN. Do not derive the ID from the schedule: it is the
   actual start time, such as `20261224T000001`.
2. Run `mise run recovery:cnpg immich YYYYMMDDTHHMMSS` from the repository
   root with the chosen Barman ID. Check the context, endpoint and ID.
   Record the printed image digest and confirm the PostgreSQL major version
   and extensions match the selected backup before starting. Create only
   the rendered resources in a separately approved operation. Confirm the
   policy matches the operator and DNS labels and current API endpoints.
   Regenerate if the endpoints change. The source plugin reads the scratch
   archive. No WAL archiver or retention policy is configured for the
   recovered instance.
3. Check `kubectl -n recovery get cluster.postgresql.cnpg.io drill-db`.
   Inspect recovery logs for the selected base backup, any WAL gaps and
   the final replay position. Create the pod from
   `mise run recovery:cnpg immich verify` to run `scripts/recovery/verify.sql`
   and `scripts/recovery/checks/immich/restore.sql` against the app database.
   Read the pod logs. The initial connection retries because the policy
   can refuse a new pod's first connections.
   Require a promoted primary and the expected recovery point. The recovery
   job's logs must show `completed backup recovery` and `consistent recovery
   state reached`: the base backup was then replayed to its end. The replay
   position in the SQL output can be empty, because CNPG restarts PostgreSQL
   after recovery. Compare the asset count with Immich's Administration →
   Server Stats, or with an earlier drill if Immich is not running. Check
   sample `originalPath` values in the copied `immich` share: Immich's
   `UPLOAD_LOCATION` is its root. Record gaps and elapsed time. Readiness
   alone does not establish a successful drill.
4. After recording results remove the scratch cluster, its claims, store
   and ExternalSecret before removing the policy and Garage.
   Check ownership before cleanup.

Verify the printed archive name against the selected backup, especially
after a production recovery.

## Point-in-time recovery

By default the selected base backup replays to the end of available WAL.
For an accidental deletion, choose a UTC instant before the bad transaction
and after the base backup **finished**. The ID checks only the start time.
Use [CNPG time recovery](https://cloudnative-pg.io/docs/1.31/recovery/)
with an inclusive target, for example

```sh
mise run recovery:cnpg immich 20261220T000000 --target-time 2026-12-20T00:15:00Z
```

Check the rendered backup ID and target. Require logs showing the target was
reached, a known earlier change present and the unwanted change absent.
An unreachable target or WAL gap is a failed drill. Do not silently retry
without the target.

To undo a change that is not backward compatible, such as an extension
upgrade, pass `--target-immediate` with the last backup that **finished**
before the change began. Replay stops where that backup ends, so writes made
after it are lost.

`--target-immediate` needs archived WAL after the end of the backup. Without
it, PostgreSQL stops with `recovery ended before configured recovery target
was reached`. On an idle database the next WAL segment may not be archived
yet, so a rehearsal right after taking a backup can fail this way. Use an
older backup for the rehearsal. In a real recovery, omit the target only if
replaying all available WAL is safe. Otherwise the replay can include the
change you meant to undo.

## Test a database upgrade

The task works for any app with a `cnpg/` directory. To try a new
PostgreSQL or extension image on production data before merging, check out
the upgrade branch with this tooling and read the archive of production
Garage directly. No scratch Garage is needed.

1. Take an on-demand backup and wait for it to complete.
2. Run `mise run recovery:cnpg APP BACKUP_ID --from production`. It adds a
   fresh `recovery` namespace and the branch's `Database` resources, so the
   operator can apply pinned extension updates. The scratch Cluster
   has no WAL archiver or retention policy and reads the archive with the
   read-only Garage key in OpenBao at `garage/keys/recovery`, properties
   `ACCESS_KEY_ID` and `SECRET_ACCESS_KEY`. Use one shared recovery key.
   Grant it only `--read` on each participating app's backup bucket.
   Garage admits only `drill-db` in
   `recovery`. Plain drills leave out the `Database` resources, so the
   operator does not change the restored copy.
3. Once the Cluster is healthy, create the pod from
   `mise run recovery:cnpg APP verify --check upgrade` and read its logs.
   Use the same checkout as the restore. Verification rejects a different
   app, PostgreSQL image, extension image or set of extension pins.
   It waits for the pinned versions and warns when there are none to
   check. Immich requires a `vchord` version in the Database manifest
   before upgrade verification can run. The task then runs
   `scripts/recovery/checks/APP/upgrade.sql` if present. Immich rebuilds
   both indexes and checks that each uses `vchordrq`. For populated
   tables the executed plan must show rows from the expected index.
   Check the logs for skipped scans on empty tables.
4. Delete the `recovery` namespace.

## Returning to production

Keep Immich writers and ScheduledBackup held back through Git. Preserve the
old data and archive until the replacement passes verification. The local-path
class uses Delete. Pruning the old Cluster can destroy its claims and node
directories. If it survives, keep it fenced and restore under a new Cluster
name with distinct claims. Review service references, credentials, policies
and the backup schedule before redirecting clients. Never prune the only
copy. For a lost cluster use the original name only after confirming the old
writers cannot restart. Use the bootstrap fields in
[cluster.yaml](../../kubernetes/apps/default/immich/cnpg/cluster.yaml).
Use the verified backup ID and target, if any. Point the external
source at the original server name and the archiver at a **new, unused**
server name. Confirm the production endpoint and credentials separately.
Never promote the scratch database or direct its clients to production.

Before releasing writers, check both instances, the restored records and
media, successful WAL archiving to the new prefix and a completed new base
backup. Record the new server name for future restores. If a check fails,
keep writers stopped and retain both generations.
