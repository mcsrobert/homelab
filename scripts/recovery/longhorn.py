import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys

import yaml

import repo
from cluster import Cluster

ROOT = repo.ROOT / "scripts/recovery"
SCRATCH_CLASS = "longhorn-no-backup"


def original_claim(cfg):
    try:
        labels = cfg.get("Labels") or {}
        mapping = json.loads(labels["KubernetesStatus"])
        if not all(isinstance(mapping[key], str) for key in ("namespace", "pvcName")):
            return "-"
        claim = f"{mapping['namespace']}/{mapping['pvcName']}"
        if re.fullmatch("[a-z0-9.-]+/[a-z0-9.-]+", claim):
            return claim
    except (KeyError, ValueError, TypeError):
        pass
    return "-"


def staged(store, volume):
    if volume and not re.fullmatch("[a-z0-9][a-z0-9.-]*", volume):
        raise SystemExit("Invalid volume ID")
    rows = {}
    for path in store.glob(f"backupstore/volumes/*/*/{volume or '*'}/backups/backup_*.cfg"):
        try:
            cfg = json.loads(path.read_text())
            if not isinstance(cfg, dict):
                raise ValueError
            completed = cfg.get("CreatedTime")
            if not completed:
                continue
            name = cfg["Name"]
            stamp = cfg["SnapshotCreatedAt"]
            for time in (stamp, completed):
                datetime.strptime(time, "%Y-%m-%dT%H:%M:%SZ")
            source = path.parents[1]
            metadata = json.loads((source / "volume.cfg").read_text())
            if metadata["Name"] != source.name or not re.fullmatch("[a-z0-9][a-z0-9.-]*", source.name):
                raise ValueError
            size = int(metadata["Size"])
            if not 0 <= int(cfg["Size"]) <= size or size <= 0:
                raise ValueError
        except (OSError, KeyError, TypeError, ValueError):
            raise SystemExit(f"Unreadable backup config {path}")
        if (
            not isinstance(name, str)
            or not re.fullmatch("backup-[a-z0-9-]+", name)
            or path.name != f"backup_{name}.cfg"
            or cfg.get("VolumeName") != source.name
            or name in rows
        ):
            raise SystemExit(f"Unexpected or duplicate backup in {path}")
        rows[name] = (stamp, completed, size, source.name, original_claim(cfg))
    if not rows:
        raise SystemExit(f"No completed {volume or 'Longhorn'} backups in staged store")
    return rows


def offsite(target, garage, backup, snapshot, inspect=False):
    job = yaml.safe_load((ROOT / "offsite-job.yaml").read_text())
    name = "drill-inspect" if inspect else "drill-meta"
    job["metadata"]["name"] = name
    job["metadata"]["annotations"] = {
        "recovery.home.arpa/backup": backup,
        "recovery.home.arpa/snapshot": snapshot,
        "recovery.home.arpa/volume": garage["volume"],
    }
    labels = {"recovery.home.arpa/restore": name}
    job["spec"]["template"]["metadata"] = {"labels": labels}
    policy = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": name, "namespace": "recovery"},
        "spec": {"podSelector": {"matchLabels": labels}, "policyTypes": ["Ingress", "Egress"]},
    }
    pod = job["spec"]["template"]["spec"]
    pod["securityContext"].update(garage["ids"])
    for volume in pod["volumes"]:
        if volume["name"] == "out":
            volume["persistentVolumeClaim"]["claimName"] = name
    scratch = repo.quantity(3 * garage["size"])
    (work,) = [volume for volume in pod["volumes"] if volume["name"] == "work"]
    work["emptyDir"]["sizeLimit"] = scratch
    pod["volumes"].append(
        {
            "name": "store",
            "nfs": {"server": target["server"], "path": repo.staging(target["path"])},
        }
    )
    container = pod["containers"][0]
    container["resources"]["requests"]["ephemeral-storage"] = scratch
    container["command"] = [
        "python3",
        "-c",
        (ROOT / "extract.py").read_text(),
        backup,
        snapshot,
        garage["volume"],
        str(garage["size"]),
    ]
    if inspect:
        container["command"].append("inspect")
    claim = {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": job["metadata"],
        "spec": {
            "storageClassName": SCRATCH_CLASS,
            "accessModes": ["ReadWriteOnce"],
            "resources": {"requests": {"storage": repo.quantity(2 * garage["size"])}},
        },
    }
    namespace = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {"name": "recovery"},
    }
    return {"apiVersion": "v1", "kind": "List", "items": [namespace, policy, claim, job]}


