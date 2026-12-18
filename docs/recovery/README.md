# Recovery inventory

Start by identifying the lost data and the surviving copy. This inventory covers
the cluster's PVCs and NAS mounts as of December 2026. A configured job alone
does not establish that a restore works.

## Where the data lives

| Workload | Recovery source |
| --- | --- |
| Authelia, LLDAP, Mealie, Vaultwarden | Longhorn volume backups |
| Home Assistant, Mosquitto, Ring MQTT, Zigbee2MQTT | Longhorn volume backups |
| Bazarr, Gluetun, Jellyfin, Prowlarr, qBittorrent, Radarr, Sonarr | Longhorn for configuration and state, NAS media share for files including downloads |
| Habitica MongoDB, OpenBao | Longhorn backups of dynamically provisioned volumes. Verify database recovery separately |
| Garage | Longhorn volume `garage-meta` and NAS share `garage` together |
| Immich | PostgreSQL base backup and WAL in Garage, original files on the NAS share `immich` |
| Maddy, T3 Code, VictoriaLogs, VictoriaMetrics | Claims use no-backup classes. Plan for loss of local state and metrics or log history |

## Matching claims after a rebuild

Before a rebuild, save a dated copy of the live claim mapping offline. A
replacement claim can have the same name and a different volume ID.

```sh
kubectl get pvc -A -o custom-columns=NS:.metadata.namespace,CLAIM:.metadata.name,VOLUME:.spec.volumeName,CLASS:.spec.storageClassName
```

If your checkout includes the inventory task, compare the live claims with
the names recorded at backup time. Search by volume ID first to include old
claim names and backups with missing metadata.

```sh
mise run recovery:inventory garage-meta
mise run recovery:inventory default/garage-meta
```

The task reads `status.labels.KubernetesStatus` on each Longhorn Backup,
then tries `spec.labels.KubernetesStatus` if the first label has no usable
mapping. A dash in the claim column means neither supplied a mapping.
Filtering by claim omits those rows and any earlier names.

In December 2026 the store still contained old VictoriaLogs, VictoriaMetrics,
Blocky and Falcosidekick UI Redis backups. Check timestamps and volume IDs
before using them. Their presence does not imply continued coverage.

## Choosing a generation

- The [Longhorn jobs](../../kubernetes/apps/longhorn-system/longhorn/jobs/recurring-job.yaml)
  retain 24 quarter-hourly snapshots and 14 daily backups for the backup group.
  Manual and older unrelated backups can remain beyond that count.
  Snapshots depend on surviving cluster storage. Backups go to the NAS under
  `/volume1/longhorn`. Check the completed backup for the exact volume and target.
- [Immich's base backup](../../kubernetes/apps/default/immich/cnpg/scheduled-backup.yaml)
  starts at 00:00 UTC. Longhorn starts at 00:37 UTC. Check completion times.
  The restored Garage index limits which base backups and WAL are discoverable.
  The [30-day retention policy](../../kubernetes/apps/default/immich/cnpg/object-store.yaml)
  does not guarantee uninterrupted WAL coverage.
- During the [rclone migration](https://github.com/mcsrobert/homelab/issues/1153),
  keep the old copy until the Hyper Backup restore has passed. For the drill,
  recover `longhorn`, `garage` and `immich` from one Hetzner Hyper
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
