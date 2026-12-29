# Restore one app

Not rehearsed yet. Follows the [One app path](README.md#one-app).

| App | How |
| --- | --- |
| Most apps | The steps below |
| Habitica | Prefer a [logical dump from Garage](#habitica); Longhorn restore is the fallback |
| OpenBao | [Its own order](#openbao), so apps do not get old credentials |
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

Prefer restoring from a daily logical `mongodump` archive in Garage's
`habitica-mongodb-backups` bucket (`habitica-mongodb-<UTC-stamp>.archive.gz`,
30 kept). The dumps use `--oplog` for point-in-time WiredTiger consistency,
whereas Longhorn snapshots and backups are crash-consistent.

### Logical restore from Garage

1. Stop writers to Habitica's database:
   - Suspend the `habitica` and `habitica-mongodb` Kustomizations and the
     `habitica` HelmRelease (namespace `default`) so Flux does not re-enable
     the CronJobs while restoring.
   - Suspend `habitica-team-cron` and `habitica-mongodb-backup`, and wait until
     no Job from either CronJob runs:

     ```sh
     kubectl patch cronjob habitica-team-cron -n default \
       -p '{"spec":{"suspend":true}}'
     kubectl patch cronjob habitica-mongodb-backup -n default \
       -p '{"spec":{"suspend":true}}'
     ```

   - Scale the `habitica` Deployment to 0.
2. Take a safety copy before overwriting production: trigger a manual Longhorn
   backup of `habitica-mongodb`'s volume in the Longhorn UI (or take a fresh
   `mongodump` via the port-forward below) and wait for it to finish, keeping
   the damaged data until the restore is verified.
3. Download the archive from `habitica-mongodb-backups` in Garage (or from a
   [scratch Garage](garage.md) if production Garage is damaged). Because
   NetworkPolicies restrict Garage port `3900` to approved pods, forward it to
   your workstation and fetch with `rclone` or `aws s3` using the read-only
   `garage/keys/recovery` key (or `garage/keys/habitica`):

   ```sh
   kubectl port-forward -n storage svc/garage 3900:3900
   # Or, if reading from a scratch Garage:
   kubectl port-forward -n recovery svc/garage 3900:3900
   ```

4. Verify the archive in a local scratch MongoDB 8.3 container (listening on
   `127.0.0.1:27017`) before touching production, using
   `mongorestore --host=127.0.0.1:27017 --gzip --archive=ARCHIVE --oplogReplay`.
   Check the expected collections and document counts in the `habitica`
   database, then re-dump `habitica` from the verified scratch instance (where
   nothing else writes):

   ```sh
   mongodump --host=127.0.0.1:27017 --db=habitica --gzip --archive=SCRATCH_ARCHIVE
   ```

5. Load the verified `habitica` database into `habitica-mongodb` over a
   port-forward from your workstation on a distinct local port (`27018`) so it
   does not collide with the local scratch container on `27017` (NetworkPolicies
   restrict port `27017` in-cluster, and `directConnection=true` avoids
   replica-set discovery returning cluster-only hostnames):

   ```sh
   kubectl port-forward -n default pod/habitica-mongodb-0 27018:27017
   ```

   - Drop any extra collections created after the backup individually if needed
     (`mongorestore --drop` only drops collections present in the archive, and
     the `habitica` user has `readWrite` on `habitica`, which permits
     `dropCollection` but not `dropDatabase`), then load `SCRATCH_ARCHIVE` with
     the `habitica` user from `habitica-mongodb-auth` (omitting the password
     from the URI so `mongorestore` prompts interactively):

     ```sh
     mongorestore \
       --uri='mongodb://habitica@127.0.0.1:27018/habitica?authSource=admin&directConnection=true' \
       --drop --gzip --archive=SCRATCH_ARCHIVE
     ```

   - Alternatively, restore directly from the original archive with
     `--nsInclude='habitica.*' --drop` (omitting `--oplogReplay`, which
     `mongorestore` cannot combine with `--nsInclude`; note this skips the
     oplog and is not point-in-time consistent across collections).
6. Resume the `habitica-mongodb` and `habitica` Kustomizations and the
   `habitica` HelmRelease (which re-enables both CronJobs). Verify Habitica's
   data and trigger a fresh backup Job to confirm backups still succeed.

### Longhorn volume restore (fallback)

Use this only if Garage is unavailable or you need a snapshot newer than the
last daily dump. An hourly job and the backup CronJob write to or read the
database, and the MongoDB operator restarts a stopped StatefulSet.

**Stop**, instead of step 2:

1. Suspend the `habitica` and `habitica-mongodb` Kustomizations and the
   `habitica` HelmRelease (namespace `default`).
2. Suspend `habitica-team-cron` and `habitica-mongodb-backup`, and wait until
   no Job from either CronJob runs:

   ```sh
   kubectl patch cronjob habitica-team-cron -n default \
     -p '{"spec":{"suspend":true}}'
   kubectl patch cronjob habitica-mongodb-backup -n default \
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
3. Resume the `mongodb-operator` Kustomization and HelmRelease, then resume
   the `habitica-mongodb` Kustomization and check the database.
4. Resume `habitica-mongodb-backup` and the `habitica` Kustomization and
   HelmRelease. This also starts the hourly job again.

## OpenBao

External Secrets copies OpenBao's credentials to every app within an hour. After
a restore those can be old, so keep it stopped until they are checked.

1. Stop External Secrets as in [step 2](#2-stop-the-app). It is
   `external-secrets` in namespace `security`.
2. Stop OpenBao the same way. It is a StatefulSet, `openbao`, in namespace
   `security`.
3. Take a safety backup and restore the volume, as in steps 3 and 4. After
   restoring a backup, [create its PV and
   claim](#volumes-with-a-generated-name).
4. Change OpenBao's `helm-release.yaml` in Git:
   - Remove the `initialize` block, so an empty volume is not set up as a new
     store.
   - If the static seal key changed since the backup, put the old key from the
     offline kit back in `secret.sops.yaml`, encrypted with SOPS. Point
     `previous_key` at its file and set its original ID as `previous_key_id`.
5. Start OpenBao. Check that it unseals and has the existing data. Then put the
   `initialize` block back.
6. Update credentials that changed after the backup. Only then start External
   Secrets.
