# Recovery inventory

## Where the data lives

`mise run recovery:inventory` lists live claims, their Longhorn volumes and
every Longhorn backup. In the BACKUP column, `none` means no recurring backup
applies and `-` means no matching Longhorn volume.

Data outside those claims:

- Garage: Longhorn volume `garage-meta` and NAS share `garage`, restored
  together.
- Immich: PostgreSQL base backup and WAL in Garage, original files on NAS
  share `immich`.
- Media apps: files, including downloads, on NAS share `media`.

The Hetzner Hyper Backup tasks cover different shares. `cluster` includes
`longhorn`, `garage` and `immich`. `personal` covers the personal shares,
`homes` and `administration`. `media` covers `media`.

## Finding a backup

```sh
mise run recovery:inventory VOLUME
mise run recovery:inventory --snapshots VOLUME
mise run recovery:inventory --postgres default/immich-cnpg
```

Search by volume. A search by claim misses backups from before a namespace
change, such as `garage-meta` from before 21 December 2026.

- **Longhorn:** the [recurring jobs](../../kubernetes/apps/longhorn-system/longhorn/jobs/recurring-job.yaml)
  set the schedule and retention. Snapshots need the original volume. Backups
  are on the NAS under `/volume1/longhorn`.
- **Immich:** the [base backup](../../kubernetes/apps/default/immich/cnpg/scheduled-backup.yaml)
  starts at 00:00 UTC, before Longhorn backs up Garage's index. A restored
  index only finds the base backups and WAL from before its snapshot. Only a
  scratch restore proves that the WAL is complete.
- **Hyper Backup damaged or deleted:** older copies are in the Storage Box
  snapshots, under `.zfs/snapshot/` in the main account. Copy the task folders
  out. [Rolling the box back](https://docs.hetzner.com/storage/storage-box/snapshots/)
  deletes everything newer, including newer snapshots.

## Offline access

Off-site recovery must work without the NAS, cluster, phone or Vaultwarden.
After a credential or key change, update the [offline kit](https://github.com/mcsrobert/homelab/issues/1693)
and repeat the affected check:

1. Use offline credentials and any required second factor to sign in to
   the Hetzner Storage Box. Confirm that the three backup folders are
   accessible.
2. For each task (`cluster`, `personal`, `media`), confirm that its
   encryption password or exported key is readable offline away from home.

Both checks passed in December 2026. They do not prove decryption or
recovery on a laptop, and the December restore used the NAS. A
[desktop restore](rebuild.md#independent-access) is optional.

Keep these offline too, and keep custody details private:

- Git access, second factors and the age identities. Older backups may need
  [previous identities](../../kubernetes/bootstrap/README.md).
- The OpenBao static seal key for each generation you may restore. The
  recovery key cannot replace it.
- The output of `mise run recovery:inventory`, for the generated volume names
  of OpenBao and Habitica. Save it again when one of those volumes is
  recreated.
