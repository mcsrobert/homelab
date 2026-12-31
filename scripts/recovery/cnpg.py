import argparse
from datetime import datetime, timezone
import ipaddress
import json
import re
import subprocess
import sys

import yaml

import repo
from cluster import Cluster

DRILL = "drill-db"
APP = "recovery.home.arpa/app"
STORE = "recovery.home.arpa/store"
PINS = "recovery.home.arpa/extension-pins"
POLICY = repo.ROOT / "scripts/recovery/cnpg-policy.yaml"
CHECKS = {"restore": "verify.sql", "upgrade": "upgrade.sql"}
PIN = re.compile(r"[A-Za-z0-9_.-]+")
READ_KEY = "garage/keys/recovery"
READ_PROPERTIES = {"accessKeyId": "ACCESS_KEY_ID", "secretAccessKey": "SECRET_ACCESS_KEY"}


def api_rules(slices):
    rules = []
    for item in slices:
        if item["addressType"] not in ("IPv4", "IPv6"):
            continue
        peers = [
            {"ipBlock": {"cidr": str(ipaddress.ip_network(address))}}
            for endpoint in item["endpoints"]
            for address in endpoint["addresses"]
        ]
        for port in item.get("ports", []):
            if peers and port.get("name") == "https" and port.get("port"):
                rules.append({"to": peers, "ports": [{"port": port["port"]}]})
    if not rules:
        raise SystemExit("Missing Kubernetes API endpoints")
    return rules


def parse_backup_id(backup):
    try:
        start = datetime.strptime(backup, "%Y%m%dT%H%M%S")
    except ValueError:
        raise SystemExit("Invalid backup timestamp")
    if start.strftime("%Y%m%dT%H%M%S") != backup:
        raise SystemExit("Expected YYYYMMDDTHHMMSS")
    return start.replace(tzinfo=timezone.utc)


