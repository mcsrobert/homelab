import runpy
import tempfile
import shutil
import unittest
from pathlib import Path
import yaml

import repo

task = runpy.run_path(str(repo.ROOT / "mise-tasks/recovery/cnpg"))
render = task["render"]


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "cnpg"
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

    def plan(self):
        return render(
            self.source, "20261218T000000", lambda kind, *args: self.resources.get(kind)
        )["items"]

    def test_isolation(self):
        path = self.source / "cluster.yaml"
        source = yaml.safe_load(path.read_text())
        source["spec"].update(primaryUpdateMethod="switchover", primaryUpdateStrategy="supervised")
        path.write_text(yaml.safe_dump(source))
        policy, _, store, cluster = self.plan()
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
        self.assertEqual(
            spec["externalClusters"][0]["plugin"]["parameters"]["serverName"],
            "immich-cnpg",
        )

    def test_verification_target(self):
        def plan():
            return task["verification_plan"](self.source, lambda kind, *args: self.resources.get(kind))

        with self.assertRaisesRegex(SystemExit, "Missing recovery"):
            plan()
        self.resources["clusters.postgresql.cnpg.io"] = {"kind": "Cluster"}
        self.assertEqual(plan()["metadata"]["name"], "verify")
        self.resources["pod"] = {"kind": "Pod"}
        with self.assertRaisesRegex(SystemExit, "Existing recovery"):
            plan()

    def test_verify(self):
        pod = task["verify"](self.source)
        policy = self.plan()[0]
        allowed = [peer["podSelector"]["matchLabels"] for rule in policy["spec"]["ingress"] for peer in rule["from"]]
        self.assertIn(pod["metadata"]["labels"], allowed)
        cluster = yaml.safe_load((self.source / "cluster.yaml").read_text())
        (container,) = pod["spec"]["containers"]
        self.assertEqual(container["image"], cluster["spec"]["imageName"])
        self.assertIn("READ ONLY", container["env"][0]["value"])
        self.assertIn("sleep", container["command"][2])

    def test_rotated_archive(self):
        path = self.source / "cluster.yaml"
        source = yaml.safe_load(path.read_text())
        source["spec"]["plugins"][0]["parameters"]["serverName"] = "immich-cnpg-v2"
        source["spec"]["storage"]["storageClass"] = "local-path"
        path.write_text(yaml.safe_dump(source))
        spec = self.plan()[-1]["spec"]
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
