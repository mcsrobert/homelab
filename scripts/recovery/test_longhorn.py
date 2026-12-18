import json
from pathlib import Path
import runpy
import tempfile
import unittest

task = runpy.run_path("mise-tasks/recovery/longhorn")


class LonghornTest(unittest.TestCase):
    def test_staged(self):
        with tempfile.TemporaryDirectory() as root:
            store = Path(root)
            directory = store / "backupstore/volumes/09/2e/garage-meta/backups"
            directory.mkdir(parents=True)
            cfg = {
                "Name": "backup-a",
                "VolumeName": "garage-meta",
                "CreatedTime": "done",
                "SnapshotCreatedAt": "2026-01-02T00:00:00Z",
                "Size": "42",
            }
            (directory / "backup_backup-a.cfg").write_text(json.dumps(cfg))
            (directory / "backup_backup-b.cfg").write_text("{}")
            self.assertEqual(
                task["staged"](store), {"backup-a": (cfg["SnapshotCreatedAt"], 42)}
            )
            (directory / "backup_backup-b.cfg").write_text(json.dumps(cfg))
            with self.assertRaises(SystemExit):
                task["staged"](store)
            incomplete = {**cfg, "Name": "backup-b"}
            del incomplete["Size"]
            (directory / "backup_backup-b.cfg").write_text(json.dumps(incomplete))
            with self.assertRaisesRegex(SystemExit, "Unreadable"):
                task["staged"](store)

    def test_local(self):
        url = "nfs://nas:/volume1/longhorn"
        status = dict(
            state="Completed",
            volumeName="garage-meta",
            backupTargetName="default",
            volumeSize="1073741824",
            url=url + "?backup=backup-a&volume=garage-meta",
            snapshotCreatedAt="stamp",
        )
        objects = {
            "backuptargets.longhorn.io": {
                "spec": {"backupTargetURL": url},
                "status": {"available": True},
            },
            "volumes.longhorn.io": None,
            "backups.longhorn.io": {"status": status},
        }

        def render():
            return task["local"](lambda kind, *args: objects[kind], "nas", "backup-a")

        self.assertEqual(render()["spec"]["fromBackup"], status["url"])
        for key, value in [
            ("state", "Pending"),
            ("backupTargetName", "other"),
            ("url", "wrong"),
        ]:
            original = status[key]
            status[key] = value
            with self.assertRaises(SystemExit):
                render()
            status[key] = original
        objects["volumes.longhorn.io"] = {"metadata": {}}
        with self.assertRaises(SystemExit):
            render()
