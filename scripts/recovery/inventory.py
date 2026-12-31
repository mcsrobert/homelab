import argparse
import json
import re
import subprocess

from cluster import Cluster


def original_claim(backup):
    for section in ("status", "spec"):
        labels = backup.get(section, {}).get("labels") or {}
        try:
            mapping = json.loads(labels.get("KubernetesStatus"))
        except (ValueError, TypeError):
            continue
        if isinstance(mapping, dict) and all(
            isinstance(mapping.get(key), str) and mapping[key]
            for key in ("namespace", "pvcName")
        ):
            return f"{mapping['namespace']}/{mapping['pvcName']}"
    return "-"


def schedule(labels, jobs):
    direct = "recurring-job.longhorn.io/"
    group = "recurring-job-group.longhorn.io/"
    if not any(key.startswith((direct, group)) for key in labels):
        labels = {group + "default": "enabled"}
    matches = []
    for job in jobs:
        name = job["metadata"]["name"]
        spec = job["spec"]
        if spec["task"] != "backup":
            continue
        if labels.get(direct + name) == "enabled" or any(
            labels.get(group + g) == "enabled" for g in spec.get("groups") or []
        ):
            matches.append(f"{name} ({spec['cron']}, retain {spec['retain']})")
    return ", ".join(sorted(matches)) or "none"


def claims(items, schedules, selection=None):
    rows = []
    for item in items:
        metadata = item["metadata"]
        spec = item.get("spec", {})
        volume = spec.get("volumeName") or "-"
        if selection and selection not in (
            volume,
            f"{metadata['namespace']}/{metadata['name']}",
        ):
            continue
        rows.append(
            (
                metadata["namespace"],
                metadata["name"],
                volume,
                spec.get("storageClassName") or "-",
                schedules.get(volume, "-"),
            )
        )
    return sorted(rows)


def generations(backups, selection=None):
    rows = []
    for backup in backups:
        status = backup.get("status", {})
        claim = original_claim(backup)
        if selection and selection not in (status.get("volumeName"), claim):
            continue
        rows.append(
            (
                status.get("backupTargetName") or "-",
                status.get("volumeName") or "-",
                claim,
                backup["metadata"]["name"],
                status.get("state") or "-",
                status.get("snapshotCreatedAt") or "-",
                status.get("backupCreatedAt") or "-",
            )
        )
    return sorted(
        rows, key=lambda row: (row[0], row[1], row[5] == "-", row[5], row[3])
    )


def table(header, rows):
    rows = [header, *rows]
    widths = [max(map(len, column)) for column in zip(*rows)]
    for row in rows:
        print(
            "  ".join(value.ljust(width) for value, width in zip(row, widths)).rstrip()
        )


def snapshots(items, volume):
    rows = []
    for item in items:
        if item["spec"].get("volume") != volume:
            continue
        status = item.get("status", {})
        ready = (
            status.get("readyToUse") is True
            and status.get("userCreated") is True
            and not status.get("markRemoved")
            and not status.get("error")
            and not item["metadata"].get("deletionTimestamp")
        )
        rows.append((
            status.get("creationTime") or "-",
            item["metadata"]["name"],
            "yes" if ready else "no",
        ))
    return sorted(rows, key=lambda row: (row[0] == "-", row))


def databases(items, name):
    rows = []
    for item in items:
        if item["spec"]["cluster"]["name"] != name:
            continue
        status = item.get("status", {})
        method = status.get("method") or item["spec"].get("method") or "-"
        rows.append(tuple(status.get(key) or "-" for key in (
            "backupId", "phase", "stoppedAt", "beginWal", "endWal", "endLSN"
        )) + (method, item["metadata"]["name"]))
    return sorted(rows, key=lambda row: (row[0] == "-", row))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "selection", nargs="?", help="Volume or historical namespace/claim"
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--snapshots", metavar="VOLUME", help="List local snapshots for a volume ID")
    modes.add_argument("--postgres", metavar="NAMESPACE/CLUSTER", help="List CNPG backup and WAL metadata")
    args = parser.parse_args(argv)
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if args.selection is not None and (args.snapshots is not None or args.postgres is not None):
        parser.error("Use a selection or a discovery flag separately")
    if args.snapshots is not None:
        if len(args.snapshots) > 63 or not re.fullmatch(rf"{label}(?:\.{label})*", args.snapshots):
            parser.error("Expected a Longhorn volume ID")
        records = Cluster(report=True).get("snapshots.longhorn.io", "-n", "longhorn-system",
                                "-l", f"longhornvolume={args.snapshots}")
        table(("CREATED", "LOCAL-SNAPSHOT", "READY"), snapshots(records["items"], args.snapshots))
        return
    if args.postgres is not None:
        if not re.fullmatch(f"{label}/{label}", args.postgres):
            parser.error("Expected namespace/cluster")
        namespace, name = args.postgres.split("/")
        records = Cluster(report=True).get("backups.postgresql.cnpg.io", "-n", namespace)
        print("CNPG metadata only. Verify archive contents and WAL continuity by restoring.")
        table(("ID", "PHASE", "STOPPED", "BEGIN-WAL", "END-WAL", "END-LSN", "METHOD", "RESOURCE"),
              databases(records["items"], name))
        return
    cluster = Cluster(report=True)
    print("Persistent volume claims")
    pvcs = cluster.get("pvc", "--all-namespaces")["items"]

    def items(kind):
        return cluster.get(kind, "-n", "longhorn-system")["items"]

    jobs = items("recurringjobs.longhorn.io")
    schedules = {}
    for volume in items("volumes.longhorn.io"):
        metadata = volume["metadata"]
        pv = volume.get("status", {}).get("kubernetesStatus", {}).get("pvName")
        schedules[pv or metadata["name"]] = schedule(metadata.get("labels") or {}, jobs)
    table(
        ("NAMESPACE", "CLAIM", "VOLUME", "CLASS", "BACKUP"),
        claims(pvcs, schedules, args.selection),
    )
    print("\nBackup targets", flush=True)
    subprocess.run(
        [
            *cluster.command, "get", "-n", "longhorn-system",
            "backuptargets.longhorn.io",
            "-o",
            "custom-columns=TARGET:.metadata.name,AVAILABLE:.status.available,LAST-SYNC:.status.lastSyncedAt",
        ],
        check=True,
    )
    print(
        "\nLonghorn backups (historical claims, oldest snapshot first per target and volume)"
    )
    table(
        (
            "TARGET",
            "VOLUME",
            "ORIGINAL-CLAIM",
            "BACKUP",
            "STATE",
            "SNAPSHOT-TIME",
            "BACKUP-TIME",
        ),
        generations(items("backups.longhorn.io"), args.selection),
    )
