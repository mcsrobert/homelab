from pathlib import Path
import tempfile
import unittest
from unittest import mock

import repo


class SourcesTest(unittest.TestCase):
    def test_garage(self):
        garage = repo.garage()
        self.assertTrue(garage["volume"])
        self.assertGreater(garage["size"], 0)
        self.assertEqual(garage["config"]["db_engine"], "sqlite")
        self.assertFalse(any(key.startswith("rpc_") for key in garage["config"]))
        self.assertNotIn("${", garage["blocks"]["server"])
        self.assertIn("/recovery/", garage["blocks"]["path"])
        self.assertEqual(set(garage["ids"]), {"runAsUser", "runAsGroup", "fsGroup"})
        self.assertIn("@sha256:", garage["image"])

    def test_backup_target(self):
        target = repo.backup_target()
        self.assertTrue(target["url"].startswith(f"nfs://{target['server']}:"))
        self.assertTrue(target["path"].startswith("/"))

    def test_operator_namespace(self):
        namespace = repo.operator_namespace()
        self.assertTrue((repo.APPS / namespace).is_dir())

    def test_immich_database(self):
        self.assertTrue((repo.component("immich", "cnpg") / "cluster.yaml").is_file())
        self.assertEqual(repo.namespace("immich", "cnpg"), "default")


class HelpersTest(unittest.TestCase):
    def test_sizes(self):
        self.assertEqual(repo.size("1Gi"), 2**30)
        self.assertEqual(repo.quantity(3 * 2**30), "3Gi")
        self.assertEqual(repo.quantity(1536 * 2**20), "1536Mi")
        with self.assertRaises(SystemExit):
            repo.size("1G")

    def test_staging(self):
        self.assertEqual(repo.staging("/volume1/garage"), "/volume1/recovery/garage")
        for path in ["", "/", "volume1/garage", "/volume1/../garage", "/${SHARE}/garage", "/volume1/recovery/garage"]:
            with self.subTest(path=path), self.assertRaises(SystemExit):
                repo.staging(path)

    def test_backup_target_rejects(self):
        for url in [
            "s3://bucket@region/",
            "nfs://${NAS_IP}:/volume1/longhorn",
            "nfs:///volume1/longhorn",
            "nfs://nas:2049/volume1/longhorn",
            "nfs://nas:0/volume1/longhorn",
            "nfs://user@nas:/volume1/longhorn",
            "nfs://nas:/volume1/longhorn#x",
            "nfs://nas:/volume1/longhorn?nfsOptions=vers=4.1",
            "nfs://nas:",
        ]:
            release = {"spec": {"values": {"defaultBackupStore": {"backupTarget": url}}}}
            with (
                self.subTest(url=url),
                mock.patch.object(repo, "manifest", return_value=release),
                self.assertRaises(SystemExit),
            ):
                repo.backup_target()

    def test_mounted(self):
        persistence = {
            "meta": {"advancedMounts": {"garage": {"garage": [{"path": "/meta"}]}}},
            "data": {"globalMounts": [{"path": "/data"}]},
        }
        self.assertIs(repo.mounted(persistence, "/meta"), persistence["meta"])
        self.assertIs(repo.mounted(persistence, "/data"), persistence["data"])
        with self.assertRaisesRegex(SystemExit, "found 0"):
            repo.mounted(persistence, "/other")

    def test_substitute(self):
        with mock.patch.object(repo, "settings", return_value={"NAS_IP": "192.0.2.1"}):
            self.assertEqual(
                repo.substitute("nfs://${NAS_IP}:/x ${OTHER}"), "nfs://192.0.2.1:/x ${OTHER}"
            )

    def test_component_must_be_unique(self):
        with tempfile.TemporaryDirectory() as root:
            apps = Path(root)
            (apps / "a/garage/app").mkdir(parents=True)
            with mock.patch.object(repo, "APPS", apps):
                self.assertEqual(repo.component("garage"), apps / "a/garage/app")
                (apps / "b/garage/app").mkdir(parents=True)
                with self.assertRaisesRegex(SystemExit, "found 2"):
                    repo.component("garage")
                with self.assertRaisesRegex(SystemExit, "found 0"):
                    repo.component("missing")

    def test_namespace_selects_component(self):
        with tempfile.TemporaryDirectory() as root:
            apps = Path(root)
            (apps / "ns/demo/app").mkdir(parents=True)
            (apps / "ns/demo/cnpg").mkdir(parents=True)
            (apps / "ns/demo/ks.yaml").write_text(
                "apiVersion: kustomize.toolkit.fluxcd.io/v1\n"
                "kind: Kustomization\n"
                "metadata:\n"
                "  name: demo\n"
                "spec:\n"
                "  path: /kubernetes/apps/ns/demo/app\n"
                "  targetNamespace: app-ns\n"
                "---\n"
                "apiVersion: kustomize.toolkit.fluxcd.io/v1\n"
                "kind: Kustomization\n"
                "metadata:\n"
                "  name: demo-cnpg\n"
                "spec:\n"
                "  path: /kubernetes/apps/ns/demo/cnpg\n"
                "  targetNamespace: db-ns\n"
            )
            with mock.patch.object(repo, "APPS", apps):
                self.assertEqual(repo.namespace("demo"), "app-ns")
                self.assertEqual(repo.namespace("demo", "cnpg"), "db-ns")


if __name__ == "__main__":
    unittest.main()
