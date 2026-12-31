import re
import sys
import tomllib
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[2]
APPS = ROOT / "kubernetes/apps"
UNITS = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40}


def settings():
    path = ROOT / "kubernetes/meta/settings/cluster-settings.yaml"
    return yaml.safe_load(path.read_text())["data"]


def substitute(text):
    values = settings()
    return re.sub(r"\$\{(\w+)\}", lambda m: str(values.get(m[1], m[0])), text)


def component(app, name="app"):
    pattern = f"*/{app}/{name}" if name else f"*/{app}"
    matches = sorted(path for path in APPS.glob(pattern) if path.is_dir())
    if len(matches) != 1:
        raise SystemExit(f"Expected one {pattern} in {APPS}, found {len(matches)}")
    return matches[0]


def manifests(path, kind):
    docs = [
        doc
        for doc in yaml.safe_load_all(substitute(path.read_text()))
        if doc and doc.get("kind") == kind
    ]
    if not docs:
        raise SystemExit(f"No {kind} in {path}")
    return docs


def manifest(path, kind):
    (doc,) = manifests(path, kind)
    return doc


def size(quantity):
    match = re.fullmatch(r"([0-9]+)(Ki|Mi|Gi|Ti)", str(quantity))
    if not match:
        raise SystemExit(f"Unsupported size {quantity}")
    return int(match[1]) * UNITS[match[2]]


def quantity(count):
    for unit in ("Ti", "Gi", "Mi", "Ki"):
        if count % UNITS[unit] == 0:
            return f"{count // UNITS[unit]}{unit}"
    raise SystemExit(f"Unsupported size {count}")


def staging(path):
    path = PurePosixPath(path)
    if (
        not path.is_absolute()
        or not path.name
        or ".." in path.parts
        or "recovery" in path.parts
        or "${" in str(path)
    ):
        raise SystemExit(f"Unsupported NAS path {path}")
    return str(path.parent / "recovery" / path.name)


def backup_target():
    release = manifest(component("longhorn") / "helm-release.yaml", "HelmRelease")
    url = release["spec"]["values"]["defaultBackupStore"]["backupTarget"]
    parts = urlsplit(url)
    if (
        parts.scheme != "nfs"
        or "${" in url
        or not parts.hostname
        or parts.port is not None
        or parts.username
        or parts.query
        or parts.fragment
        or not parts.path.startswith("/")
    ):
        raise SystemExit(f"Unsupported Longhorn backup target {url}")
    return {"url": url, "server": parts.hostname, "path": parts.path}


def namespace(app, name="app"):
    for ks in manifests(component(app, None) / "ks.yaml", "Kustomization"):
        if ks["spec"]["path"].endswith(f"/{app}/{name}"):
            return ks["spec"]["targetNamespace"]
    raise SystemExit(f"No {app} Kustomization")


def operator_namespace():
    return namespace("cloudnative-pg")


def mounted(persistence, path):
    matches = [
        entry
        for entry in persistence.values()
        if any(
            mount.get("path") == path
            for mounts in [
                entry.get("globalMounts", []),
                *(
                    mount
                    for controller in entry.get("advancedMounts", {}).values()
                    for mount in controller.values()
                ),
            ]
            for mount in mounts
        )
    ]
    if len(matches) != 1:
        raise SystemExit(f"Expected one Garage volume mounted at {path}, found {len(matches)}")
    return matches[0]


def garage():
    directory = component("garage")
    values = manifest(directory / "helm-release.yaml", "HelmRelease")["spec"]["values"]
    controller = values["controllers"]["garage"]
    image = controller["containers"]["garage"]["image"]
    config = tomllib.loads((directory / "resources/garage.toml").read_text())
    base = {
        key: value
        for key, value in config.items()
        if not key.startswith("rpc_") and isinstance(value, (str, int, bool))
    }
    if any("${" in value or "{{" in value for value in base.values() if isinstance(value, str)):
        raise SystemExit("Unresolved placeholder in Garage config")
    if base.get("db_engine") != "sqlite":
        raise SystemExit("The Garage check only reads SQLite metadata")
    if not all(isinstance(base.get(key), str) for key in ("metadata_dir", "data_dir")):
        raise SystemExit("Expected single Garage metadata and data directories")
    volume = manifest(directory / "persistent-volume.yaml", "PersistentVolume")
    meta = mounted(values["persistence"], base["metadata_dir"])
    blocks = mounted(values["persistence"], base["data_dir"])
    if (
        meta.get("type") != "persistentVolumeClaim"
        or meta.get("volumeName") != volume["metadata"]["name"]
    ):
        raise SystemExit("Garage metadata is not mounted from its PersistentVolume")
    if blocks.get("type") != "nfs":
        raise SystemExit("Garage blocks are not mounted over NFS")
    if "${" in blocks["server"]:
        raise SystemExit(f"Unresolved Garage NFS server {blocks['server']}")
    defaults = values.get("defaultPodOptions", {})
    pod = controller.get("pod", {})
    security = {**defaults.get("securityContext", {}), **pod.get("securityContext", {})}
    return {
        "image": f"{image['repository']}:{image['tag']}",
        "config": base,
        "region": config["s3_api"]["s3_region"],
        "volume": volume["spec"]["csi"]["volumeHandle"],
        "size": size(volume["spec"]["capacity"]["storage"]),
        "blocks": {"server": blocks["server"], "path": staging(blocks["path"])},
        "ids": {key: security[key] for key in ("runAsUser", "runAsGroup", "fsGroup")},
        "affinity": pod.get("affinity", defaults.get("affinity")),
    }


def checked_size(value, maximum):
    if not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
        raise SystemExit("Invalid Longhorn volume size")
    size = int(value)
    if size > maximum or size % (2 * 2**20):
        raise SystemExit("Volume exceeds requested capacity or is not 2 MiB aligned")
    if size < maximum:
        print(f"Restoring {quantity(size)} below the {quantity(maximum)} ceiling", file=sys.stderr)
    return size


def garage_peer():
    directory = component("garage")
    values = manifest(directory / "helm-release.yaml", "HelmRelease")["spec"]["values"]
    return {
        "namespaceSelector": {
            "matchLabels": {"kubernetes.io/metadata.name": namespace("garage")}
        },
        "podSelector": values["networkpolicies"]["garage"]["podSelector"],
    }
