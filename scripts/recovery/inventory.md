# Recovery inventory

Start by identifying the lost data and the surviving copy.
A configured job alone does not establish that a restore works.

## Where the data lives

Run `mise run recovery:inventory` for live claims, storage classes and
Longhorn backup schedules. In the BACKUP column, `none` means no recurring
backup applies and `-` means no matching Longhorn volume.

The task lists claims only. Data outside them:

- Garage: Longhorn volume `garage-meta` and NAS share `garage`, restored
  together.
- Immich: PostgreSQL base backup and WAL in Garage, original files on NAS
  share `immich`.
- Media apps: files, including downloads, on NAS share `media`.
- Habitica MongoDB and OpenBao: verify database recovery separately.

## Matching claims after a rebuild

Before a rebuild, save a dated copy of the live claim mapping offline. A
replacement claim can have the same name and a different volume ID.

```sh
kubectl get pvc -A -o custom-columns=NS:.metadata.namespace,CLAIM:.metadata.name,VOLUME:.spec.volumeName,CLASS:.spec.storageClassName
```

Compare the live claims with the names recorded at backup time. Search by
volume ID first to include old claim names and backups with missing
metadata.

```sh
mise run recovery:inventory garage-meta
mise run recovery:inventory storage/garage-meta
```

The task reads `status.labels.KubernetesStatus` on each Longhorn Backup,
then tries `spec.labels.KubernetesStatus` if the first label has no usable
mapping. A dash in the claim column means neither supplied a mapping.
Filtering by claim omits those rows and any earlier names.

In December 2026 the store still contained old VictoriaLogs, VictoriaMetrics,
Blocky and Falcosidekick UI Redis backups. Check timestamps and volume IDs
before using them. Their presence does not imply continued coverage.

## Discovering local recovery points

```sh
mise run recovery:inventory --snapshots garage-meta
mise run recovery:inventory --postgres default/immich-cnpg
```

Local snapshots need the original volume. Use only a ready snapshot.
For PostgreSQL compare the completed base backup's stop time with the
Garage index snapshot. The WAL filenames bound the base backup only.
A live Backup record cannot establish that archived segments are present
or continuous. Prove the intended replay point with a scratch restore.

## Choosing a generation

- The [Longhorn jobs](../../kubernetes/apps/longhorn-system/longhorn/jobs/recurring-job.yaml)
  set the schedule and retention for each job.
  Manual and older unrelated backups can remain beyond the retention count.
  Snapshots depend on surviving cluster storage. Backups go to the NAS under
  `/volume1/longhorn`. Check the completed backup for the exact volume and target.
- [Immich's base backup](../../kubernetes/apps/default/immich/cnpg/scheduled-backup.yaml)
  starts at 00:00 UTC. Check completion times against the Longhorn backup.
  The restored Garage index limits which base backups and WAL are discoverable.
  The [30-day retention policy](../../kubernetes/apps/default/immich/cnpg/object-store.yaml)
  does not guarantee uninterrupted WAL coverage.
- The first Hyper Backup restore passed in December 2026, so the old
  copy can go with the [rclone cutover](https://github.com/mcsrobert/homelab/issues/1153).
  For the drill, recover `longhorn`, `garage` and `immich` from one Hetzner Hyper
  Backup `cluster` version into separate scratch paths. Media has its own task.
  Record the version and time zone. Keep the last verified version locked.

## Before an off-site drill

With the NAS and Vaultwarden offline, confirm access to Git, Storage Box
credentials and the selected task's Hyper Backup decryption material.

- Match the restored OpenBao generation to its static seal key ID and the
  corresponding encrypted bootstrap files in Git. Check the offline age
  identity inventory against the recipients at that revision. Older backups
  may require [previous identities](../../kubernetes/bootstrap/README.md).
- Check the offline custody record for the separately provisioned OpenBao
  recovery key. [Self-initialization](../../kubernetes/apps/security/openbao/app/helm-release.yaml)
  creates zero recovery shares. A recovery key cannot replace the static seal
  key needed to unseal the restored data.

Record identifiers only. Verify actual unsealing in isolation before relying
on the recovered instance.

Trace the selected version through the restored Longhorn backup store to
`garage-meta`. Pair it with a writable copy of the restored Garage blocks.
Keep the test instance isolated from production peers and archives. Recover
a scratch PostgreSQL cluster and compare its replay point and sample records
with the restored media. Record the backup IDs, elapsed time and any gaps.

[The recovery tracker](https://github.com/mcsrobert/homelab/issues/1814)
covers the drill and the remaining bootstrap work, including how to hold back
workloads until their data is ready.
