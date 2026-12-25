# Restore a database

Restores a CloudNativePG database to a scratch cluster, `drill-db`, in the
`recovery` namespace. The examples use Immich. For another app, use the name of
its directory.

- [Scratch restore](#scratch-restore): always first
- [Stop before the damage](#stop-before-the-damage): undo a deletion or upgrade
- [Returning to production](#returning-to-production)
- [Test a database upgrade](#test-a-database-upgrade)

## Scratch restore

The backup comes from one of two places:

- **Production Garage**, if it still works: add `--from production`. This
  creates the `recovery` namespace, so none may exist yet.
- **[Scratch Garage](garage.md)**, for a drill or if production Garage is lost.
  This is the default.

1. Pick a completed base backup. Its ID is the actual start time, such as
   `20261224T000001`, so do not guess it from the schedule.
   - Production Garage: `mise run recovery:inventory --postgres default/immich-cnpg`.
   - Scratch Garage: the log of its `check` container lists the IDs. It can
     include failed backups. Pick one from before the index snapshot.
2. Print the restore:

   ```sh
   mise run recovery:cnpg immich BACKUP_ID --from production
   ```

   Check the backup ID and the archive name, which changes after every return to
   production. The PostgreSQL major version and extensions must match the
   backup. Then create it. Print it again if the Kubernetes API endpoints have
   changed since.
3. Follow it with `kubectl -n recovery get cluster.postgresql.cnpg.io drill-db`.
   With `local-path`, the claim stays pending until a pod is scheduled. The
   recovery job's logs must show `completed backup recovery` and `consistent
   recovery state reached`, without WAL gaps.
4. Create the check pod from `mise run recovery:cnpg immich verify` and read its
   logs. Compare the asset count with Immich's Administration → Server Stats, or
   with an earlier drill. The replay position can be empty, because CNPG
   restarts PostgreSQL after recovery.
5. Check that a few of the listed `originalPath` files exist in the `immich`
   share, or in its staged copy. `UPLOAD_LOCATION` is the root of the share.

A ready database alone proves nothing. The scratch database never writes to the
archive. When you are done, delete the `recovery` namespace. With a scratch
Garage, follow the [drill's cleanup order](drill.md) instead.

## Stop before the damage

By default, a restore replays all WAL, including the damage. Add one of these:

- **`--target-time`** for a deletion. Pick a UTC time before the deletion and
  after the base backup **finished**.

  ```sh
  mise run recovery:cnpg immich 20261220T000000 --from production \
    --target-time 2026-12-20T00:15:00Z
  ```

- **`--target-immediate`** for a change that cannot be undone, such as an
  extension upgrade. Use the last backup that **finished** before the change.
  Everything written after that backup is lost. With `--from production`, run
  it from a checkout before the upgrade, because it also applies the extension
  versions pinned there.

The logs must show that the target was reached. Check that a change from before
it is there and the damage is not. If the target is not reached, the restore
failed. Do not retry without a target, because that can replay the damage.

`--target-immediate` can fail with `recovery ended before configured recovery
target was reached` when no WAL was archived after the backup yet. Use an older
backup.

See [CNPG's recovery docs](https://cloudnative-pg.io/docs/1.31/recovery/).

## Returning to production

Do this through Git, after the scratch restore passed. Never promote the scratch
database or point Immich at it.

1. Stop Immich as in [restoring one app](app.md#2-stop-the-app), scaling
   `immich-server`. Hold back its `ScheduledBackup` through Git.
2. Keep the old database and archive until the new one is checked. Removing the
   old Cluster can delete its data, because `local-path` volumes use the Delete
   policy.
   - **The old database still exists:** keep it isolated, and give the new
     Cluster another name. Update everything that refers to the old one:
     services, credentials, policies and the backup schedule.
   - **The cluster was lost:** reuse the name, once the old one cannot start
     again.
3. In [cluster.yaml](../../kubernetes/apps/default/immich/cnpg/cluster.yaml),
   fill in the commented recovery fields:
   - the backup ID and target that the scratch restore proved
   - the old server name as the source
   - a **new, unused** `serverName` for the archiver
4. Check both instances, the records and the photos. WAL must arrive under the
   new name, and a new base backup must complete.
5. Start Immich and the backup schedule. Record the new server name.

If a check fails, keep Immich stopped and keep both databases.

## Test a database upgrade

Tries a new PostgreSQL or extension image on production data before merging.

1. Take an on-demand backup and wait until it completes.
2. Check out the upgrade branch and restore with
   `mise run recovery:cnpg APP BACKUP_ID --from production`.
3. Once the database is healthy, create the pod from
   `mise run recovery:cnpg APP verify --check upgrade`, from the same checkout.
   Its logs show whether the pinned extension versions arrived. For Immich it
   also rebuilds both vector indexes and checks that queries use them. Look for
   checks that were skipped on empty tables.
4. Delete the `recovery` namespace.

App-specific checks are in `scripts/recovery/checks/APP/`.

`--from production` reads the archive with the Garage key at
`garage/keys/recovery` in OpenBao. For a new app, give that key `--read`, and
nothing more, on the app's backup bucket.
