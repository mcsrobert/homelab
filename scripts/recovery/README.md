# Immich recovery drill

For cluster loss start with [the rebuild procedure](rebuild.md).
Read the [recovery inventory](inventory.md) first. Keep the chosen
generation locked. Record the context, backup IDs, UTC timestamps and image
digests. The tasks render manifests or read metadata. Review each output
and use the printed context explicitly for separately approved creates.
Never replace an existing resource.

## Before going offline

Run each task with `--help` while online to cache its dependencies. Install
build tools if uv must build PyYAML from source. Repeat with
`UV_OFFLINE=1 mise run recovery:longhorn --help` and likewise for garage,
cnpg and hold. Keep the same checkout, interpreter and uv cache. Confirm the nodes
can obtain the pinned images.

## Order

1. Use `mise run recovery:inventory garage-meta` for registered backups.
   For a staged Hetzner store use the listing in [Longhorn](longhorn.md).
2. Follow [Longhorn](longhorn.md) to create the local drill-meta volume or
   the standalone restore Job and claim in recovery.
3. Start [Garage](garage.md) with the same source and ID. Verify the
   matching block copy and the garage service in recovery.
4. Recover [drill-db](cnpg.md) and record SQL checks and replay position.

## Cleanup

Avoid node maintenance during the drill. Single-replica storage can block
drains and scratch PostgreSQL has no disruption budget. After verification,
remove drill-db and its claims, database policy and credential references,
then Garage and its service. Follow the source-specific volume cleanup in
the linked guides. Remove the recovery namespace last after confirming it
contains only drill resources. Keep the verified backup.
