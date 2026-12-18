import runpy
import tempfile
import shutil
import unittest
from pathlib import Path
import yaml

render = runpy.run_path("mise-tasks/recovery/cnpg")["render"]


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "cnpg"
        shutil.copytree("kubernetes/apps/default/immich/cnpg", self.source)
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
        _, _, store, cluster = self.plan()
        spec = cluster["spec"]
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
