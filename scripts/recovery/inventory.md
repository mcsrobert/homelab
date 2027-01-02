# Find a backup

```sh
mise run recovery:inventory                                 # everything
mise run recovery:inventory VOLUME                          # one volume
mise run recovery:inventory --snapshots VOLUME              # local snapshots
mise run recovery:inventory --postgres default/immich-cnpg  # base backups
```

Search by volume. A search by claim misses backups from before a namespace
change, such as `garage-meta` from before 21 December 2026. In the BACKUP
column, `none` means no recurring backup applies and `-` means it is not a
Longhorn volume.

- **App volumes:** the [recurring jobs](../../kubernetes/apps/longhorn-system/longhorn/jobs/recurring-job.yaml)
  set the schedule and retention. Snapshots need the original volume.
- **Immich's database:** the [base backup](../../kubernetes/apps/default/immich/cnpg/scheduled-backup.yaml)
  starts at 00:00 UTC, before Longhorn backs up Garage's index. A restored index
  only finds backups and WAL from before its snapshot.
- **OpenBao:** the
  [backup CronJob](../../kubernetes/apps/security/openbao/backup/cron-job.yaml)
  runs at 00:05 UTC with ten minutes for a delayed start and ten to finish.
  Confirm the object is readable from the restored Garage index before
  relying on it. The schedule alone cannot prove inclusion.
- **Hyper Backup damaged or deleted:** older copies are in the Storage Box
  snapshots, under `.zfs/snapshot/` in the main account. Copy the task folders
  out. [Rolling the box back](https://docs.hetzner.com/storage/storage-box/snapshots/)
  deletes everything newer, including newer snapshots.

## Offline access

Recovery must work without the NAS, cluster, phone or Vaultwarden. Keep these in
the [offline kit](https://github.com/mcsrobert/homelab/issues/1693), and keep
its location private:

- Git and Hetzner access, with second factors
- The password or key of each Hyper Backup task
- The age identities. Older backups may need
  [previous ones](../../kubernetes/bootstrap/README.md).
- The OpenBao static seal key for each backup you may restore. The recovery key
  cannot replace it.
- The OpenBao `breakglass` userpass credentials (valid for each snapshot you
  may restore) and the recovery key, for admin access when Authelia is
  unavailable (OpenBao 2.7 `generate-root` requires authentication)

After a credential or key change, update the kit and check it away from home:

1. Sign in to the Hetzner Storage Box and confirm that the three backup folders
   are there.
2. Confirm that the password or key of each task is readable.

Both checks passed in December 2026. A restore on a laptop is untested.
