# Restore one app

Not rehearsed yet. Follows the [One app path](README.md#one-app).

| App | How |
| --- | --- |
| Most apps | The steps below |
| Habitica | The steps below, with [its own stop and start order](#habitica) |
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
   `initialize` block back. It only runs on a new store, so compare OpenBao's
   policies and roles with the block, and add or update those that differ.
6. Update credentials that changed after the backup. If a `generated/` value is
   missing, add it back from the app's Secret, or External Secrets may create a
   new one that does not match the app's data. Then mark its path as managed by
   External Secrets, which otherwise refuses to add other values to it:

   ```sh
   bao kv metadata patch -mount=homelab \
     -custom-metadata=managed-by=external-secrets generated/APP
   ```

7. Start External Secrets.
