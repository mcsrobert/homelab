import builtins
import json
import os
from pathlib import Path
import runpy
import sqlite3
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

import repo

preflight = runpy.run_path(str(repo.ROOT / "mise-tasks/recovery/garage"))["preflight"]


class GarageTest(unittest.TestCase):
    def test_local(self):
        volume = {
            "metadata": {"annotations": {"recovery.home.arpa/snapshot": "stamp"}},
            "status": {"state": "detached", "restoreRequired": False},
            "spec": {
                "fromBackup": "nfs://nas:/volume1/longhorn?backup=backup-a&volume=garage-meta"
            },
        }
        objects = {"volumes.longhorn.io": volume, "pv": {"items": []}, "namespace": None}

        def check(name="backup-a"):
            preflight(
                lambda kind, *args: objects[kind],
                "nfs://nas:/volume1/longhorn",
                "garage-meta",
                name,
                False,
            )

        check()
        with self.assertRaises(SystemExit):
            check("backup-b")
        objects["namespace"] = {"metadata": {}}
        with self.assertRaises(SystemExit):
            check()
        objects["namespace"] = None
        objects["pv"]["items"].append({"spec": {"csi": {"volumeHandle": "drill-meta"}}})
        with self.assertRaises(SystemExit):
            check()

    def test_offsite(self):
        def check(condition="True", phase="Bound", storage="longhorn-no-backup", claim="backup-a"):
            def meta(name):
                return {"annotations": {"recovery.home.arpa/backup": name}}

            objects = {
                "job": {
                    "metadata": meta("backup-a"),
                    "status": {"conditions": [{"type": "Complete", "status": condition}]},
                },
                "pvc": {
                    "metadata": meta(claim),
                    "spec": {"storageClassName": storage},
                    "status": {"phase": phase},
                },
            }
            preflight(lambda kind, *args: objects[kind], "url", "volume", "backup-a", True)

        check()
        for bad in [
            {"condition": "False"},
            {"phase": "Pending"},
            {"storage": "longhorn"},
            {"claim": "backup-b"},
        ]:
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                check(**bad)

    def test_check(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / "config").mkdir()
            base = {**repo.garage()["config"], "metadata_dir": str(root)}
            db = sqlite3.connect(root / "db.sqlite")
            db.execute("CREATE TABLE tree_object_COLON_table (k)")
            db.commit()
            real = builtins.open

            def run():
                with (
                    mock.patch.object(sys, "argv", ["check", "", json.dumps(base)]),
                    mock.patch.dict(os.environ, {"REGION": "garage"}),
                    mock.patch.object(
                        builtins, "open", lambda path, *a, **k: real(root / path[1:], *a, **k)
                    ),
                ):
                    runpy.run_path(str(repo.ROOT / "scripts/recovery/check_garage.py"))

            with self.assertRaisesRegex(SystemExit, "no objects"):
                run()
            db.execute("INSERT INTO tree_object_COLON_table VALUES (1)")
            db.commit()
            db.close()
            run()
            config = tomllib.loads((root / "config/garage.toml").read_text())
            self.assertEqual(config["metadata_dir"], str(root))
            self.assertEqual(config["db_engine"], "sqlite")
            self.assertEqual(config["rpc_bind_addr"], "127.0.0.1:3901")
            self.assertEqual(len(config["rpc_secret"]), 64)
            self.assertEqual(config["s3_api"]["s3_region"], "garage")