def local(get, target, garage, backup):
    url = target["url"]
    live = get("backuptargets.longhorn.io", "default")
    if (
        live["status"]["available"] is not True
        or live["spec"]["backupTargetURL"] != url
    ):
        raise SystemExit("Default target unavailable or unexpected")
    name = garage.get("destination", "drill-meta")
    if get("volumes.longhorn.io", name, "--ignore-not-found"):
        raise SystemExit(f"{name} already exists")
    status = get("backups.longhorn.io", backup)["status"]
    expected = {
        "state": "Completed",
        "volumeName": garage["volume"],
        "backupTargetName": "default",
        "url": f"{url}?backup={backup}&volume={garage['volume']}",
    }
    if (
        any(status.get(k) != v for k, v in expected.items())
        or status.get("volumeBackingImageName")
        or not status.get("snapshotCreatedAt")
    ):
        raise SystemExit(
            f"Expected a completed {garage['volume']}"
            " backup from the default store"
        )
    repo.checked_size(status.get("volumeSize"), garage["size"])
    if any(pv["spec"].get("csi", {}).get("volumeHandle") == name for pv in get("pv")["items"]):
        raise SystemExit(f"A PV still references {name}")
    return {
        "apiVersion": "longhorn.io/v1beta2",
        "kind": "Volume",
        "metadata": {
            "name": name,
            "namespace": "longhorn-system",
            "annotations": {"recovery.home.arpa/snapshot": status["snapshotCreatedAt"]},
        },
        "spec": {
            "fromBackup": status["url"],
            "backupTargetName": "default",
            "size": status["volumeSize"],
            "frontend": "blockdev",
            "dataEngine": "v1",
            "numberOfReplicas": 1,
            "accessMode": "rwo",
            "restoreVolumeRecurringJob": "disabled",
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("source", choices=["default", "offsite", "list"])
    parser.add_argument("backup", nargs="?")
    parser.add_argument("--store", type=Path)
    parser.add_argument("--volume", help="Explicit volume ID for general inspection")
    parser.add_argument("--max-size", help="Maximum allowed volume size for inspection, e.g. 2Gi")
    args = parser.parse_args(argv)
    if args.volume is not None and not re.fullmatch("[a-z0-9][a-z0-9.-]*", args.volume):
        parser.error("Invalid volume ID")
    if args.source == "list" and args.max_size is not None:
        parser.error("list takes no maximum")
    if args.source != "list" and (args.volume is None) != (args.max_size is None):
        parser.error("Inspection requires both --volume and --max-size")
    if args.source == "default" and args.store:
        parser.error("Staged stores require offsite mode")
    if args.volume and args.source != "list":
        garage = {
            "volume": args.volume,
            "size": repo.size(args.max_size),
            "destination": "drill-inspect",
            "ids": {"runAsUser": 65534, "runAsGroup": 65534, "fsGroup": 65534},
        }
    elif args.source != "list":
        garage = repo.garage()
    if args.source != "default":
        if not args.store:
            parser.error("--store must point to the mounted copy")
        rows = staged(args.store, args.volume if args.source == "list" else garage["volume"])
        if args.source == "list":
            if args.backup:
                parser.error("list takes no backup ID")
            print("BACKUP SNAPSHOT-UTC COMPLETED-UTC VOLUME-BYTES VOLUME ORIGINAL-CLAIM")
            for name, row in sorted(rows.items(), key=lambda entry: entry[1]):
                print(name, *row)
            return
        if args.backup not in rows:
            parser.error("Backup missing from staged store")
        snapshot, completed, size, _, _ = rows[args.backup]
        garage["size"] = repo.checked_size(size, garage["size"])
        print(f"Staged backup: {args.backup} snapshot: {snapshot} completed: {completed}", file=sys.stderr)
    if not re.fullmatch("backup-[a-z0-9-]+", args.backup or ""):
        parser.error("Invalid backup ID")
    cluster = Cluster()

    def get(*args):
        return cluster.get(*args, "-n", "longhorn-system")

    if get("namespace", "recovery", "--ignore-not-found"):
        raise SystemExit("Use a fresh recovery namespace")
    target = repo.backup_target()
    result = (
        offsite(target, garage, args.backup, snapshot, inspect=bool(args.volume))
        if args.source == "offsite"
        else local(get, target, garage, args.backup)
    )
    cluster.review(result)
