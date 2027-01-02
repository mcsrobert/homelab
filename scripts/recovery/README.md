# Recovery

This page defines how to get data back. Each path has a guide with the exact
steps, and `mise run recovery:*` tasks for the parts that are easy to get wrong.
When a path changes, change this page first, then its guide and tasks.

## Choose a path

| What happened | Path | Restores from | Data you can lose | Rehearsed |
| --- | --- | --- | --- | --- |
| One app's data is damaged or deleted | [One app](#one-app) | Longhorn snapshot or backup | 15 minutes to a day | No |
| Immich's database is damaged | [Immich's database](#immichs-database) | Garage | Changes after the moment you pick | Partly |
| OpenBao's data is damaged | [OpenBao](app.md#openbao) | Garage or Longhorn | Up to a day | No |
| Files on a NAS share are deleted | [NAS files](#nas-files) | Hetzner | Up to a day | Yes |
| The NAS is lost, the cluster still runs | [NAS](#nas) | Hetzner | Files from the last day | No |
| The cluster is lost, the NAS survives | [Cluster](#cluster) | Git, the NAS and the offline kit | Up to a day | No |
| Both are lost | [Cluster and NAS](#cluster-and-nas) | Git, Hetzner and the offline kit | About a day | No |

A failed node needs none of these. See the failure table in the
[main README](../../README.md#failure-domains).

## Where the copies are

| Data | In the cluster | On the NAS | At Hetzner |
| --- | --- | --- | --- |
| App volumes | Live volume, snapshots for about 6 hours | Longhorn backups for 14 days | `cluster` task |
| Immich's database | Live database | Base backups and WAL in Garage for 30 days | `cluster` task |
| OpenBao | Live Raft store, Longhorn snapshots for about 6 hours | Daily Raft snapshots in Garage (30 kept) and Longhorn backups for 14 days | `cluster` task |
| Immich's photos | - | Live files | `cluster` task |
| Media | - | Live files | `media` task |
| Personal files, `homes` and `administration` | - | Live files | `personal` task |

The Hetzner tasks are encrypted Hyper Backup versions of the NAS shares.
Cluster configuration is in Git. `immich-model-cache`, Maddy, T3 Code,
VictoriaLogs and VictoriaMetrics have no backups.

**Garage has two halves.** Its index is the Longhorn volume `garage-meta` and
its blocks are the NAS share `garage`. Backups in Garage (Immich's database and
OpenBao Raft snapshots) are only readable with both, from the same moment. That
is why paths that lose the NAS or the cluster first try the copy in a scratch
Garage.

## Rules for every path

- Use the nearest good copy: snapshot, then NAS, then Hetzner. Only for OpenBao
  in a running cluster, prefer a Raft snapshot, because Longhorn copies are
  crash-consistent.
- Keep the damaged data until the restored data is checked.
- Restore a database to scratch first. Only a restore proves a backup works.
  OpenBao is restored in place after a safety backup, because a scratch copy
  would need its seal key.
- Take `longhorn`, `garage` and `immich` from one Hyper Backup version, and
  lock that version.
- Never let two clusters write to the same disks, NAS or archive.
- Never replace an existing resource. If one is in the way, find out why first.

Two words the guides use:

- **Scratch:** a temporary copy in the `recovery` namespace, next to production.
- **Staged:** a Hyper Backup version copied to the `recovery` share on the NAS.

## The paths

### One app

Guide: [Restore one app](app.md). It lists the apps that need another approach.

1. Find a recovery point with `recovery:inventory`.
2. Stop the app and take a safety backup.
3. Revert to the snapshot or restore the backup in the Longhorn UI.
4. Start the app.

Done when the app shows the expected data and the next nightly backup
completes.

For data older than 14 days, stage an older Hyper Backup version and
[extract the volume](longhorn.md#inspect-another-volume) with
`recovery:longhorn`. You can copy files out of it, but there are no steps yet to
turn it back into the app's volume.

### Immich's database

Guide: [Database](cnpg.md). For when Garage still works. If Garage's data is
damaged too, follow [these steps](cnpg.md#if-garage-is-damaged-too) instead.

1. Stop Immich and pick a base backup with `recovery:inventory --postgres`.
2. Restore it to a scratch database with `recovery:cnpg --from production`,
   stopping before the damage.
3. Check it with `recovery:cnpg immich verify`.
4. [Return to production](cnpg.md#returning-to-production): create a new
   production database through Git from the same backup and stopping point.
5. Start Immich.

Done when Immich shows the expected photos and a new base backup completes. Only
the scratch restore is rehearsed.

### NAS files

No separate guide. In Hyper Backup on the NAS, open the matching task in
Backup Explorer, pick a version and copy the files out. Do not use the restore
wizard, which overwrites the live share.

Never put back single files in `longhorn` or `garage`. They are backup stores.

### NAS

Guide: [Replace the NAS](nas.md). The running cluster has newer data than any
backup, so it stays as it is, except for Garage's index.

1. Stop everything that writes to the NAS.
2. Set up the new NAS and restore the shares from Hetzner.
3. Prove the Garage copy with a scratch restore: `recovery:longhorn`,
   `recovery:garage`, then `recovery:cnpg`.
4. Replace `garage-meta` with the matching backup and start Garage.
5. Start the apps and copy back photos newer than the backup.

Done when a new base backup, Longhorn backup and Hyper Backup version have
completed.

### Cluster

Guide: [Rebuild the cluster](rebuild.md). Flux would start every app
before its data is back, so all apps are held back and released in stages.

1. Get into GitHub and the backups with the
   [offline kit](inventory.md#offline-access), because Vaultwarden is down too.
   Make sure the old cluster cannot start again.
2. Protect the copies on the NAS.
3. Rebuild the nodes with Ansible and bootstrap Flux with every app on hold,
   using `recovery:hold`.
4. Restore OpenBao from Longhorn or, if that fails, from a Raft snapshot
   in scratch Garage. Verify the restored store before releasing External
   Secrets. Keep backup jobs on hold.
5. Always restore and check a scratch Immich database, even when reusing
   scratch Garage. Then restore Garage and Immich's database.
6. Restore each remaining volume before releasing its app.

Done when no holds are left and fresh backups have completed.

### Cluster and NAS

The same guide and steps as [Cluster](#cluster), except step 2: set up
replacement storage and restore the shares from Hetzner, instead of using the
copies on the NAS.

## Tasks

The tasks never change the cluster. They print a report or a manifest. To use a
manifest, save it with `> reviewed.json`, check it, and run the `kubectl create`
command shown in the terminal.

| Task | Prints | Used by |
| --- | --- | --- |
| [`recovery:inventory`](inventory.md) | Volumes and their backups | All paths except NAS files |
| [`recovery:longhorn`](longhorn.md) | A scratch restore of one volume | NAS, Cluster, drill, older app data |
| [`recovery:garage`](garage.md) | A scratch Garage on that volume | NAS, Cluster, drill |
| [`recovery:cnpg`](cnpg.md) | A scratch database and its checks | Immich's database, NAS, Cluster, drill |
| [`recovery:hold`](rebuild.md) | Flux patches that hold apps back | Cluster |

`recovery:test` runs their offline tests. The [yearly drill](drill.md) practises
the restore from Hetzner.
