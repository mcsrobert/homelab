# Recovery

How to get data back after losing an app's data, a database, the NAS or the
whole cluster. This page defines the recovery paths. The guides describe each
path step by step, and the `mise run recovery:*` tasks handle the parts that
are easy to get wrong by hand.

When a path changes, change this page first, then the guides and tasks. Apart
from tests, every task must serve a path or the drill below.

## Choose a path

| What happened | Path | Restores from | Data you can lose | Rehearsed |
| --- | --- | --- | --- | --- |
| One app's data is damaged or deleted | [One app](#one-app) | Longhorn snapshot or backup | 15 minutes to a day | No |
| Immich's database is damaged | [Immich's database](#immichs-database) | Garage | Changes after the moment you pick | Partly |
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
| Immich's photos | - | Live files | `cluster` task |
| Media | - | Live files | `media` task |
| Personal files, `homes` and `administration` | - | Live files | `personal` task |

The Hetzner tasks are encrypted Hyper Backup versions of the NAS shares.
Cluster configuration is in Git. Maddy, T3 Code, VictoriaLogs and
VictoriaMetrics have no backups.

**Garage has two halves.** Its index is the Longhorn volume `garage-meta` and
its blocks are the NAS share `garage`. Immich's database backups are only
readable with both, from the same moment. That is why every path that loses
the NAS or the cluster first starts a scratch Garage from one Hyper Backup
version or one staged copy.

## Rules for every path

- Use the nearest copy with good data: snapshot, then NAS, then Hetzner.
- Keep the damaged data until the restored data is checked.
- Restore a database to the scratch `recovery` namespace first. Only a
  restore proves that a backup works.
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
`recovery:longhorn`. This gives a disk image to copy files from. Turning it
back into the app's volume is not covered yet.

### Immich's database

Guide: [Database](cnpg.md). For when Garage still works. If Garage's data is
damaged too, start a scratch Garage as in the [yearly drill](drill.md).

1. Stop Immich and pick a base backup with `recovery:inventory --postgres`.
2. Restore it to a scratch database with `recovery:cnpg --from production`,
   stopping before the damage.
3. Check it with `recovery:cnpg immich verify`.
4. [Return to production](cnpg.md#returning-to-production): create a new
   production database through Git from the same backup and stopping point.
5. Start Immich.

Done when Immich shows the expected photos and a new base backup completes
under the new archive name.

The scratch restore passed in the drill, from a Hetzner copy. Stopping at a
point in time and returning to production are not rehearsed.

### NAS files

No separate guide. In Hyper Backup on the NAS, open the matching task in
Backup Explorer, pick a version and copy the files out. Do not use the restore
wizard, which overwrites the live share.

This is for ordinary files, such as photos, media and documents. `longhorn`
and `garage` are backup stores, so never put back single files there.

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

Guide: [Rebuild the cluster](rebuild.md). Flux would start every app with empty
volumes, so all apps are held back and released in stages.

1. Get into GitHub and the backups with the
   [offline kit](inventory.md#offline-access), because Vaultwarden is down too.
   Make sure the old cluster cannot start again.
2. Protect the copies on the NAS.
3. Rebuild the nodes with Ansible and bootstrap Flux with every app on hold,
   using `recovery:hold`.
4. Release storage, then restore OpenBao so the other apps get their secrets.
5. Prove the Garage copy with a scratch restore, as in [NAS](#nas). Then
   restore Garage and Immich's database.
6. Restore each remaining volume before releasing its app.

Done when no holds are left and fresh backups have completed.

### Cluster and NAS

The same guide and steps as [Cluster](#cluster), except step 2: set up
replacement storage and restore the shares from Hetzner, instead of using the
copies on the NAS.

## Tasks

The tasks never change the cluster. `recovery:inventory` and
`recovery:longhorn list` print a report. The others print a manifest or patch.
To use a manifest:

1. Save it: `mise run recovery:cnpg ... > reviewed.json`.
2. Check the file, and the context and backup details shown in the terminal.
3. Run the `kubectl create` command shown in the terminal.

| Task | Prints | Used by | Guide |
| --- | --- | --- | --- |
| `recovery:inventory` | Volumes and their backups, snapshots and database backups | All paths except NAS files | [Find a backup](inventory.md) |
| `recovery:longhorn` | A scratch restore of one volume, or the staged backups | NAS, Cluster, drill, older app data | [Longhorn](longhorn.md) |
| `recovery:garage` | A scratch Garage on that volume | NAS, Cluster, drill | [Garage](garage.md) |
| `recovery:cnpg` | A scratch database and its checks | Immich's database, NAS, Cluster, drill | [Database](cnpg.md) |
| `recovery:hold` | Flux patches that hold apps back | Cluster | [Rebuild](rebuild.md) |

`recovery:test` runs the offline tests for these tasks.

## Practice

- [Yearly Immich drill](drill.md): restores the database from Hetzner next to
  production.
- [Testing a database upgrade](cnpg.md#test-a-database-upgrade): tries an upgrade
  on a copy of production data.