def parse_target_time(target_time):
    try:
        stop = datetime.strptime(target_time, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise SystemExit("Expected a UTC target time YYYY-MM-DDTHH:MM:SSZ")
    if stop.strftime("%Y-%m-%dT%H:%M:%SZ") != target_time:
        raise SystemExit("Expected a UTC target time YYYY-MM-DDTHH:MM:SSZ")
    return stop.replace(tzinfo=timezone.utc)


def parse_rfc3339(value):
    try:
        stamp = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if stamp.tzinfo is None:
        return None
    return stamp.astimezone(timezone.utc)


def query_required(get, kind, *args):
    try:
        return get(kind, *args)
    except subprocess.CalledProcessError as exc:
        raise SystemExit(
            f"Could not query {kind} from Kubernetes API (is the cluster reachable?): {exc}"
        ) from None


def backup_completed_at(get, namespace, cluster_name, backup_id):
    try:
        records = get("backups.postgresql.cnpg.io", "-n", namespace)
    except subprocess.CalledProcessError as exc:
        print(
            f"Warning: could not query CNPG Backups in {namespace}: {exc}",
            file=sys.stderr,
        )
        return None
    if not records:
        return None
    matching = [
        item.get("status", {})
        for item in records.get("items", [])
        if item.get("spec", {}).get("cluster", {}).get("name") == cluster_name
        and item.get("status", {}).get("backupId") == backup_id
    ]
    if not matching:
        return None
    completed = [status for status in matching if status.get("phase") == "completed"]
    if not completed:
        phases = ", ".join(sorted({status.get("phase") or "unknown" for status in matching}))
        raise SystemExit(f"Backup {backup_id} is not completed (phase: {phases})")
    stops = [
        (stamp, status["stoppedAt"])
        for status in completed
        if status.get("stoppedAt") and (stamp := parse_rfc3339(status["stoppedAt"])) is not None
    ]
    if not stops:
        return None
    return max(stops, key=lambda pair: pair[0])[1]


def recovery_target(backup, target_time, immediate=False, completed_at=None):
    start = parse_backup_id(backup)
    target = {"backupID": backup}
    if immediate:
        if target_time is not None:
            raise SystemExit("Choose a target time or the end of the base backup, not both")
        target["targetImmediate"] = True
    if target_time is not None:
        stop = parse_target_time(target_time)
        if completed_at is not None:
            completed = parse_rfc3339(completed_at)
            if completed is None:
                raise SystemExit("Invalid backup completion timestamp")
            if stop <= completed:
                raise SystemExit(
                    f"Expected a UTC target after the base backup completed ({completed_at})"
                )
        if stop <= start:
            raise SystemExit("Expected a UTC target after the base backup started")
        if completed_at is None:
            print(
                f"Warning: completion time for backup {backup} not found; "
                "verified --target-time only against backup start time",
                file=sys.stderr,
            )
        target["targetTime"] = target_time
    return target


def render(source, backup, get, *, store_source="drill", target_time=None, immediate=False):
    def load(name, kind):
        path = source / f"{name}.yaml"
        objs = repo.manifests(path, kind) if path.exists() else []
        for obj in objs:
            obj["metadata"]["namespace"] = "recovery"
        return objs

    def one(items, description, filename):
        if len(items) != 1:
            raise SystemExit(f"Expected one {description} in {source / filename}, found {len(items)}")
        return items[0]

    cluster = one(load("cluster", "Cluster"), "Cluster", "cluster.yaml")
    completed_at = None
    if target_time is not None and not immediate:
        parse_backup_id(backup)
        parse_target_time(target_time)
        completed_at = backup_completed_at(
            get,
            repo.namespace(source.parent.name, "cnpg"),
            cluster["metadata"]["name"],
            backup,
        )
    target = recovery_target(backup, target_time, immediate, completed_at=completed_at)
    stop = "end of base backup" if immediate else target_time or "available WAL"
    completed_note = f" (completed {completed_at})" if completed_at else ""
    print(f"Base backup: {backup}{completed_note}, replay through: {stop}", file=sys.stderr)
    spec = cluster["spec"]
    storage = spec["storage"]["storageClass"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", storage):
        raise SystemExit("Invalid storage class")
    plugins = [
        entry
        for entry in spec.get("plugins", [])
        if entry["name"] == "barman-cloud.cloudnative-pg.io"
    ]
    plugin = one(plugins, "Barman plugin", "cluster.yaml")
    store_name = plugin.get("parameters", {}).get("barmanObjectName")
    if not store_name:
        raise SystemExit(f"Missing Barman object store name in {source / 'cluster.yaml'}")
    server = plugin["parameters"].get("serverName") or cluster["metadata"]["name"]
    stores = [
        obj
        for obj in load("object-store", "ObjectStore")
        if obj["metadata"]["name"] == store_name
    ]
    store = one(stores, f"ObjectStore {store_name}", "object-store.yaml")
    credentials = store["spec"]["configuration"]["s3Credentials"]
    names = {ref["name"] for ref in credentials.values()}
    secrets = [
        obj
        for obj in load("external-secret", "ExternalSecret")
        if secret_name(obj) in names
    ]
    if store_source == "production":
        secrets = [read_only_key(credentials, secrets)]
    if not secrets:
        raise SystemExit("No ExternalSecret for the object store credentials")
    databases = load("database", "Database") if store_source == "production" else []
    print(
        f"PostgreSQL: {spec['imageName']}, storage: {storage}, archive: {server}",
        file=sys.stderr,
    )
    if not query_required(get, "storageclass", storage, "--ignore-not-found"):
        raise SystemExit("Missing storage class")
    endpoints = query_required(
        get, "endpointslices", "-n", "default", "-l", "kubernetes.io/service-name=kubernetes"
    )
    namespace = []
    if store_source == "production":
        if query_required(get, "namespace", "recovery", "--ignore-not-found"):
            raise SystemExit("Use a fresh recovery namespace")
        namespace = [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "recovery"}}]
    for kind, name in [
        ("clusters.postgresql.cnpg.io", DRILL),
        ("objectstores.barmancloud.cnpg.io", "drill-store"),
        *(("externalsecrets.external-secrets.io", obj["metadata"]["name"]) for obj in secrets),
        *(("databases.postgresql.cnpg.io", obj["metadata"]["name"]) for obj in databases),
    ]:
        if query_required(get, kind, name, "-n", "recovery", "--ignore-not-found"):
            raise SystemExit(f"Existing recovery resource: {name}")
    claims = query_required(get, "pvc", "-n", "recovery")
    if any(
        item["metadata"]["name"].startswith(f"{DRILL}-") for item in claims["items"]
    ):
        raise SystemExit("Existing recovery database claim")
    policy = yaml.safe_load(POLICY.read_text())
    (operator,) = [
        peer
        for rule in policy["spec"]["ingress"]
        for peer in rule["from"]
        if peer["podSelector"]["matchLabels"].get("app.kubernetes.io/name") == "cloudnative-pg"
    ]
    operator["namespaceSelector"] = {
        "matchLabels": {"kubernetes.io/metadata.name": repo.operator_namespace()}
    }
    policy["spec"]["egress"][:0] = api_rules(endpoints["items"])
    store["metadata"]["name"] = "drill-store"
    if store_source == "production":
        garage = repo.garage_peer()
        (rule,) = [
            rule
            for rule in policy["spec"]["egress"]
            if any(peer.get("podSelector", {}).get("matchLabels") == {"app": "drill-garage"}
                   for peer in rule["to"])
        ]
        rule["to"] = [garage]
        print(
            f"Reading production archive at {store['spec']['configuration']['endpointURL']}",
            file=sys.stderr,
        )
    else:
        store["spec"]["configuration"]["endpointURL"] = (
            "http://garage.recovery.svc.cluster.local:3900"
        )
    store["spec"].pop("retentionPolicy", None)
    cluster["metadata"]["name"] = DRILL
    cluster["metadata"].setdefault("annotations", {}).update(
        {APP: source.parent.name, STORE: store_source}
    )
    if store_source == "production":
        cluster["metadata"]["annotations"][PINS] = json.dumps(sorted(pins(source, spec)))
    spec["instances"] = 1
    spec.pop("primaryUpdateMethod", None)
    spec.pop("primaryUpdateStrategy", None)
    spec["enablePDB"] = False
    spec.pop("plugins", None)
    spec.pop("monitoring", None)
    for database in databases:
        database["spec"]["cluster"]["name"] = DRILL
    spec["bootstrap"] = {
        "recovery": {
            "source": "scratch",
            "recoveryTarget": target,
            **app_database(spec),
        }
    }
    spec["externalClusters"] = [
        {
            "name": "scratch",
            "plugin": {
                "name": "barman-cloud.cloudnative-pg.io",
                "parameters": {
                    "barmanObjectName": "drill-store",
                    "serverName": server,
                },
            },
        }
    ]
    return {
        "apiVersion": "v1",
        "kind": "List",
        "items": [*namespace, policy, *secrets, store, cluster, *databases],
    }


