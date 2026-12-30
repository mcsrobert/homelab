# Replace the NAS

Not rehearsed yet. Follows the [NAS path](README.md#nas), for when the cluster
still runs. The cluster then has newer data than any backup: app volumes,
Garage's index and Immich's database. Do not restore those, except the index in
step 4.

## 1. Stop what writes to the NAS

Stop these as in [restoring one app](app.md#2-stop-the-app):

- `garage` (namespace `storage`)
- `immich` (namespace `default`), scaling the Deployment `immich-server`
- `bazarr`, `jellyfin`, `qbittorrent`, `radarr` and `sonarr` (namespace `media`)

Immich's database keeps running. It stores WAL on the nodes until Garage is
back, so watch their disk space.

## 2. Restore the shares

1. Set up the new NAS with the same address and share names. Do not export
   `longhorn` over NFS yet, or Longhorn starts a new store in the empty share.
2. In Hyper Backup, connect to the existing `cluster`, `personal` and `media`
   backups with the [offline password or key](inventory.md#offline-access).
3. Restore the shares. Take `longhorn`, `garage` and `immich` from one version.
   Do not enable a backup schedule yet, so no old version is rotated out.
4. Export the shares with their previous permissions. Check that Longhorn lists
   the old backups again.

## 3. Prove the Garage copy

Garage's index in the cluster is newer than the restored blocks, so the two do
not match. Run steps 1 to 4 of the [drill](drill.md) with the version you just
restored. Do not touch `garage-meta` before that passes.

## 4. Replace Garage's index

1. Replace `garage-meta` with the backup that the drill used, following
   [step 4 of restoring one app](app.md#4-restore-the-volume). Garage only holds
   backups (Immich's database and OpenBao Raft snapshots), so the live stores
   are not affected.
2. Resume the `garage` Kustomization and HelmRelease. Flux does not manage
   Garage's replica count, so scale it too:

   ```sh
   kubectl scale deployment garage -n storage --replicas=1
   ```

3. Take a new [base backup](cnpg.md#returning-to-production) of `immich-cnpg`
   and trigger a fresh `openbao-raft-backup` Job. Check that both complete and
   that Immich WAL is archived.

## 5. Start the apps

1. Resume Immich and the media apps.
2. Find the photos that are in the database but not on the share, because they
   were added after the backup. In Immich, run a full check for [missing
   files](https://docs.immich.app/administration/system-integrity/) under
   Administration → Maintenance.
3. Copy each original from the phone or another copy to the listed path in the
   `immich` share. Uploading it again does not work, because Immich skips files
   it already knows.
4. Run the missing files and checksum checks again.
5. Enable the Hyper Backup schedules. Check that the next Longhorn and Hyper
   Backup runs succeed.
