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

The claim was `default/garage-meta` during the December 2026 drill.
Search by volume ID across namespace changes.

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
- The Hetzner Hyper Backup tasks cover different data. `cluster` includes
  `longhorn`, `garage` and `immich`. The `personal` task covers personal
  shares, home directories and DSM settings. The `media` task covers media.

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
[desktop restore](rebuild.md#independent-access) is optional. Keep the last
verified Hyper Backup version locked.

Keep Git access, second factors and required age identities offline too.
Keep custody details private.

## Annual Immich restore

Rely on automated notifications for failed or missed backups between tests.
Once a year, repeat the [Immich drill](README.md) with a new locked
Hetzner `cluster` version. Stage `longhorn`, `garage` and `immich` from
that same version in separate scratch paths. Record the version and time
zone. Check that the Longhorn backup finished before the NAS backup began.

Trace the selected version through the restored Longhorn backup store to
`garage-meta`. Pair it with a writable copy of the restored Garage blocks.
Keep the test instance isolated from production peers and archives. Recover
a scratch PostgreSQL cluster and compare its replay point and sample records
with the restored media. Record the backup IDs, elapsed time and any gaps.

After cleanup, remove the temporary NFS export and verify production
workloads and backups are healthy. Keep the previous verified version
locked until the new restore passes.

The [20 December 2026 drill](https://github.com/mcsrobert/homelab/issues/1153)
used the 03:00 CET (02:00 UTC) cluster version and 00:38:09 UTC Garage
snapshot. In summer, 03:00 CEST is 01:00 UTC.
The restore Job and Garage took about 30 seconds each. PostgreSQL took under
two minutes and replayed to 34/86000028. All five sampled originals existed
among 16,620 asset records. Download and staging time were not recorded.

## When recovering other applications

Use these checks as needed. For cluster loss, follow the
[rebuild procedure](rebuild.md).

### OpenBao and bootstrap keys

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

### Application data

Restore independent writable copies with compatible pinned versions.
Isolate peers, outbound mail, automations, radios and production archives.
Do not start a writer against an empty replacement claim.

- OpenBao first. Check the Raft data directory before startup, prevent
  self-initialization, verify the expected seal generation and unsealed
  status in isolation. Compare the expected mount names and non-secret
  metadata with a dated inventory to rule out an empty store. Never
  inspect stored secret values.
- Vaultwarden, LLDAP and Authelia. Recover complete directories including
  SQLite journals, run integrity checks offline, then verify a test login
  and a known Vaultwarden test attachment. Keep dependencies and
  credentials from the same generation.
- Habitica. Restore the complete MongoDB data volume with its journal and
  matching replica set identity. Check startup recovery, collection counts
  and a test account. The separate logs claim currently inherits daily
  backups. Keep it until diagnostic retention is decided.
- Home Assistant and Zigbee2MQTT. Check configuration and history against
  a known device and confirm the coordinator backup matches the inventory.
  Keep radio hardware and production brokers disconnected during the drill.
- Mealie and media apps. Check SQLite integrity with journals present,
  then verify a known recipe, library entry and download configuration.
  Keep downloads and external network access disabled.
- Mosquitto and Ring MQTT. Check retained test messages and configuration
  with an isolated broker. Keep production bridges and devices disconnected.
- T3 Code home and Tailscale state, Maddy state and observability volumes
  use classes without recurring backups. Unpublished work, queued mail
  and history may be lost.