def secret_name(obj):
    return obj["spec"].get("target", {}).get("name", obj["metadata"]["name"])


def read_only_key(credentials, secrets):
    data = []
    literals = {}
    for field, ref in credentials.items():
        if field == "region":
            regions = [
                value
                for obj in secrets if secret_name(obj) == ref["name"]
                for key, value in obj["spec"].get("target", {}).get("template", {}).get("data", {}).items()
                if key == ref["key"]
            ]
            if len(regions) != 1:
                raise SystemExit("Expected one ExternalSecret literal for the Garage region")
            literals[ref["key"]] = regions[0]
        elif field in READ_PROPERTIES:
            data.append({
                "secretKey": ref["key"],
                "remoteRef": {"key": READ_KEY, "property": READ_PROPERTIES[field]},
            })
        else:
            raise SystemExit(f"Unsupported S3 credential field: {field}")
        ref["name"] = "drill-garage-key"
    return {
        "apiVersion": "external-secrets.io/v1",
        "kind": "ExternalSecret",
        "metadata": {"namespace": "recovery", "name": "drill-garage-key"},
        "spec": {
            "secretStoreRef": {"kind": "ClusterSecretStore", "name": "openbao"},
            "target": {
                "name": "drill-garage-key",
                "template": {"mergePolicy": "Merge", "data": literals},
            },
            "data": data,
        },
    }


