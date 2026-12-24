# Recovery

| What happened | Start here |
| --- | --- |
| One app's data is damaged or deleted | [Restore one app](app.md) |
| Immich's database is damaged | [Database](cnpg.md): point-in-time recovery, then returning to production |
| Files on a NAS share are deleted | Hyper Backup's Backup Explorer on the NAS |
| App data from more than 14 days ago | [Inspect another volume](longhorn.md#inspect-another-volume) from an older Hyper Backup version |
| The NAS is lost, the cluster still runs | [Replace the NAS](nas.md) |
| The cluster is lost | [Rebuild the cluster](rebuild.md) |

Use the [inventory](inventory.md) to find a backup. The `mise run recovery:*`
tasks only read the cluster and print manifests. Review each output and
create it with the printed context. Never replace an existing resource.

## Yearly Immich drill

Restores Immich's database from a Hyper Backup version next to production.
Next due in December 2027. Automated alerts cover failed or missed backups
between drills.

1. Lock a new Hetzner `cluster` version. [Stage](longhorn.md) `longhorn`,
   `garage` and `immich` from it on the NAS, and restore `garage-meta`.
   Record the version, the start time in UTC and the selected backup IDs.
2. Start a [scratch Garage](garage.md) on that metadata and the staged blocks.
3. Restore the [scratch database](cnpg.md), then record the SQL checks and
   the replay position. Check sample photos in the staged `immich` share.
4. Clean up in this order: `drill-db` and its claims, its policy, store and
   ExternalSecret, then Garage and its service, then the volume as described
   in [Longhorn](longhorn.md). Delete the `recovery` namespace last, after
   checking it holds only drill resources. Remove the NFS export and empty
   the `recovery` share.
5. Check production is healthy. Keep the previous verified version locked
   until this drill has passed.

Avoid node maintenance during a drill. The scratch database has one instance
and no disruption budget.

The [first drill](https://github.com/mcsrobert/homelab/issues/1153) passed on
20 December 2026 with 16,620 assets.
