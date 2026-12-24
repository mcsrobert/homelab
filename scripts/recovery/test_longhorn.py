import json
from pathlib import Path
import runpy
import tempfile
import unittest

import repo

task = runpy.run_path(str(repo.ROOT / "mise-tasks/recovery/longhorn"))


class LonghornTest(unittest.TestCase):
    def test_staged(self):
        with tempfile.TemporaryDirectory() as root:
            store = Path(root)
            directory = store / "backupstore/volumes/09/2e/garage-meta/backups"
            directory.mkdir(parents=True)
            (directory.parent / "volume.cfg").write_text(json.dumps({"Name": "garage-meta", "Size": "1073741824"}))
            cfg = {
                "Labels": {"KubernetesStatus": json.dumps({"namespace": "default", "pvcName": "old"})},
                "Name": "backup-a",
                "VolumeName": "garage-meta",
                "CreatedTime": "2026-01-02T00:00:05Z",
                "SnapshotCreatedAt": "2026-01-02T00:00:00Z",
                "Size": "42",
            }
            (directory / "backup_backup-a.cfg").write_text(json.dumps(cfg))
            (directory / "backup_backup-b.cfg").write_text("{}")
            self.assertEqual(
                task["staged"](store, "garage-meta"), {"backup-a": (cfg["SnapshotCreatedAt"], cfg["CreatedTime"], 2**30, "garage-meta", "default/old")}
            )
            other = directory.parents[1] / "pvc-123" / "backups"
            other.mkdir(parents=True)
            data = dict(cfg, Name="backup-c", VolumeName="pvc-123", Labels={})
            (other / "backup_backup-c.cfg").write_text(json.dumps(data))
            for meta in (None, {"Name": "wrong", "Size": "100"}, {"Name": "pvc-123", "Size": "1"}):
                if meta:
                    (other.parent / "volume.cfg").write_text(json.dumps(meta))
                with self.assertRaises(SystemExit):
                    task["staged"](store, None)
            (other.parent / "volume.cfg").write_text(json.dumps({"Name": "pvc-123", "Size": "1073741824"}))
            self.assertEqual(task["staged"](store, None)["backup-c"][3:], ("pvc-123", "-"))
            (directory / "backup_backup-b.cfg").write_text(json.dumps(cfg))
            with self.assertRaises(SystemExit):
                task["staged"](store, "garage-meta")
            (directory / "backup_backup-b.cfg").write_text(json.dumps({**cfg, "Name": "backup-b", "CreatedTime": "done"}))
            with self.assertRaisesRegex(SystemExit, "Unreadable"):
                task["staged"](store, "garage-meta")
            incomplete = {**cfg, "Name": "backup-b"}
            del incomplete["Size"]
            (directory / "backup_backup-b.cfg").write_text(json.dumps(incomplete))
            with self.assertRaisesRegex(SystemExit, "Unreadable"):
                task["staged"](store, "garage-meta")
            with self.assertRaisesRegex(SystemExit, "No completed"):
                task["staged"](store, "other")

    def test_offsite(self):
        ids = {"runAsUser": 7000, "runAsGroup": 7001, "fsGroup": 7001}
        target = {"server": "nas", "path": "/volume1/longhorn"}
        garage = {"volume": "garage-meta", "size": 1536 * 2**20, "ids": ids}
        namespace, policy, claim, job = task["offsite"](target, garage, "backup-a", "stamp")["items"]
        self.assertEqual(policy["spec"]["policyTypes"], ["Ingress", "Egress"])
        self.assertEqual(policy["spec"]["podSelector"]["matchLabels"], job["spec"]["template"]["metadata"]["labels"])
        inspection = task["offsite"](target, garage, "backup-a", "stamp", inspect=True)["items"]
        out = inspection[-1]["spec"]["template"]["spec"]["volumes"][1]
        self.assertEqual(out["persistentVolumeClaim"]["claimName"], "drill-inspect")
        self.assertEqual(inspection[-1]["metadata"]["annotations"], {
            "recovery.home.arpa/backup": "backup-a",
            "recovery.home.arpa/volume": "garage-meta",
            "recovery.home.arpa/snapshot": "stamp",
        })
        self.assertEqual(inspection[-2]["metadata"]["name"], "drill-inspect")
        self.assertEqual(inspection[-1]["spec"]["template"]["spec"]["containers"][0]["command"][-1], "inspect")
        self.assertEqual(namespace["metadata"]["name"], "recovery")
        self.assertEqual(claim["spec"]["storageClassName"], "longhorn-no-backup")
        self.assertEqual(claim["spec"]["resources"]["requests"]["storage"], "3Gi")
        pod = job["spec"]["template"]["spec"]
        self.assertLessEqual(ids.items(), pod["securityContext"].items())
        volumes = {volume["name"]: volume for volume in pod["volumes"]}
        self.assertEqual(volumes["work"]["emptyDir"]["sizeLimit"], "4608Mi")
        self.assertEqual(
            volumes["store"]["nfs"], {"server": "nas", "path": "/volume1/recovery/longhorn"}
        )
        container = pod["containers"][0]
        self.assertEqual(container["resources"]["requests"]["ephemeral-storage"], "4608Mi")
        self.assertEqual(
            container["command"][3:], ["backup-a", "stamp", "garage-meta", str(1536 * 2**20)]
        )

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
            "pv": {"items": []},
            "backups.longhorn.io": {"status": status},
        }

        def render(destination="drill-meta"):
            return task["local"](
                lambda kind, *args: objects[kind],
                {"url": url},
                {"volume": "garage-meta", "size": 2**30, "destination": destination},
                "backup-a",
            )

        self.assertEqual(render()["spec"]["fromBackup"], status["url"])
        status["volumeSize"] = "536870912"
        self.assertEqual(render()["spec"]["size"], "536870912")
        status["volumeSize"] = "1073741824"
        for key, value in [
            ("volumeSize", "0"),
            ("volumeSize", "42"),
            ("state", "Pending"),
            ("backupTargetName", "other"),
            ("url", "wrong"),
            ("volumeSize", "2147483648"),
        ]:
            original = status[key]
            status[key] = value
            with self.assertRaises(SystemExit):
                render()
            status[key] = original
        self.assertEqual(render("drill-inspect")["metadata"]["name"], "drill-inspect")
        objects["pv"]["items"].append({"spec": {"csi": {"volumeHandle": "drill-inspect"}}})
        with self.assertRaisesRegex(SystemExit, "PV still references"):
            render("drill-inspect")
        objects["volumes.longhorn.io"] = {"metadata": {}}
        with self.assertRaises(SystemExit):
            render()
