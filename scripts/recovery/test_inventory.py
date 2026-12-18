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
        self.assertEqual(len(claims(items)), 3)
        self.assertEqual(claims(items, "vol-a"), [("ns", "a", "vol-a", "longhorn")])
        self.assertEqual(claims(items, "other/c"), [("other", "c", "-", "longhorn")])
        self.assertEqual(claims(items, "missing"), [])


if __name__ == "__main__":
    unittest.main()
