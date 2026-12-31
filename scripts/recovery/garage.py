import argparse
import json
import re
import sys

import repo
from cluster import Cluster
from longhorn import SCRATCH_CLASS


def preflight(get, target, source, backup, offsite, maximum):
    if offsite:
        if not re.fullmatch("backup-[a-z0-9-]+", backup):
            raise SystemExit("Invalid backup ID")
        job = get("job", "drill-meta", "-n", "recovery")
        pvc = get("pvc", "drill-meta", "-n", "recovery")
        snapshot = job["metadata"].get("annotations", {}).get("recovery.home.arpa/snapshot")
        for obj in (job, pvc):
            annotations = obj["metadata"].get("annotations", {})
            if (
                not snapshot
                or annotations.get("recovery.home.arpa/backup") != backup
                or annotations.get("recovery.home.arpa/volume") != source
                or annotations.get("recovery.home.arpa/snapshot") != snapshot
            ):
                raise SystemExit("Backup generation mismatch")
        if not any(
            c["type"] == "Complete" and c["status"] == "True"
            for c in job["status"].get("conditions", [])
        ):
            raise SystemExit("Restore Job incomplete")
        if (
            pvc["spec"]["storageClassName"] != SCRATCH_CLASS
            or pvc["status"]["phase"] != "Bound"
        ):
            raise SystemExit("Expected a bound scratch claim")
        print(f"Verify snapshot in recovery Job drill-meta logs for {backup}", file=sys.stderr)
        return snapshot
    volume = get("volumes.longhorn.io", "drill-meta", "-n", "longhorn-system")
    snapshot = volume["metadata"].get("annotations", {}).get("recovery.home.arpa/snapshot")
    status = volume["status"]
    url = volume["spec"].get("fromBackup", "")
    if not (
        snapshot
        and status["state"] == "detached"
        and status.get("restoreRequired") is False
        and url == f"{target}?backup={backup}&volume={source}"
    ):
        raise SystemExit("Expected a detached drill-meta restore from the local Garage backup")
    if any(
        pv["spec"].get("csi", {}).get("volumeHandle") == "drill-meta" for pv in get("pv")["items"]
    ):
        raise SystemExit("Volume already bound to a PV")
    if get("namespace", "recovery", "--ignore-not-found"):
        raise SystemExit("Use a fresh recovery namespace")
    print(f"Index snapshot: {snapshot}", file=sys.stderr)
    return repo.checked_size(volume["spec"].get("size"), maximum)


def render(garage, backup_id, get, *, offsite=False):
    config = garage["config"]
    image = garage["image"]
    print(f"Garage: {image}", file=sys.stderr)

    # Local binding needs the restored capacity. Off-site validation needs the snapshot timestamp.
    restored = preflight(
        get,
        repo.backup_target()["url"],
        garage["volume"],
        backup_id,
        offsite,
        garage["size"],
    )
    backup = backup_id if offsite else ""
    generation = json.dumps({"backup": backup, "snapshot": restored, "volume": garage["volume"]}) if backup else ""
    items = []

    def add(kind, name, spec=None, api="v1", **fields):
        metadata = {"name": name}
        if kind not in ("Namespace", "PersistentVolume"):
            metadata["namespace"] = "recovery"
        if spec is not None:
            fields["spec"] = spec
        items.append(dict(apiVersion=api, kind=kind, metadata=metadata, **fields))

    if not backup:
        add("Namespace", "recovery")
    labels = {"app": "drill-garage"}
    add(
        "NetworkPolicy",
        "garage",
        {
            "podSelector": {"matchLabels": labels},
            "policyTypes": ["Ingress", "Egress"],
            "egress": [],
            "ingress": [
                {
                    "from": [{"podSelector": {"matchLabels": {"cnpg.io/cluster": "drill-db"}}}],
                    "ports": [{"port": 3900}],
                }
            ],
        },
        "networking.k8s.io/v1",
    )
    if not backup:
        storage = {"storageClassName": SCRATCH_CLASS, "accessModes": ["ReadWriteOnce"]}
        capacity = repo.quantity(restored)
        add(
            "PersistentVolume",
            "drill-meta",
            dict(
                **storage,
                capacity={"storage": capacity},
                persistentVolumeReclaimPolicy="Retain",
                claimRef={"name": "drill-meta", "namespace": "recovery"},
                csi={
                    "driver": "driver.longhorn.io",
                    "volumeHandle": "drill-meta",
                    "fsType": "ext4",
                },
            ),
        )
        add(
            "PersistentVolumeClaim",
            "drill-meta",
            dict(**storage, volumeName="drill-meta", resources={"requests": {"storage": capacity}}),
        )
    add(
        "ExternalSecret",
        "region",
        {
            "secretStoreRef": {"kind": "ClusterSecretStore", "name": "openbao"},
            "data": [
                {"secretKey": "region", "remoteRef": {"key": "garage", "property": "S3_REGION"}}
            ],
        },
        "external-secrets.io/v1",
    )
    check = (repo.ROOT / "scripts/recovery/check_garage.py").read_text()
    common = {
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "resources": {"requests": {"cpu": "25m", "memory": "64Mi"}, "limits": {"memory": "512Mi"}},
    }
    mounts = [
        {"name": "meta", "mountPath": config["metadata_dir"]},
        {"name": "config", "mountPath": "/config"},
    ]
    # renovate: datasource=docker depName=docker.io/library/python versioning=docker
    check_tag = "3.15.3-alpine@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b"
    check_image = f"docker.io/library/python:{check_tag}"
    pod = {
        "automountServiceAccountToken": False,
        "restartPolicy": "Never",
        "securityContext": {
            "runAsNonRoot": True,
            **garage["ids"],
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "volumes": [
            {"name": "meta", "persistentVolumeClaim": {"claimName": "drill-meta"}},
            {"name": "config", "emptyDir": {"medium": "Memory"}},
            {"name": "blocks", "nfs": garage["blocks"]},
        ],
        "initContainers": [
            dict(
                **common,
                name="check",
                image=check_image,
                command=["python", "-c", check, generation, json.dumps(config)],
                volumeMounts=mounts,
                env=[
                    {
                        "name": "REGION",
                        "valueFrom": {"secretKeyRef": {"name": "region", "key": "region"}},
                    }
                ],
            )
        ],
        "containers": [
            dict(
                **common,
                name="garage",
                image=image,
                command=["/garage"],
                args=["-c", "/config/garage.toml", "server"],
                readinessProbe={"tcpSocket": {"port": 3900}},
                volumeMounts=mounts + [{"name": "blocks", "mountPath": config["data_dir"]}],
            )
        ],
    }
    if garage["affinity"]:
        pod["affinity"] = garage["affinity"]
    if backup:
        mounts[0]["subPath"] = "meta"
        pod["initContainers"][0]["volumeMounts"] = mounts + [
            {
                "name": "meta",
                "mountPath": "/generation.json",
                "subPath": "generation.json",
                "readOnly": True,
            }
        ]
    add("Pod", "garage", pod)
    items[-1]["metadata"]["labels"] = labels
    add("Service", "garage", {"selector": labels, "ports": [{"port": 3900}]})
    return {"apiVersion": "v1", "kind": "List", "items": items}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("source", choices=["default", "offsite"])
    parser.add_argument("backup_id")
    args = parser.parse_args(argv)
    if not re.fullmatch("backup-[a-z0-9-]+", args.backup_id):
        parser.error("Invalid backup ID")
    garage = repo.garage()
    cluster = Cluster()
    cluster.review(render(garage, args.backup_id, cluster.get, offsite=args.source == "offsite"))