def app_database(spec):
    bootstrap = spec.get("bootstrap", {})
    settings = bootstrap.get("initdb", bootstrap.get("recovery", {}))
    database = settings.get("database", "app")
    return {"database": database, "owner": settings.get("owner", database)}


def verification_plan(source, app, get, check="restore"):
    name = pod_name(check)
    if get("pod", name, "-n", "recovery", "--ignore-not-found"):
        raise SystemExit("Existing recovery verification pod")
    cluster = get("clusters.postgresql.cnpg.io", DRILL, "-n", "recovery", "--ignore-not-found")
    if not cluster:
        raise SystemExit("Missing recovery database")
    annotations = cluster["metadata"].get("annotations", {})
    if annotations.get(APP) != app:
        raise SystemExit(f"Expected a recovery database for {app}")
    if check == "upgrade":
        if annotations.get(STORE) != "production":
            raise SystemExit("Upgrade checks require a restore from production")
        spec = repo.manifest(source / "cluster.yaml", "Cluster")["spec"]
        if cluster["spec"]["imageName"] != spec["imageName"]:
            raise SystemExit("PostgreSQL image differs from the restored Cluster")
        if extension_images(cluster["spec"]) != extension_images(spec):
            raise SystemExit("Extension images differ from the restored Cluster")
        if annotations.get(PINS) != json.dumps(sorted(pins(source, spec))):
            raise SystemExit("Extension pins differ from the restored Cluster")
    return verify(source, app, check)


def pod_name(check):
    return "verify" if check == "restore" else f"verify-{check}"


def extension_images(spec):
    return {
        ext["name"]: ext["image"]["reference"]
        for ext in spec.get("postgresql", {}).get("extensions", [])
    }


def pins(source, spec):
    name = app_database(spec)["database"]
    path = source / "database.yaml"
    found = []
    for database in repo.manifests(path, "Database") if path.exists() else []:
        for extension in database["spec"].get("extensions", []):
            if "version" not in extension:
                continue
            if database["spec"]["name"] != name:
                raise SystemExit(f"Pinned extension outside database {name}")
            pin = (extension["name"], str(extension["version"]))
            if not all(PIN.fullmatch(value) for value in pin):
                raise SystemExit(f"Unsupported extension pin {pin}")
            found.append(pin)
    return found


def queries(source, app, check, spec):
    wait = (repo.ROOT / "scripts/recovery" / CHECKS[check]).read_text()
    found = pins(source, spec) if check == "upgrade" else []
    directory = repo.ROOT / "scripts/recovery/checks" / app
    required = directory / "upgrade-pins.txt"
    if check == "upgrade" and required.exists():
        missing = set(required.read_text().split()) - dict(found).keys()
        if missing:
            raise SystemExit(f"Upgrade checks require pinned versions for {', '.join(sorted(missing))}")
    if check == "upgrade" and not found:
        print("Warning: no extension versions pinned, skipping version checks", file=sys.stderr)
    if found:
        values = ", ".join(f"('{name}', '{version}')" for name, version in found)
        wait += (
            "DO $$ BEGIN IF EXISTS (SELECT FROM (VALUES "
            f"{values}) AS pin(name, version) LEFT JOIN pg_extension ON extname = pin.name "
            "WHERE extversion IS DISTINCT FROM pin.version) "
            "THEN RAISE EXCEPTION 'Pinned extension update pending'; END IF; END $$;\n"
        )
    extra = directory / f"{check}.sql"
    checks = extra.read_text() if extra.exists() else ""
    if check == "restore":
        wait, checks = (f"BEGIN READ ONLY;\n{sql}ROLLBACK;\n" if sql else "" for sql in (wait, checks))
    return wait, checks


