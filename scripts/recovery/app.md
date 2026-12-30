# Restore one app

Not rehearsed yet. Follows the [One app path](README.md#one-app).

| App | How |
| --- | --- |
| Most apps | The steps below |
| Habitica | The steps below, with [its own stop and start order](#habitica) |
| OpenBao | Prefer a [Raft snapshot from Garage](#openbao); Longhorn restore is the fallback |
| Immich | Its data is in [the database](cnpg.md) and on the NAS |
| Garage | Its index must match the blocks. See [replacing the NAS](nas.md) |
| `immich-model-cache`, Maddy, T3 Code, VictoriaLogs, VictoriaMetrics | No backups |

## 1. Pick a recovery point

```sh
mise run recovery:inventory NAMESPACE/CLAIM
mise run recovery:inventory --snapshots VOLUME
```

Snapshots go back about 6 hours, backups 14 days. Pick one from before the
damage, for the volume the app uses now: a snapshot with READY `yes`, or a
backup with STATE `Completed`.

## 2. Stop the app

```sh
flux suspend kustomization APP -n flux-system
flux suspend helmrelease APP -n NAMESPACE
kubectl scale deployment APP -n NAMESPACE --replicas=0
```

Wait until the volume is detached in the Longhorn UI. If you cannot log in
because Authelia or LLDAP is down, open the UI on <http://localhost:8000> with:

```sh
kubectl port-forward -n longhorn-system svc/longhorn-frontend 8000:80
```

## 3. Take a safety backup

In the Longhorn UI, attach the volume in maintenance mode, take a backup and
wait until it completes. If the restore turns out worse, this is the way back.

## 4. Restore the volume

**From a snapshot:** revert to it, then detach the volume. Go to step 5.

**From a backup:**

1. Detach and delete the volume. This also deletes its PV and PVC.
2. Restore the backup under the **same name** with 3 replicas.
3. Wait until the volume is detached and this prints `false`:

   ```sh
   kubectl get volumes.longhorn.io/VOLUME -n longhorn-system \
     -o jsonpath='{.status.restoreRequired}'
   ```

4. Put it back in the nightly backup. A restore does not do that.

   ```sh
   kubectl label volumes.longhorn.io/VOLUME -n longhorn-system \
     recurring-job-group.longhorn.io/backup=enabled
   ```

## 5. Start the app

Flux recreates a deleted PV and PVC, and scales the app back up.

```sh
flux resume kustomization APP -n flux-system
flux resume helmrelease APP -n NAMESPACE
```

## 6. Check it

- The app shows the expected data.
- `recovery:inventory` shows the nightly job in the BACKUP column.
- A new backup exists the next day.

## Volumes with a generated name

The volumes of OpenBao and Habitica's database are not in Git. If their claim is
missing, the StatefulSet creates an empty volume. So after restoring a backup of
one of them, and before starting the app, create the PV and claim yourself.

Longhorn stores the claim with each backup, so
`mise run recovery:inventory NAMESPACE/CLAIM` also finds the backups on a new
cluster. Restore one as in step 4, under the new name from this table:

| App | VOLUME | CLAIM | NAMESPACE |
| --- | --- | --- | --- |
| OpenBao | `openbao-data` | `data-openbao-0` | `security` |
| Habitica | `habitica-mongodb-data` | `data-volume-habitica-mongodb-0` | `default` |

```yaml
apiVersion: v1
kind: PersistentVolume
metadata:
  name: VOLUME
spec:
  capacity:
    storage: 2Gi
  accessModes: [ReadWriteOnce]
  persistentVolumeReclaimPolicy: Retain
  storageClassName: longhorn
  claimRef:
    namespace: NAMESPACE
    name: CLAIM
  csi:
    driver: driver.longhorn.io
    fsType: ext4
    volumeHandle: VOLUME
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  namespace: NAMESPACE
  name: CLAIM
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: longhorn
  volumeName: VOLUME
  resources:
    requests:
      storage: 2Gi
```

Check that the size still matches the volume. Continue only once the claim is
Bound to that volume.

## Habitica

An hourly job writes to the database, and the MongoDB operator restarts a
stopped StatefulSet.

**Stop**, instead of step 2:

1. Suspend the `habitica` Kustomization and HelmRelease (namespace `default`).
2. Suspend the hourly job, and wait until no `habitica-team-cron` Job runs.

   ```sh
   kubectl patch cronjob habitica-team-cron -n default \
     -p '{"spec":{"suspend":true}}'
   ```

3. Scale the `habitica` Deployment to 0.
4. Suspend the `mongodb-operator` Kustomization and HelmRelease (namespace
   `database`), and scale its Deployment to 0.
5. Once the Habitica and operator pods are gone, scale the `habitica-mongodb`
   StatefulSet to 0.

**Start**, instead of step 5:

1. After restoring a backup, [create its PV and
   claim](#volumes-with-a-generated-name).
2. Scale the `habitica-mongodb` StatefulSet to 1.
3. Resume the `mongodb-operator` Kustomization and HelmRelease, and check the
   database.
4. Resume the `habitica` Kustomization and HelmRelease. This also starts the
   hourly job again.

## OpenBao

External Secrets copies OpenBao's credentials to every app within an hour. After
a restore those can be old, so keep it stopped until they are checked.

Prefer restoring from a daily logical Raft snapshot in Garage's
`openbao-raft-backups` bucket (`openbao-raft-<UTC-stamp>.snap`, 30 kept). Raft
snapshots are application-consistent and encrypted by OpenBao's barrier key,
whereas Longhorn snapshots and backups are crash-consistent.

### Raft snapshot restore from Garage

1. Stop External Secrets and backup runs:
   - Stop `external-secrets` (namespace `security`) as in
     [step 2](#2-stop-the-app).
   - Suspend `openbao-backup` so Flux does not run or prune backups during
     recovery, and wait until no `openbao-raft-backup` Job is running:

     ```sh
     flux suspend kustomization openbao-backup -n flux-system
     kubectl patch cronjob openbao-raft-backup -n security \
       -p '{"spec":{"suspend":true}}'
     ```

2. Preserve the damaged data before overwriting OpenBao: take a safety Longhorn
   backup of OpenBao's volume (`data-openbao-0`) in the Longhorn UI and wait for
   it to complete. If OpenBao is still serving requests, you can also take a
   current Raft snapshot locally as an extra copy. Keep the damaged data until
   the restored store is checked.
3. [Fetch a snapshot](#fetch-a-raft-snapshot) from before the damage.
   Check the [seal key](#openbao-seal-key).
4. If the store runs, authenticate as an admin. If it cannot start:
   - Confirm the safety backup is complete. Suspend OpenBao as in
     [step 2](#2-stop-the-app), scaling the StatefulSet instead.
   - Remove `initialize` in Git. Once the old volume is detached, preserve
     it with a Retain reclaim policy before removing the damaged claim.
   - Resume OpenBao with the updated configuration. Verify that
     `data-openbao-0` binds to a new volume, then
     [initialize the clean volume](#initialize-a-clean-volume).
5. [Apply and verify](#apply-and-verify-a-raft-snapshot). Until verification
   passes, keep the safety backup and leave External Secrets and backups
   stopped.
6. Restore `initialize` if removed. It only runs on a new store, so compare
   OpenBao's policies and roles with the block, and add or update those that
   differ. [Reconcile the credentials](#reconcile-openbaos-credentials), resume
   External Secrets, then resume `openbao-backup`. Confirm the CronJob is
   unsuspended and a fresh backup succeeds.

### Fetch a Raft snapshot

Use production Garage for a single-store restore if healthy. For a drill,
rebuild or damaged Garage, use [scratch Garage](garage.md). Forward port 3900
from `svc/garage` in `storage` or `recovery`, respectively.

Use the read-only `recovery` key. If OpenBao is down, an operator can retrieve
it from the selected Garage's own index with `garage key info recovery`
and its secret display option. Scratch Garage uses `-c /config/garage.toml`.
Keep credentials out of arguments and logs. Use a private temporary config
and remove it immediately after use.

Download the selected object from `openbao-raft-backups` using an S3 client
pointed at the forwarded port. Record its name and check `gzip -t SNAPSHOT`
and `tar -tzf SNAPSHOT`. Require `meta.json`, `state.bin`, `SHA256SUMS` and
`SHA256SUMS.sealed`.

### OpenBao seal key

If the static seal key has changed, restore the previous key from the offline
kit into the SOPS-encrypted `openbao-secrets`. Set `previous_key` to its file
and `previous_key_id` to its original ID in OpenBao's HelmRelease. Confirm
the running pod picked up the change before applying a snapshot.

### Initialize a clean volume

Only on a confirmed new volume with `initialize` removed, port-forward
`pod/openbao-0` in `security` on 8200. Set `BAO_ADDR=https://127.0.0.1:8200`
and point `BAO_CACERT` at `ca.crt` from `openbao-internal-tls`.
Require `bao status` to report `Initialized: false`. Run `bao operator init`
once. Authenticate with the temporary root token via the interactive
`bao login` prompt. Keep initialization output private.

### Apply and verify a Raft snapshot

1. On the active instance, record the UTC start time and submit only the
   selected snapshot. Never use `-force`. If seal verification fails, stop
   and check the [seal key](#openbao-seal-key).

   ```sh
   start=$(date -u +%Y-%m-%dT%H:%M:%SZ)
   bao operator raft snapshot restore SNAPSHOT
   ```

2. Restore runs asynchronously. Wait for this attempt's logs to show
   `applying snapshot`, then `restored user snapshot`, then
   `post-unseal setup complete` in the same pod without a restart or errors.
   Recheck while in progress. Stop on failure or missing evidence.

   ```sh
   kubectl logs -n security pod/openbao-0 --since-time="$start" |
     grep -E 'applying snapshot|restored user snapshot|post-unseal|ERROR'
   ```

3. Require `bao status` to show initialized and unsealed. Clear any exported
   `BAO_TOKEN` and log in again with snapshot-era credentials. Without
   Authelia, use `bao login -method=userpass username=breakglass`.
   Confirm expected paths with `bao kv list homelab` and compare a known
   KV version or update time against the selected recovery point using
   `bao kv metadata get`. If the damage is still present or the expected
   state cannot be confirmed, stop. Return to the calling procedure only
   after these checks pass.

### Reconcile OpenBao's credentials

Before starting External Secrets, update credentials that changed since the
backup and add those created after it. Check that OpenBao has every path and
property that an `ExternalSecret` in Git reads.

Before resuming `openbao-backup`, check in Garage that the `openbao-raft-backups`
bucket exists, that the `openbao-raft-backup` key may read and write it and that
the `recovery` key may read it. The key must match `homelab/garage/keys/openbao`.
After resuming it, check that the ExternalSecret `openbao-raft-backup-garage-key`
is `SecretSynced`.

### OpenBao Longhorn volume restore (fallback)

Use this only if Garage is unavailable or you need a snapshot newer than the
last daily Raft snapshot.

1. Stop External Secrets as in [step 2](#2-stop-the-app). It is
   `external-secrets` in namespace `security`.
2. Suspend `openbao-backup` (`flux suspend kustomization openbao-backup -n
   flux-system`), patch `openbao-raft-backup` to `suspend: true`, and wait until
   no backup Job runs.
3. Stop OpenBao the same way. It is a StatefulSet, `openbao`, in namespace
   `security`.
4. Take a safety backup and restore the volume, as in steps 3 and 4. After
   restoring a backup, [create its PV and
   claim](#volumes-with-a-generated-name).
5. Change OpenBao's `helm-release.yaml` in Git:
   - Remove the `initialize` block, so an empty volume is not set up as a new
     store.
   - If the static seal key changed since the backup, put the old key from the
     offline kit back in `secret.sops.yaml`, encrypted with SOPS. Point
     `previous_key` at its file and set its original ID as `previous_key_id`.
6. Start OpenBao. Check that it unseals and has the existing data. Then put the
   `initialize` block back. It only runs on a new store, so compare OpenBao's
   policies and roles with the block, and add or update those that differ.
7. [Reconcile the credentials](#reconcile-openbaos-credentials). Only then start
   External Secrets and resume `openbao-backup`.
