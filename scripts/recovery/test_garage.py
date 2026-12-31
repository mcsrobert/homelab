import builtins
from contextlib import redirect_stdout
import io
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

import garage
import longhorn
import repo


class GarageTest(unittest.TestCase):
    def test_local(self):
        volume = {
            "metadata": {"annotations": {"recovery.home.arpa/snapshot": "stamp"}},
            "status": {"state": "detached", "restoreRequired": False},
            "spec": {
                "size": "1073741824",
                "fromBackup": "nfs://nas:/volume1/longhorn?backup=backup-a&volume=garage-meta"
            },
        }
        objects = {"volumes.longhorn.io": volume, "pv": {"items": []}, "namespace": None}

        def check(name="backup-a"):
            return garage.preflight(
                lambda kind, *args: objects[kind],
                "nfs://nas:/volume1/longhorn",
                "garage-meta",
                name,
                False, 2**30,
            )

        self.assertEqual(check(), 2**30)
        for size in (None, "0", "bogus", "42", str(2**31)):
            volume["spec"]["size"] = size
            with self.assertRaises(SystemExit):
                check()
        volume["spec"]["size"] = str(2**29)
        self.assertEqual(check(), 2**29)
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
        def check(condition="True", phase="Bound", storage="longhorn-no-backup", claim="backup-a", snapshot="stamp", source="volume"):
            def meta(name):
                return {"annotations": {
                    "recovery.home.arpa/backup": name,
                    "recovery.home.arpa/snapshot": "stamp",
                    "recovery.home.arpa/volume": "volume",
                }}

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
            annotations = objects["pvc"]["metadata"]["annotations"]
            annotations["recovery.home.arpa/snapshot"] = snapshot
            annotations["recovery.home.arpa/volume"] = source
            return garage.preflight(lambda kind, *args: objects[kind], "url", "volume", "backup-a", True, 2**30)

        self.assertEqual(check(), "stamp")
        for bad in [
            {"source": "other"},
            {"snapshot": "other"},
            {"snapshot": None},
            {"condition": "False"},
            {"phase": "Pending"},
            {"storage": "longhorn"},
            {"claim": "backup-b"},
        ]:
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                check(**bad)

    def test_render_offsite(self):
        source = repo.garage()
        restore = longhorn.offsite(repo.backup_target(), source, "backup-a", "stamp")
        _, _, pvc, job = restore["items"]
        pvc["status"] = {"phase": "Bound"}
        job["status"] = {"conditions": [{"type": "Complete", "status": "True"}]}

        def get(kind, *args):
            return {"job": job, "pvc": pvc}[kind]

        manifest = garage.render(source, "backup-a", get, offsite=True)
        items = {obj["kind"]: obj for obj in manifest["items"]}
        self.assertNotIn("PersistentVolumeClaim", items)
        pod = items["Pod"]["spec"]
        self.assertEqual(
            pod["initContainers"][0]["env"], [{"name": "REGION", "value": source["region"]}]
        )
        self.assertNotIn("ExternalSecret", items)
        self.assertEqual(pod["volumes"][0]["persistentVolumeClaim"]["claimName"], pvc["metadata"]["name"])
        self.assertEqual(json.loads(pod["initContainers"][0]["command"][3]), {
            "backup": "backup-a", "snapshot": "stamp", "volume": source["volume"],
        })
        with self.assertRaisesRegex(SystemExit, "generation mismatch"):
            garage.render(source, "backup-b", get, offsite=True)

    def test_check(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / "config").mkdir()
            base = {**repo.garage()["config"], "metadata_dir": str(root)}
            db = sqlite3.connect(root / "db.sqlite")
            db.execute("CREATE TABLE tree_object_COLON_table (k, v)")
            db.commit()
            real = builtins.open

            (root / "generation.json").write_text(json.dumps({"backup": "a", "snapshot": "now"}))

            def run(generation=""):
                with (
                    mock.patch.object(sys, "argv", ["check", generation, json.dumps(base)]),
                    mock.patch.dict(os.environ, {"REGION": "garage"}),
                    mock.patch.object(
                        builtins, "open", lambda path, *a, **k: real(root / path[1:], *a, **k)
                    ),
                ):
                    runpy.run_path(str(repo.ROOT / "scripts/recovery/check_garage.py"))

            with self.assertRaisesRegex(SystemExit, "no objects"):
                run()
            for name, state in [
                ("db/base/20260102T000001/backup.info", b"Complete"),
                ("db/base/20260102T000001/data.tar.bz2", b"Complete"),
                ("db/base/20260101T000001/backup.info", b"Complete DeleteMarker"),
                ("db/wals/0000000100000000/000000010000000000000001.bz2", b"Complete"),
            ]:
                db.execute("INSERT INTO tree_object_COLON_table VALUES (?, ?)", (b"\xff" * 32 + name.encode(), state))
            db.commit()
            db.close()
            with self.assertRaisesRegex(SystemExit, "unexpected backup generation"):
                run(json.dumps({"backup": "a", "snapshot": "then"}))
            output = io.StringIO()
            with redirect_stdout(output):
                run(json.dumps({"backup": "a", "snapshot": "now"}))
            self.assertEqual(
                output.getvalue().splitlines(),
                ["Garage metadata ok: 4 objects", "PostgreSQL base backup: 20260102T000001 server: db"],
            )
            config = tomllib.loads((root / "config/garage.toml").read_text())
            self.assertEqual(config["metadata_dir"], str(root))
            self.assertEqual(config["db_engine"], "sqlite")
            self.assertEqual(config["rpc_bind_addr"], "127.0.0.1:3901")
            self.assertEqual(len(config["rpc_secret"]), 64)
            self.assertEqual(config["s3_api"]["s3_region"], "garage")
