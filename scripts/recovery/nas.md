# Replace the NAS

Not rehearsed yet. For losing the NAS while the cluster still runs. The
cluster then holds newer data than any backup: the Longhorn volumes,
Garage's index and Immich's database. Do not roll these back up front.

1. Stop what writes to the NAS, as in step 2 of [restoring one app](app.md):
   Immich (scale `immich-server`), Garage, Bazarr, Jellyfin, qBittorrent,
   Radarr and Sonarr. PostgreSQL keeps its WAL on the nodes until Garage is
   back, so watch their disk space.
2. Set up the new NAS with the same address and share names. Do not export
   `longhorn` over NFS yet, or Longhorn starts a new store in the empty share.
3. In Hyper Backup, connect to the existing `cluster`, `personal` and `media`
   backups with the [offline password or key](inventory.md#offline-access).
   Restore the shares before enabling a schedule, so no old version is
   rotated out. Take `longhorn`, `garage` and `immich` from one version.
4. Export the shares with their previous permissions. Check that Longhorn
   lists the old backups again.
5. Garage's live index is newer than the restored blocks. Before touching it,
   run steps 1 to 4 of the [yearly drill](README.md#yearly-immich-drill) with
   the version you just restored. If that passes, replace `garage-meta` with
   the backup the drill used, following the backup steps in
   [restoring one app](app.md). Garage only holds Immich's database backups,
   so the live database is not affected.
6. Start Garage. Flux does not restore its replica count, so scale it too:

   ```sh
   kubectl scale deployment garage -n storage --replicas=1
   ```

   Then take a new base backup of `immich-cnpg` and check that it completes
   and WAL is archived.
7. Start Immich and the media apps. Photos uploaded after the restored
   version are in the database but not on the share. Uploading them again
   does not help, because Immich skips files it already knows. Run a full
   check for [missing files](https://docs.immich.app/administration/system-integrity/)
   in Administration → Maintenance. Copy each original from the phone or
   another copy to the listed path in the `immich` share, then run the
   missing files and checksum checks.
8. Check that the next Longhorn and Hyper Backup runs succeed.
