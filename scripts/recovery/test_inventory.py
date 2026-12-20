import json
from pathlib import Path
import runpy
import unittest

task = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "mise-tasks/recovery/inventory")
)
claims = task["claims"]
generations = task["generations"]


def pvc(namespace, name, volume=None):
    spec = {"storageClassName": "longhorn"}
    if volume:
        spec["volumeName"] = volume
    return {"metadata": {"namespace": namespace, "name": name}, "spec": spec}


def backup(index, status=None, spec=None):
    return {
        "metadata": {"name": f"backup-{index}"},
        "status": {
            "volumeName": "data",
            "snapshotCreatedAt": f"2026-01-0{index}T00:00:00Z",
            "labels": {"KubernetesStatus": status},
        },
        "spec": {"labels": {"KubernetesStatus": spec}},
    }


class DiscoveryTest(unittest.TestCase):
    def test_snapshot_readiness_and_volume(self):
        item = {"metadata": {"name": "snap"}, "spec": {"volume": "source"}}
        self.assertEqual(task["snapshots"]([item], "other"), [])
        self.assertEqual(task["snapshots"]([item], "source"), [("-", "snap", "no")])
        item["status"] = {"readyToUse": True, "userCreated": True, "creationTime": "now"}
        self.assertEqual(task["snapshots"]([item], "source"), [("now", "snap", "yes")])

        pending = {**item, "status": {}}
        self.assertEqual(task["snapshots"]([pending, item], "source")[-1][0], "-")
        for changed in ({"userCreated": False}, {"error": "failed"}, {"markRemoved": True}):
            bad = {**item, "status": {**item["status"], **changed}}
            self.assertEqual(task["snapshots"]([bad], "source")[0][-1], "no")
        item["metadata"]["deletionTimestamp"] = "now"
        self.assertEqual(task["snapshots"]([item], "source")[0][-1], "no")

    def test_database_metadata(self):
        item = {"metadata": {"name": "job"}, "spec": {"cluster": {"name": "db"}}}
        self.assertEqual(task["databases"]([item], "other"), [])
        self.assertEqual(task["databases"]([item], "db")[0][0], "-")
        item["status"] = {"backupId": "id", "phase": "completed", "stoppedAt": "end",
                          "beginWal": "first", "endWal": "last", "endLSN": "0/ABC"}
        self.assertEqual(task["databases"]([item], "db"),
                         [("id", "completed", "end", "first", "last", "0/ABC", "-", "job")])
        pending = {**item, "status": {"method": "volumeSnapshot"}}
        self.assertEqual(task["databases"]([pending, item], "db")[-1][-2], "volumeSnapshot")


class ScheduleTest(unittest.TestCase):
    def schedule(self, labels):
        jobs = [
            {
                "metadata": {"name": name},
                "spec": {"task": kind, "groups": groups, "cron": "0 1 * * *", "retain": 7},
            }
            for name, kind, groups in [
                ("daily", "backup", ["main"]),
                ("extra", "backup", None),
                ("fallback", "backup", ["default"]),
                ("snap", "snapshot", ["main"]),
            ]
        ]
        return task["schedule"](labels, jobs)

    def test_direct_and_group_without_duplicates(self):
        labels = {
            "recurring-job.longhorn.io/extra": "enabled",
            "recurring-job.longhorn.io/daily": "enabled",
            "recurring-job-group.longhorn.io/main": "enabled",
        }
        self.assertEqual(
            self.schedule(labels), "daily (0 1 * * *, retain 7), extra (0 1 * * *, retain 7)"
        )

    def test_group_ignores_snapshots(self):
        labels = {"recurring-job-group.longhorn.io/main": "enabled"}
        self.assertEqual(self.schedule(labels), "daily (0 1 * * *, retain 7)")

    def test_implicit_default(self):
        self.assertEqual(self.schedule({"app": "db"}), "fallback (0 1 * * *, retain 7)")

    def test_snapshot_only(self):
        self.assertEqual(self.schedule({"recurring-job.longhorn.io/snap": "enabled"}), "none")

    def test_disabled_group(self):
        self.assertEqual(self.schedule({"recurring-job-group.longhorn.io/main": "disabled"}), "none")


class InventoryTest(unittest.TestCase):
    def setUp(self):
        old = json.dumps({"namespace": "ns", "pvcName": "old"})
        new = json.dumps({"namespace": "ns", "pvcName": "new"})
        self.items = [
            backup(5, "broken"),
            backup(2, new, old),
            backup(1, old),
            backup(3, None, new),
            backup(4, "broken", new),
            backup(6),
        ]

    def test_volume_includes_unknown_and_renamed_claims(self):
        rows = generations(self.items, "data")
        self.assertEqual(
            [r[2] for r in rows], ["ns/old", "ns/new", "ns/new", "ns/new", "-", "-"]
        )
        self.assertEqual([r[3] for r in rows], [f"backup-{i}" for i in range(1, 7)])

    def test_claim_uses_status_then_spec(self):
        self.assertEqual(
            [r[3] for r in generations(self.items, "ns/new")],
            ["backup-2", "backup-3", "backup-4"],
        )

    def test_missing_snapshot_time_sorts_last(self):
        self.items[0]["status"].pop("snapshotCreatedAt")
        self.assertEqual(generations(self.items, "data")[-1][3], "backup-5")

    def test_claims_filter_by_volume_or_claim(self):
        items = [pvc("ns", "b", "vol-b"), pvc("ns", "a", "vol-a"), pvc("other", "c")]
        schedules = {"vol-a": "none"}
        self.assertEqual(len(claims(items, schedules)), 3)
        self.assertEqual(claims(items, schedules, "vol-a"), [("ns", "a", "vol-a", "longhorn", "none")])
        self.assertEqual(claims(items, schedules, "other/c"), [("other", "c", "-", "longhorn", "-")])
        self.assertEqual(claims(items, schedules, "missing"), [])


if __name__ == "__main__":
    unittest.main()