def literal(value):
    return value.replace("$", "$$")


def verify(source, app, check="restore"):
    spec = repo.manifest(source / "cluster.yaml", "Cluster")["spec"]
    (labels,) = [
        peer["podSelector"]["matchLabels"]
        for rule in yaml.safe_load(POLICY.read_text())["spec"]["ingress"]
        for peer in rule["from"]
        if "app.kubernetes.io/name" not in peer["podSelector"]["matchLabels"]
    ]
    wait, checks = queries(source, app, check, spec)
    script = (
        'run() { printf "%s" "$1" | psql "$URI" -X -v ON_ERROR_STOP=1; }; '
        'for i in $(seq 60); do run "$WAIT" && break; [ "$i" = 60 ] && exit 1; sleep 5; done; '
        '[ -z "$CHECKS" ] || run "$CHECKS"'
    )
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "namespace": "recovery",
            "name": pod_name(check),
            "labels": labels,
        },
        "spec": {
            "restartPolicy": "Never",
            "automountServiceAccountToken": False,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": spec.get("postgresUID", 26),
                "runAsGroup": spec.get("postgresGID", 26),
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "psql",
                    "image": spec["imageName"],
                    "command": ["sh", "-c", script],
                    "env": [
                        {"name": "WAIT", "value": literal(wait)},
                        {"name": "CHECKS", "value": literal(checks)},
                        {
                            "name": "URI",
                            "valueFrom": {"secretKeyRef": {"name": f"{DRILL}-app", "key": "uri"}},
                        },
                    ],
                    "securityContext": {
                        "readOnlyRootFilesystem": True,
                        "allowPrivilegeEscalation": False,
                        "capabilities": {"drop": ["ALL"]},
                    },
                    "resources": {
                        "requests": {"cpu": "10m", "memory": "32Mi"},
                        "limits": {"memory": "128Mi"},
                    },
                }
            ],
        },
    }


def parse_args(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("app", help="App whose cnpg/ directory to restore, such as immich")
    parser.add_argument("backup_id", help="Barman backup ID, or verify for the SQL check pod")
    parser.add_argument(
        "--from",
        dest="store",
        choices=["drill", "production"],
        help="Restore from the scratch Garage or read production's archive",
    )
    parser.add_argument(
        "--check",
        choices=sorted(CHECKS),
        help="SQL for verify: restore is read-only, upgrade waits for pinned extensions",
    )
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--target-time", help="Inclusive UTC replay target YYYY-MM-DDTHH:MM:SSZ")
    target.add_argument(
        "--target-immediate",
        action="store_true",
        help="Stop replay at the end of the base backup, before any later WAL",
    )
    args = parser.parse_args(argv)
    if args.backup_id == "verify" and args.target_time is not None:
        parser.error("verify does not take --target-time")
    if args.backup_id == "verify" and args.target_immediate:
        parser.error("verify does not take --target-immediate")
    if args.backup_id != "verify" and not re.fullmatch(r"[0-9]{8}T[0-9]{6}", args.backup_id):
        parser.error("Expected YYYYMMDDTHHMMSS or verify")
    if args.backup_id == "verify" and args.store is not None:
        parser.error("verify does not take --from")
    if args.backup_id != "verify" and args.check is not None:
        parser.error("--check only applies to verify")
    if not re.fullmatch(r"[a-z0-9-]+", args.app):
        parser.error("Invalid app name")
    args.store = args.store or "drill"
    args.check = args.check or "restore"
    return args


def main(argv=None):
    args = parse_args(argv)
    source = repo.component(args.app, "cnpg")
    cluster = Cluster()
    if args.backup_id == "verify":
        cluster.review(verification_plan(source, args.app, cluster.get, args.check))
    else:
        cluster.review(render(
            source,
            args.backup_id,
            cluster.get,
            store_source=args.store,
            target_time=args.target_time,
            immediate=args.target_immediate,
        ))
