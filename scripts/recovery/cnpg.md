# Recover a scratch Immich database

Use the recovery namespace and isolated Garage service from the Garage drill.
Check the current context, the service endpoints and the selected generation.
Require CNPG, the Barman plugin, OpenBao and the storage class printed by
the renderer. It inherits the checked-out Immich manifest. With local-path
the claim can stay pending until a pod is scheduled. Check free space on
eligible nodes and keep the scratch pod on its selected node.
Confirm the credentials still match the restored Garage index.
Stop if drill-db, its PVCs or drill-store already exist.

1. Choose a completed base backup from before the index snapshot. Record its
   ID and end LSN and the expected replay point. A production Backup object
   alone cannot prove the copy contains the base backup. Verify that ID
   during recovery. Stop if missing. No preflight S3 client is required.
2. Run `mise run recovery:cnpg YYYYMMDDTHHMMSS` from the repository
   root with the chosen Barman ID. Check the context, endpoint and ID.
   Record the printed image digest and confirm the PostgreSQL major version
   and extensions match the selected backup before starting. Create only
   the rendered resources in a separately approved operation. Confirm the
   policy matches the operator and DNS labels and current API endpoints.
   Regenerate if the endpoints change. The source plugin reads the scratch
   archive. No WAL archiver or retention policy is configured for the
   recovered instance.
3. Check `kubectl -n recovery get cluster.postgresql.cnpg.io drill-db`.
   Inspect recovery logs for the selected base backup, any WAL gaps and
   the final replay position. Create the pod from
   `mise run recovery:cnpg verify` to run `scripts/recovery/verify.sql`
   against the app database and read its logs. It retries, since the
   policy can refuse a new pod's first connections.
   Require a promoted primary, replay through at least the base backup end
   LSN and the expected recovery point. Compare the asset count with
   Immich's Administration → Server Stats, and check sample `originalPath`
   values in the copied `immich` share: Immich's `UPLOAD_LOCATION` is its
   root. Record gaps
   and elapsed time. Readiness alone does not establish a successful drill.
4. After recording results remove the scratch cluster, its claims, store
   and ExternalSecret before removing the policy and Garage.
   Check ownership before cleanup.

Verify the printed archive name against the selected backup, especially
after a production recovery. The disposable instance has no disruption
budget. A node drain can interrupt the drill. Clean up before maintenance.
