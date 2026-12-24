# Restore one app

Not rehearsed yet. Works for apps whose volume is named in Git, such as
`mealie-data`. Do not use it for:

- **Immich:** its database has [its own guide](cnpg.md).
- **Garage:** `garage-meta` must match the blocks on the NAS. See
  [replacing the NAS](nas.md).
- **OpenBao:** External Secrets would copy old credentials from it to every
  app within an hour. First suspend the `external-secrets` Kustomization and
  HelmRelease (namespace `security`) and scale its Deployment to 0. Then
  stop OpenBao's StatefulSet and take the safety backup as in steps 2 and 3
  below. Restore and check it as in step 3 of
  [the rebuild guide](rebuild.md#hold-applications-before-bootstrap). Resume
  External Secrets only once the credentials in OpenBao are current.

Habitica's database works too, but has [its own order](#habiticas-database).
T3 Code, Maddy, VictoriaLogs and VictoriaMetrics have no backups or snapshots.

1. Find the volume and pick a recovery point. Local snapshots go back about
   6 hours, backups 14 days.

   ```sh
   mise run recovery:inventory NAMESPACE/CLAIM
   mise run recovery:inventory --snapshots VOLUME
   ```

2. Stop the app, and wait until the volume is detached.

   ```sh
   flux suspend kustomization APP -n flux-system
   flux suspend helmrelease APP -n NAMESPACE
   kubectl scale deployment APP -n NAMESPACE --replicas=0
   ```

3. In the Longhorn UI, attach the volume in maintenance mode, take a backup
   and wait until it completes. This is the way back if the restore is worse.
   If Authelia or LLDAP is down, open the UI with
   `kubectl port-forward -n longhorn-system svc/longhorn-frontend 8000:80`.
4. Restore in the Longhorn UI.
   - **Snapshot:** revert to the snapshot, then detach the volume.
   - **Backup:** detach and delete the volume. This also deletes its PV and
     PVC. Restore the chosen backup under the **same name** with 3 replicas.
     Wait until the volume is detached and this prints `false`:

     ```sh
     kubectl get volumes.longhorn.io/VOLUME -n longhorn-system \
       -o jsonpath='{.status.restoreRequired}'
     ```

     Then put it back in the nightly backup, which a restore does not do:

     ```sh
     kubectl label volumes.longhorn.io/VOLUME -n longhorn-system \
       recurring-job-group.longhorn.io/backup=enabled
     ```

5. Start the app. Flux recreates a deleted PV and PVC.

   ```sh
   flux resume kustomization APP -n flux-system
   flux resume helmrelease APP -n NAMESPACE
   ```

6. Check the app's data. The BACKUP column of `recovery:inventory` must show
   the nightly job, and a new backup must exist the next day.

## Habitica's database

An hourly job writes to the database, and the operator restarts a stopped
StatefulSet. For step 2, stop them in this order:

1. Suspend the `habitica` Kustomization and HelmRelease, then the job. Wait
   until no `habitica-team-cron` Job is running.

   ```sh
   kubectl patch cronjob habitica-team-cron -n default \
     -p '{"spec":{"suspend":true}}'
   ```

2. Scale the `habitica` Deployment to 0.
3. Suspend the `mongodb-operator` Kustomization and HelmRelease (namespace
   `database`), and scale its Deployment to 0.
4. Wait until the Habitica and operator pods are gone, then scale the
   `habitica-mongodb` StatefulSet to 0.

A snapshot needs nothing else in step 4. The volume has a generated name, so
after restoring a backup, prebind its PV and PVC like OpenBao's in step 3 of
[the rebuild guide](rebuild.md#hold-applications-before-bootstrap). Otherwise
the StatefulSet creates an empty volume.

For step 5, scale the StatefulSet to 1, resume the operator and check the
database. Then resume `habitica`, which also starts the hourly job again.
