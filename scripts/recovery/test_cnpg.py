import io
import re
from contextlib import redirect_stderr
import runpy
import subprocess
import tempfile
import shutil
import unittest
from pathlib import Path
import yaml

import repo

task = runpy.run_path(str(repo.ROOT / "mise-tasks/recovery/cnpg"))
render = task["render"]


def expanded(pod):
    """Environment values as the kubelet passes them: $$ becomes $, $(VAR) resolves."""
    (container,) = pod["spec"]["containers"]
    env = {}
    for var in container["env"]:
        if "value" in var:
            env[var["name"]] = re.sub(
                r"\$(\$|\(([A-Za-z_][A-Za-z0-9_]*)\))",
                lambda m: "$" if m[1] == "$" else env.get(m[2], m[0]),
                var["value"],
            )
    return env


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "immich" / "cnpg"
        shutil.copytree(repo.component("immich", "cnpg"), self.source)
        self.resources = {
            "storageclass": {"kind": "StorageClass"},
            "pvc": {"items": []},
            "endpointslices": {
                "items": [
                    {
                        "addressType": "IPv4",
                        "ports": [{"name": "https", "port": 6443}],
                        "endpoints": [{"addresses": ["192.0.2.1"]}],
                    }
                ]
            },
        }

    def plan(self, store="drill"):
        return render(
            self.source, "20261218T000000", lambda kind, *args: self.resources.get(kind), store_source=store
        )["items"]

    def resources_by_kind(self, store="drill"):
        return {obj["kind"]: obj for obj in self.plan(store) if obj["kind"] != "Database"}

    def cluster(self, store):
        return self.resources_by_kind(store)["Cluster"]

    def test_target_time(self):
        backup = "20261218T000000"
        stop = "2026-12-18T00:15:00Z"
        for store in ("drill", "production"):
            for options, extra in (
                ([], {}),
                (["--target-time", stop], {"targetTime": stop}),
                (["--target-immediate"], {"targetImmediate": True}),
            ):
                with self.subTest(store=store, options=options):
                    args = task["parse_args"](["immich", backup, "--from", store, *options])
                    plan = render(
                        self.source, args.backup_id, lambda kind, *args: self.resources.get(kind),
                        store_source=args.store, target_time=args.target_time,
                        immediate=args.target_immediate,
                    )
                    cluster = next(obj for obj in plan["items"] if obj["kind"] == "Cluster")
                    recovery = cluster["spec"]["bootstrap"]["recovery"]
                    self.assertEqual(recovery["recoveryTarget"], {"backupID": backup, **extra})

    def test_invalid_timestamps(self):
        for backup in ("20260230T000000", "2026121T000000"):
            with self.subTest(backup=backup), self.assertRaises(SystemExit):
                task["recovery_target"](backup, None)
        with self.assertRaises(SystemExit):
            task["recovery_target"]("20261218T000000", "2026-12-18T00:15:00Z", immediate=True)
        for value in (
            "2026-12-18T00:00:00Z", "2026-12-17T23:59:59Z", "bad", "",
            "2026-12-18T0:15:00Z", "2026-12-18T00:15:00+00:00",
            "2026-12-18T00:15:00.1Z", "2026-12-18T00:15:00",
        ):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                task["recovery_target"]("20261218T000000", value)
        for bad_completed in ("not-a-time", "2026-12-28T00:00:34", ""):
            with self.subTest(completed_at=bad_completed), self.assertRaisesRegex(
                SystemExit, "Invalid backup completion timestamp"
            ):
                task["recovery_target"](
                    "20261228T000000", "2026-12-28T00:01:00Z", completed_at=bad_completed
                )

    def test_target_time_against_backup_completion(self):
        backup = "20261228T000000"
        completed = "2026-12-28T00:00:34Z"
        for value in ("2026-12-28T00:00:00Z", "2026-12-28T00:00:10Z", "2026-12-28T00:00:34Z"):
            with self.subTest(rejected=value), self.assertRaisesRegex(
                SystemExit, re.escape(completed)
            ):
                task["recovery_target"](backup, value, completed_at=completed)
        for value in ("2026-12-28T00:00:35Z", "2026-12-28T00:15:00Z"):
            with self.subTest(accepted=value), redirect_stderr(io.StringIO()) as stderr:
                target = task["recovery_target"](backup, value, completed_at=completed)
            self.assertEqual(target, {"backupID": backup, "targetTime": value})
            self.assertEqual(stderr.getvalue(), "")
        with self.assertRaisesRegex(SystemExit, "00:00:34\\.500000Z"):
            task["recovery_target"](
                backup, "2026-12-28T00:00:34Z", completed_at="2026-12-28T00:00:34.500000Z"
            )
        self.assertEqual(
            task["recovery_target"](
                backup, "2026-12-28T00:00:35Z", completed_at="2026-12-28T00:00:34.500000Z"
            ),
            {"backupID": backup, "targetTime": "2026-12-28T00:00:35Z"},
        )
        with self.assertRaisesRegex(SystemExit, "01:00:34\\+01:00"):
            task["recovery_target"](
                backup, "2026-12-28T00:00:34Z", completed_at="2026-12-28T01:00:34+01:00"
            )

    def test_render_target_time_uses_backup_cr(self):
        backup = "20261228T000000"
        self.resources["backups.postgresql.cnpg.io"] = {
            "items": [
                {
                    "spec": {"cluster": {"name": "other-cnpg"}},
                    "status": {
                        "backupId": backup,
                        "phase": "completed",
                        "stoppedAt": "2026-12-28T00:05:00Z",
                    },
                },
                {
                    "spec": {"cluster": {"name": "immich-cnpg"}},
                    "status": {
                        "backupId": backup,
                        "phase": "completed",
                        "startedAt": "2026-12-28T00:00:01Z",
                        "stoppedAt": "2026-12-28T00:00:34Z",
                    },
                },
            ]
        }
        calls = []

        def get(kind, *args):
            calls.append((kind, args))
            return self.resources.get(kind)

        for store in ("production", "drill"):
            with self.subTest(store=store, case="between_start_and_completion"):
                with self.assertRaisesRegex(SystemExit, "completed \\(2026-12-28T00:00:34Z\\)"):
                    render(
                        self.source, backup, get,
                        store_source=store, target_time="2026-12-28T00:00:10Z",
                    )
            with self.subTest(store=store, case="after_completion"):
                with redirect_stderr(io.StringIO()) as stderr:
                    plan = render(
                        self.source, backup, get,
                        store_source=store, target_time="2026-12-28T00:00:35Z",
                    )
                cluster = next(obj for obj in plan["items"] if obj["kind"] == "Cluster")
                self.assertEqual(
                    cluster["spec"]["bootstrap"]["recovery"]["recoveryTarget"],
                    {"backupID": backup, "targetTime": "2026-12-28T00:00:35Z"},
                )
                self.assertNotIn("Warning:", stderr.getvalue())
                self.assertIn("(completed 2026-12-28T00:00:34Z)", stderr.getvalue())
        self.assertIn(("backups.postgresql.cnpg.io", ("-n", "default")), calls)

        calls.clear()
        with self.assertRaisesRegex(SystemExit, "Expected a UTC target time"):
            render(self.source, backup, get, store_source="production", target_time="bad")
        self.assertEqual(calls, [])

    def test_target_time_fallback_without_backup_cr(self):
        backup = "20261228T000000"
        for label, getter in [
            ("empty_list", lambda kind, *args: {"items": []} if kind == "backups.postgresql.cnpg.io" else self.resources.get(kind)),
            (
                "missing_stopped_at",
                lambda kind, *args: {
                    "items": [{"spec": {"cluster": {"name": "immich-cnpg"}}, "status": {"backupId": backup, "phase": "completed"}}]
                } if kind == "backups.postgresql.cnpg.io" else self.resources.get(kind),
            ),
            ("missing_response", lambda kind, *args: self.resources.get(kind)),
            (
                "kubectl_error",
                lambda kind, *args: (_ for _ in ()).throw(subprocess.CalledProcessError(1, "kubectl"))
                if kind == "backups.postgresql.cnpg.io"
                else self.resources.get(kind),
            ),
        ]:
            with self.subTest(case=label), redirect_stderr(io.StringIO()) as stderr:
                plan = render(
                    self.source, backup, getter,
                    store_source="drill", target_time="2026-12-28T00:00:10Z",
                )
            cluster = next(obj for obj in plan["items"] if obj["kind"] == "Cluster")
            self.assertEqual(
                cluster["spec"]["bootstrap"]["recovery"]["recoveryTarget"],
                {"backupID": backup, "targetTime": "2026-12-28T00:00:10Z"},
            )
            self.assertIn("completion time for backup 20261228T000000 not found", stderr.getvalue())

    def test_unreachable_api_exits_cleanly(self):
        def offline(kind, *args):
            raise subprocess.CalledProcessError(1, ["kubectl", "get", kind])

        with redirect_stderr(io.StringIO()), self.assertRaisesRegex(
            SystemExit, "Could not query storageclass from Kubernetes API"
        ):
            render(
                self.source, "20261228T000000", offline,
                store_source="drill", target_time="2026-12-28T00:00:10Z",
            )

    def test_target_time_rejects_incomplete_backup_cr(self):
        backup = "20261228T000000"
        for phase in ("running", "failed"):
            self.resources["backups.postgresql.cnpg.io"] = {
                "items": [
                    {
                        "spec": {"cluster": {"name": "immich-cnpg"}},
                        "status": {"backupId": backup, "phase": phase},
                    }
                ]
            }
            with self.subTest(phase=phase), self.assertRaisesRegex(
                SystemExit, f"not completed \\(phase: {phase}\\)"
            ):
                render(
                    self.source, backup, lambda kind, *args: self.resources.get(kind),
                    store_source="production", target_time="2026-12-28T00:15:00Z",
                )

    def test_invalid_arguments(self):
        for args, message in [
            (["immich", "verify", "--target-time", "2026-12-18T00:15:00Z"], "does not take --target-time"),
            (["immich", "verify", "--target-immediate"], "does not take --target-immediate"),
            (
                ["immich", "20261218T000000", "--target-immediate", "--target-time", "2026-12-18T00:15:00Z"],
                "not allowed with argument",
            ),
            (["immich", "verify", "--from", "production"], "does not take --from"),
            (["immich", "verify", "--from", "drill"], "does not take --from"),
            (["immich", "20261218T000000", "--check", "upgrade"], "only applies to verify"),
            (["immich", "20261218T000000", "--check", "restore"], "only applies to verify"),
            (["../immich", "verify"], "Invalid app name"),
        ]:
            with self.subTest(args=args), redirect_stderr(io.StringIO()) as stderr:
                with self.assertRaises(SystemExit):
                    task["parse_args"](args)
                self.assertIn(message, stderr.getvalue())

    def test_manifest_errors(self):
        path = self.source / "cluster.yaml"
        original = path.read_text()
        cluster = yaml.safe_load(original)
        cluster["spec"].pop("plugins")
        path.write_text(yaml.safe_dump(cluster))
        with self.assertRaisesRegex(SystemExit, "Barman plugin.*cluster.yaml"):
            self.plan()
        path.write_text(original + "\n" + original)
        with self.assertRaisesRegex(SystemExit, "Cluster.*cluster.yaml.*found 2"):
            self.plan()
        path.unlink()
        with self.assertRaisesRegex(SystemExit, "Cluster.*cluster.yaml.*found 0"):
            self.plan()
        path.write_text(original)
        (self.source / "object-store.yaml").unlink()
        with self.assertRaisesRegex(SystemExit, "ObjectStore.*object-store.yaml"):
            self.plan()

    def test_missing_secret(self):
        (self.source / "external-secret.yaml").unlink()
        with self.assertRaisesRegex(SystemExit, "No ExternalSecret"):
            self.plan()

    def test_bad_credential_mapping(self):
        with self.assertRaisesRegex(SystemExit, "Unsupported S3 credential"):
            task["read_only_key"]({"unknown": {}}, [])
        secret = repo.manifest(self.source / "external-secret.yaml", "ExternalSecret")
        store = repo.manifest(self.source / "object-store.yaml", "ObjectStore")
        region = store["spec"]["configuration"]["s3Credentials"]["region"]
        for secrets in ([], [secret, secret]):
            with self.assertRaisesRegex(SystemExit, "one ExternalSecret mapping"):
                task["read_only_key"]({"region": region}, secrets)

    def test_recovery_database(self):
        path = self.source / "cluster.yaml"
        source = yaml.safe_load(path.read_text())
        source["spec"]["bootstrap"] = {"recovery": {"database": "photos", "owner": "editor"}}
        path.write_text(yaml.safe_dump(source))
        recovery = self.cluster("drill")["spec"]["bootstrap"]["recovery"]
        self.assertEqual((recovery["database"], recovery["owner"]), ("photos", "editor"))

    def test_isolation(self):
        path = self.source / "cluster.yaml"
        source = yaml.safe_load(path.read_text())
        source["spec"].update(primaryUpdateMethod="switchover", primaryUpdateStrategy="supervised")
        path.write_text(yaml.safe_dump(source))
        objects = self.resources_by_kind()
        policy = objects["NetworkPolicy"]
        store = objects["ObjectStore"]
        cluster = objects["Cluster"]
        namespaces = {
            peer["podSelector"]["matchLabels"].get("app.kubernetes.io/name"): peer.get(
                "namespaceSelector"
            )
            for rule in policy["spec"]["ingress"]
            for peer in rule["from"]
        }
        self.assertEqual(
            namespaces.pop("cloudnative-pg"),
            {"matchLabels": {"kubernetes.io/metadata.name": repo.operator_namespace()}},
        )
        self.assertEqual(set(namespaces.values()), {None})
        spec = cluster["spec"]
        self.assertEqual(spec["instances"], 1)
        self.assertNotIn("primaryUpdateMethod", spec)
        self.assertNotIn("primaryUpdateStrategy", spec)
        self.assertFalse(spec["enablePDB"])
        self.assertNotIn("plugins", spec)
        self.assertNotIn("retentionPolicy", store["spec"])
        self.assertEqual(
            store["spec"]["configuration"]["endpointURL"],
            "http://garage.recovery.svc.cluster.local:3900",
        )
        source = repo.manifest(self.source / "cluster.yaml", "Cluster")
        self.assertEqual(
            spec["externalClusters"][0]["plugin"]["parameters"]["serverName"],
            source["spec"]["plugins"][0]["parameters"].get("serverName", source["metadata"]["name"]),
        )

    def test_verification_target(self):
        def plan(app="immich", check="restore"):
            return task["verification_plan"](
                self.source, app, lambda kind, *args: self.resources.get(kind), check
            )

        with self.assertRaisesRegex(SystemExit, "Missing recovery"):
            plan()
        self.pin("app", "vchord", "1.5.0")
        drill = self.cluster("drill")
        production = self.cluster("production")
        key = "clusters.postgresql.cnpg.io"
        self.resources[key] = {"metadata": {}}
        with self.assertRaisesRegex(SystemExit, "for immich"):
            plan()
        self.resources[key] = drill
        with self.assertRaisesRegex(SystemExit, "from production"):
            plan(check="upgrade")
        self.assertEqual(plan()["metadata"]["name"], "verify")
        self.resources[key] = production
        for check in ("restore", "upgrade"):
            with self.assertRaisesRegex(SystemExit, "for other"):
                plan("other", check)
        self.assertEqual(plan(check="upgrade")["metadata"]["name"], "verify-upgrade")
        self.assertEqual(plan()["metadata"]["name"], "verify")
        self.resources["pod"] = {"kind": "Pod"}
        with self.assertRaisesRegex(SystemExit, "Existing recovery"):
            plan()

    def test_upgrade_checkout(self):
        self.pin("app", "vchord", "1.5.0")
        cluster = self.cluster("production")

        def verify():
            return task["verification_plan"](
                self.source, "immich", lambda kind, *args: cluster if kind != "pod" else None, "upgrade"
            )

        self.assertIn("1.5.0", expanded(verify())["WAIT"])
        self.pin("app", "vchord", "1.4.0")
        with self.assertRaisesRegex(SystemExit, "Extension pins"):
            verify()
        cluster["spec"]["imageName"] = "other"
        with self.assertRaisesRegex(SystemExit, "PostgreSQL image"):
            verify()

    def test_upgrade_extension_digest(self):
        self.pin("app", "vchord", "1.5.0")
        path = self.source / "cluster.yaml"
        source = yaml.safe_load(path.read_text())
        image = {"reference": "example.org/vchord:1.5.0-18@sha256:" + "a" * 64}
        source["spec"]["postgresql"]["extensions"] = [{"name": "vchord", "image": image}]
        path.write_text(yaml.safe_dump(source))
        cluster = self.cluster("production")

        def get(kind, *args):
            return cluster if kind == "clusters.postgresql.cnpg.io" else None

        task["verification_plan"](self.source, "immich", get, "upgrade")
        image["reference"] = "example.org/vchord:1.5.0-18@sha256:" + "b" * 64
        path.write_text(yaml.safe_dump(source))
        with self.assertRaisesRegex(SystemExit, "Extension images"):
            task["verification_plan"](self.source, "immich", get, "upgrade")

        del cluster["spec"]["postgresql"]["extensions"]
        with self.assertRaisesRegex(SystemExit, "Extension images"):
            task["verification_plan"](self.source, "immich", get, "upgrade")

    def test_unpinned_upgrade_warns(self):
        path = self.source / "database.yaml"
        source = yaml.safe_load(path.read_text())
        for extension in source["spec"]["extensions"]:
            extension.pop("version", None)
        path.write_text(yaml.safe_dump(source))
        with redirect_stderr(io.StringIO()) as stderr:
            self.upgrade_sql("other")
        self.assertIn("skipping version checks", stderr.getvalue())

    def test_verify(self):
        pod = task["verify"](self.source, "immich")
        policy = self.resources_by_kind()["NetworkPolicy"]
        allowed = [peer["podSelector"]["matchLabels"] for rule in policy["spec"]["ingress"] for peer in rule["from"]]
        self.assertIn(pod["metadata"]["labels"], allowed)
        cluster = yaml.safe_load((self.source / "cluster.yaml").read_text())
        (container,) = pod["spec"]["containers"]
        self.assertEqual(container["image"], cluster["spec"]["imageName"])
        env = expanded(pod)
        for sql in filter(None, env.values()):
            self.assertTrue(sql.startswith("BEGIN READ ONLY;"))
            self.assertTrue(sql.endswith("ROLLBACK;\n"))
        self.assertIn("pg_is_in_recovery", env["WAIT"])
        self.assertIn("public.asset", env["CHECKS"])
        self.assertIn("sleep", container["command"][2])

    def test_rotated_archive(self):
        path = self.source / "cluster.yaml"
        source = yaml.safe_load(path.read_text())
        source["spec"]["plugins"][0]["parameters"]["serverName"] = "immich-cnpg-v2"
        source["spec"]["storage"]["storageClass"] = "local-path"
        path.write_text(yaml.safe_dump(source))
        spec = self.cluster("drill")["spec"]
        self.assertEqual(spec["storage"]["storageClass"], "local-path")
        self.assertEqual(
            spec["externalClusters"][0]["plugin"]["parameters"]["serverName"],
            "immich-cnpg-v2",
        )

    def test_missing_dependencies_and_collisions(self):
        for kind, bad in [
            ("storageclass", None),
            ("endpointslices", {"items": []}),
            ("clusters.postgresql.cnpg.io", {"kind": "Cluster"}),
            ("pvc", {"items": [{"metadata": {"name": "drill-db-1"}}]}),
        ]:
            original = self.resources.get(kind)
            self.resources[kind] = bad
            with self.subTest(kind=kind), self.assertRaises(SystemExit):
                self.plan()
            self.resources[kind] = original

    def test_production_archive(self):
        path = self.source / "external-secret.yaml"
        source = yaml.safe_load(path.read_text())
        region = {"key": "other", "property": "LOCATION"}
        for item in source["spec"]["data"]:
            if item["secretKey"] == "REGION":
                item["remoteRef"] = region
        path.write_text(yaml.safe_dump(source))
        objects = self.resources_by_kind("production")
        namespace = objects["Namespace"]
        policy = objects["NetworkPolicy"]
        secret = objects["ExternalSecret"]
        store = objects["ObjectStore"]
        cluster = objects["Cluster"]
        self.assertEqual(secret["metadata"]["name"], "drill-garage-key")
        refs = store["spec"]["configuration"]["s3Credentials"]
        self.assertEqual({ref["name"] for ref in refs.values()}, {"drill-garage-key"})
        remote = {item["secretKey"]: item["remoteRef"] for item in secret["spec"]["data"]}
        self.assertEqual(remote.pop(refs["region"]["key"]), region)
        self.assertEqual(
            remote,
            {
                refs["accessKeyId"]["key"]: {"key": task["READ_KEY"], "property": "ACCESS_KEY_ID"},
                refs["secretAccessKey"]["key"]: {
                    "key": task["READ_KEY"],
                    "property": "SECRET_ACCESS_KEY",
                },
            },
        )
        self.assertEqual(namespace["metadata"]["name"], "recovery")
        self.assertNotIn("plugins", cluster["spec"])
        self.assertNotIn("retentionPolicy", store["spec"])
        production = yaml.safe_load((self.source / "object-store.yaml").read_text())
        self.assertEqual(
            store["spec"]["configuration"]["endpointURL"],
            production["spec"]["configuration"]["endpointURL"],
        )
        peers = [peer for rule in policy["spec"]["egress"] for peer in rule["to"]]
        self.assertIn(
            {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "storage"}},
                "podSelector": {
                    "matchLabels": {
                        "app.kubernetes.io/instance": "garage",
                        "app.kubernetes.io/controller": "garage",
                    }
                },
            },
            peers,
        )
        self.assertNotIn({"podSelector": {"matchLabels": {"app": "drill-garage"}}}, peers)
        self.resources["namespace"] = {"kind": "Namespace"}
        with self.assertRaisesRegex(SystemExit, "fresh recovery namespace"):
            self.plan("production")

    def test_garage_admits_scratch_restore(self):
        directory = repo.component("garage")
        values = repo.manifest(directory / "helm-release.yaml", "HelmRelease")["spec"]["values"]
        ingress = values["networkpolicies"]["garage"]["rules"]["ingress"]
        self.assertTrue(any(
            peer == {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "recovery"}},
                "podSelector": {"matchLabels": {"cnpg.io/cluster": "drill-db"}},
            } and {"port": 3900} in rule["ports"]
            for rule in ingress
            for peer in rule["from"]
        ))

    def upgrade_sql(self, app="immich"):
        pod = task["verify"](self.source, app, "upgrade")
        self.assertEqual(pod["metadata"]["name"], "verify-upgrade")
        env = expanded(pod)
        return env["WAIT"] + env["CHECKS"]

    def pin(self, database, name, version):
        path = self.source / "database.yaml"
        source = yaml.safe_load(path.read_text())
        source["spec"]["name"] = database
        for extension in source["spec"]["extensions"]:
            if extension["name"] == name:
                extension["version"] = version
        path.write_text(yaml.safe_dump(source))

    def test_upgrade_check(self):
        self.pin("app", "vector", "0.8.1")
        sql = self.upgrade_sql("other")
        self.assertNotIn("READ ONLY", sql)
        self.assertIn("('vector', '0.8.1')", sql)
        self.assertIn("DO $$ BEGIN", sql)
        self.assertNotIn("clip_index", sql)
        self.assertLess(sql.index("pg_available_extensions"), sql.index("pending"))

    def test_upgrade_pins_rejected(self):
        for database, version, message in [
            ("other", "1.0", "Pinned extension outside database app"),
            ("app", "1'; DROP", "Unsupported extension pin"),
        ]:
            self.pin(database, "vector", version)
            with self.subTest(database=database), self.assertRaisesRegex(SystemExit, message):
                self.upgrade_sql("other")

    def test_immich_requires_vchord_pin(self):
        path = self.source / "database.yaml"
        source = yaml.safe_load(path.read_text())
        for extension in source["spec"]["extensions"]:
            if extension["name"] == "vchord":
                extension.pop("version", None)
        path.write_text(yaml.safe_dump(source))
        self.pin("app", "vector", "0.8.1")
        with self.assertRaisesRegex(SystemExit, "pinned versions for vchord"):
            self.upgrade_sql()

    def test_immich_upgrade_check(self):
        self.pin("app", "vchord", "1.5.0")
        env = expanded(task["verify"](self.source, "immich", "upgrade"))
        self.assertIn("('vchord', '1.5.0')", env["WAIT"])
        self.assertNotIn("REINDEX", env["WAIT"])
        self.assertIn("REINDEX INDEX clip_index", env["CHECKS"])
        self.assertIn("am.amname = 'vchordrq'", env["CHECKS"])
        self.assertIn("EXPLAIN (ANALYZE, FORMAT JSON)", env["CHECKS"])
        self.assertIn('@."Index Name" == $idx && @."Actual Rows" > 0', env["CHECKS"])
        self.assertEqual(env["CHECKS"].count("DO $$"), 1)
        self.assertNotIn("DO $\n", env["WAIT"] + env["CHECKS"])

    def test_custom_database(self):
        path = self.source / "cluster.yaml"
        source = yaml.safe_load(path.read_text())
        source["spec"]["bootstrap"] = {"initdb": {"database": "hass", "owner": "hass"}}
        path.write_text(yaml.safe_dump(source))
        recovery = self.cluster("drill")["spec"]["bootstrap"]["recovery"]
        self.assertEqual((recovery["database"], recovery["owner"]), ("hass", "hass"))
        self.pin("hass", "vector", "0.8.1")
        self.assertIn("('vector', '0.8.1')", self.upgrade_sql("other"))

    def test_databases_follow_cluster(self):
        self.assertNotIn("Database", [obj["kind"] for obj in self.plan()])
        databases = [obj for obj in self.plan("production") if obj["kind"] == "Database"]
        self.assertTrue(databases)
        for database in databases:
            self.assertEqual(database["spec"]["cluster"]["name"], "drill-db")
            self.assertEqual(database["metadata"]["namespace"], "recovery")
