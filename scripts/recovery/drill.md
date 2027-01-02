# Yearly Immich drill

Proves that Immich's database and photos can be restored from Hetzner. It runs
next to production and does not change it. Next due in December 2027.

1. **Volume.** Lock a new Hetzner `cluster` version, stage it and
   [restore `garage-meta`](longhorn.md#from-a-hyper-backup-version).
2. **Garage.** Start a [scratch Garage](garage.md) on that volume and the staged
   blocks.
   - **Yearly drill only.** Check the upload Job's `Backup complete` log
     for the day of the index snapshot. Confirm the upload finished before
     that snapshot. [Check the exact object](app.md#fetch-a-raft-snapshot)
     from scratch Garage. Record its name and remove the local copy. Stop
     the drill if the evidence is missing or the object is unreadable.
     Never apply it to production.
   - **NAS or Immich recovery.** Record any known Raft backup gap and go
     straight to the database check. No OpenBao object or log is required.
3. **Database.** Restore a [scratch database](cnpg.md#scratch-restore) from it.
   Run the checks and look up sample photos in the staged `immich` share.
4. **Clean up**, in this order:
   1. `drill-db` and its claims, then its policy, store and ExternalSecret
   2. Garage and its service
   3. The volume and the staged copy, as described in
      [Longhorn](longhorn.md#clean-up)
   4. The `recovery` namespace, after checking it holds only drill resources
5. **Finish.** Check that production is healthy. Unlock the previous verified
   version only now.

Record the Hyper Backup version, backup IDs, replay position, check results, any
gaps and the time each step took, including staging.

Avoid node maintenance during the drill.

## Results

| Date | Result | Time |
| --- | --- | --- |
| [20 December 2026](https://github.com/mcsrobert/homelab/issues/1153#issuecomment-7888467008) | Passed: 16,620 assets, 5 of 5 sample photos found | About 3 minutes, excluding staging |
