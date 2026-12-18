import runpy
import unittest

preflight = runpy.run_path("mise-tasks/recovery/garage")["preflight"]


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
            preflight(lambda kind, *args: objects[kind], "nas", name, False)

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
            preflight(lambda kind, *args: objects[kind], "nas", "backup-a", True)

        check()
        for bad in [
            {"condition": "False"},
            {"phase": "Pending"},
            {"storage": "longhorn"},
            {"claim": "backup-b"},
        ]:
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                check(**bad)
