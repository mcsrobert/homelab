import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "filter_plugins"))

import cluster_checks  # noqa: E402


def _k8s_node(name, ready="True"):
    conditions = [] if ready is None else [{"type": "Ready", "status": ready}]
    return {"metadata": {"name": name}, "status": {"conditions": conditions}}


def _lh_node(
    name,
    disk_uuid="disk-1",
    allow_scheduling=True,
    eviction_requested=False,
    disk_allow_scheduling=True,
    disk_eviction_requested=False,
    node_ready="True",
    node_schedulable="True",
    disk_ready="True",
    disk_schedulable="True",
    include_disk=True,
):
    disks = (
        {
            "default": {
                "allowScheduling": disk_allow_scheduling,
                "evictionRequested": disk_eviction_requested,
            }
        }
        if include_disk
        else {}
    )
    disk_status = (
        {
            "default": {
                "diskUUID": disk_uuid,
                "conditions": [
                    {"type": "Ready", "status": disk_ready},
                    {"type": "Schedulable", "status": disk_schedulable},
                ],
            }
        }
        if include_disk
        else {}
    )
    return {
        "kind": "Node",
        "metadata": {"name": name},
        "spec": {
            "allowScheduling": allow_scheduling,
            "evictionRequested": eviction_requested,
            "disks": disks,
        },
        "status": {
            "conditions": [
                {"type": "Ready", "status": node_ready},
                {"type": "Schedulable", "status": node_schedulable},
            ],
            "diskStatus": disk_status,
        },
    }


def _lh_volume(
    name,
    replicas=2,
    state="attached",
    robustness="healthy",
    locality="disabled",
    namespace="default",
    pvc="data",
):
    return {
        "kind": "Volume",
        "metadata": {"name": name},
        "spec": {
            "numberOfReplicas": replicas,
            "dataLocality": locality,
        },
        "status": {
            "state": state,
            "robustness": robustness,
            "kubernetesStatus": {"namespace": namespace, "pvcName": pvc},
        },
    }


def _lh_replica(
    name,
    volume,
    node_id,
    disk_id="disk-1",
    active=True,
    eviction_requested=False,
    healthy_at="2026-12-01T00:00:00Z",
    failed_at="",
    last_failed_at="",
    last_healthy_at="2026-12-01T00:00:00Z",
    current_state="running",
    deleting=False,
):
    meta = {"name": name}
    if deleting:
        meta["deletionTimestamp"] = "2026-12-02T00:00:00Z"
    return {
        "kind": "Replica",
        "metadata": meta,
        "spec": {
            "volumeName": volume,
            "nodeID": node_id,
            "diskID": disk_id,
            "active": active,
            "evictionRequested": eviction_requested,
            "healthyAt": healthy_at,
            "failedAt": failed_at,
            "lastFailedAt": last_failed_at,
            "lastHealthyAt": last_healthy_at,
        },
        "status": {"currentState": current_state},
    }


def _lh_engine(name, volume, node_id, replica_modes, active=True, current_state="running"):
    return {
        "kind": "Engine",
        "metadata": {"name": name},
        "spec": {
            "volumeName": volume,
            "nodeID": node_id,
            "active": active,
        },
        "status": {
            "currentState": current_state,
            "replicaModeMap": replica_modes,
        },
    }


def _kubectl_ok(items):
    return {"rc": 0, "stdout": json.dumps({"items": items}), "stderr": ""}


class K8sNodeFiltersTest(unittest.TestCase):
    def test_k8s_node_ready_handles_single_and_list(self):
        self.assertTrue(cluster_checks.k8s_node_ready(_k8s_node("rk1-1", "True")))
        self.assertTrue(cluster_checks.k8s_node_ready([_k8s_node("rk1-1", "True")]))
        self.assertFalse(cluster_checks.k8s_node_ready(_k8s_node("rk1-1", "False")))
        self.assertFalse(cluster_checks.k8s_node_ready(_k8s_node("rk1-1", None)))
        self.assertFalse(cluster_checks.k8s_node_ready({"metadata": {"name": "rk1-1"}}))
        self.assertFalse(cluster_checks.k8s_node_ready([]))
        self.assertFalse(cluster_checks.k8s_node_ready(None))

    def test_k8s_unready_nodes(self):
        nodes = [
            _k8s_node("rk1-1", "True"),
            _k8s_node("rk1-2", "False"),
            {"metadata": {"name": "rk1-3"}},
        ]
        self.assertEqual(cluster_checks.k8s_unready_nodes(nodes), ["rk1-2", "rk1-3"])

    def test_k8s_evictable_pods(self):
        pods = [
            {"metadata": {"namespace": "default", "name": "app"}, "status": {"phase": "Running"}},
            {
                "metadata": {
                    "namespace": "kube-system",
                    "name": "ds",
                    "ownerReferences": [{"kind": "DaemonSet"}],
                },
                "status": {"phase": "Running"},
            },
            {
                "metadata": {
                    "namespace": "kube-system",
                    "name": "kube-vip",
                    "annotations": {"kubernetes.io/config.mirror": "abc"},
                },
                "status": {"phase": "Running"},
            },
            {"metadata": {"namespace": "default", "name": "done"}, "status": {"phase": "Succeeded"}},
            {"metadata": {"namespace": "default", "name": "err"}, "status": {"phase": "Failed"}},
        ]
        self.assertEqual(cluster_checks.k8s_evictable_pods(pods), ["default/app"])

    def test_k8s_evictable_pods_rejects_malformed_input(self):
        with self.assertRaises(ValueError):
            cluster_checks.k8s_evictable_pods(None)
        with self.assertRaises(ValueError):
            cluster_checks.k8s_evictable_pods({})
        with self.assertRaises(ValueError):
            cluster_checks.k8s_evictable_pods(["not-a-pod"])


class LonghornFiltersTest(unittest.TestCase):
    STORAGE_NODES = ["turingpi-rk1-1", "turingpi-rk1-2", "turingpi-rk1-3"]

    def test_longhorn_node_ready(self):
        self.assertTrue(cluster_checks.longhorn_node_ready(_lh_node("turingpi-rk1-1")))
        self.assertTrue(cluster_checks.longhorn_node_ready([_lh_node("turingpi-rk1-1")]))
        self.assertFalse(
            cluster_checks.longhorn_node_ready(_lh_node("turingpi-rk1-1", include_disk=False))
        )
        self.assertFalse(
            cluster_checks.longhorn_node_ready(_lh_node("turingpi-rk1-1", disk_schedulable="False"))
        )
        self.assertFalse(
            cluster_checks.longhorn_node_ready(_lh_node("turingpi-rk1-1", node_ready="False"))
        )
        self.assertFalse(
            cluster_checks.longhorn_node_ready(_lh_node("turingpi-rk1-1", disk_uuid=""))
        )
        self.assertFalse(cluster_checks.longhorn_node_ready([]))

    def test_eviction_rejects_blank_disk_identity(self):
        items = [
            _lh_node("turingpi-rk1-1", disk_uuid=""),
            _lh_node("turingpi-rk1-2", disk_uuid="d2"),
            _lh_volume("vol-detached", replicas=2, state="detached", robustness="unknown"),
            _lh_replica("r1", "vol-detached", "turingpi-rk1-1", disk_id=""),
            _lh_replica("r2", "vol-detached", "turingpi-rk1-2", disk_id="d2"),
            _lh_replica("r3", "vol-detached", "turingpi-rk1-3", disk_id="d3"),
        ]
        problems = cluster_checks.longhorn_eviction_problems(
            _kubectl_ok(items), "turingpi-rk1-3", self.STORAGE_NODES
        )
        self.assertEqual(
            problems,
            [
                "the healthy storage nodes besides turingpi-rk1-3 are "
                "[turingpi-rk1-2], not [turingpi-rk1-1, turingpi-rk1-2]"
            ],
        )

        items_with_valid_nodes = [
            _lh_node("turingpi-rk1-1", disk_uuid="d1"),
            _lh_node("turingpi-rk1-2", disk_uuid="d2"),
            _lh_volume("vol-detached", replicas=2, state="detached", robustness="unknown"),
            _lh_replica("r1", "vol-detached", "turingpi-rk1-1", disk_id=""),
            _lh_replica("r2", "vol-detached", "turingpi-rk1-2", disk_id="d2"),
            _lh_replica("r3", "vol-detached", "turingpi-rk1-3", disk_id="d3"),
        ]
        problems = cluster_checks.longhorn_eviction_problems(
            _kubectl_ok(items_with_valid_nodes), "turingpi-rk1-3", self.STORAGE_NODES
        )
        self.assertEqual(
            problems,
            ["vol-detached (default/data) has usable replicas on 1 other nodes"],
        )

    def test_eviction_kubectl_failure(self):
        problems = cluster_checks.longhorn_eviction_problems(
            {"rc": 1, "stderr": "connection refused", "stdout": ""},
            "turingpi-rk1-3",
            self.STORAGE_NODES,
        )
        self.assertEqual(problems, ["kubectl failed: connection refused"])

    def test_eviction_three_replica_volume_on_three_nodes_passes(self):
        items = [
            _lh_node("turingpi-rk1-1", disk_uuid="d1"),
            _lh_node("turingpi-rk1-2", disk_uuid="d2"),
            _lh_node("turingpi-rk1-3", disk_uuid="d3", allow_scheduling=False, eviction_requested=True),
            _lh_volume("vol-3", replicas=3, state="attached", robustness="healthy"),
            _lh_replica("r1", "vol-3", "turingpi-rk1-1", disk_id="d1"),
            _lh_replica("r2", "vol-3", "turingpi-rk1-2", disk_id="d2"),
            _lh_replica("r3", "vol-3", "turingpi-rk1-3", disk_id="d3"),
            _lh_engine("e1", "vol-3", "turingpi-rk1-1", {"r1": "RW", "r2": "RW", "r3": "RW"}),
        ]
        problems = cluster_checks.longhorn_eviction_problems(
            _kubectl_ok(items),
            "turingpi-rk1-3",
            self.STORAGE_NODES,
            require_off_node=True,
            node_drained=False,
        )
        self.assertEqual(problems, [])

    def test_eviction_requires_rw_mode_for_attached_volume(self):
        items = [
            _lh_node("turingpi-rk1-1", disk_uuid="d1"),
            _lh_node("turingpi-rk1-2", disk_uuid="d2"),
            _lh_volume("vol-2", replicas=2, state="attached", robustness="healthy"),
            _lh_replica("r1", "vol-2", "turingpi-rk1-1", disk_id="d1"),
            _lh_replica("r2", "vol-2", "turingpi-rk1-2", disk_id="d2"),
            _lh_replica("r3", "vol-2", "turingpi-rk1-3", disk_id="d3"),
            _lh_engine("e1", "vol-2", "turingpi-rk1-1", {"r1": "RW", "r2": "WO", "r3": "RW"}),
        ]
        problems = cluster_checks.longhorn_eviction_problems(
            _kubectl_ok(items),
            "turingpi-rk1-3",
            self.STORAGE_NODES,
        )
        self.assertEqual(problems, ["vol-2 (default/data) has usable replicas on 1 other nodes"])

    def test_eviction_rejects_strict_local_on_target(self):
        items = [
            _lh_node("turingpi-rk1-1", disk_uuid="d1"),
            _lh_node("turingpi-rk1-2", disk_uuid="d2"),
            _lh_volume("vol-pg", replicas=1, locality="strict-local"),
            _lh_replica("r1", "vol-pg", "turingpi-rk1-3", disk_id="d3"),
        ]
        problems = cluster_checks.longhorn_eviction_problems(
            _kubectl_ok(items),
            "turingpi-rk1-3",
            self.STORAGE_NODES,
            require_off_node=False,
        )
        self.assertEqual(
            problems,
            ["vol-pg (default/data) is strict-local with its replica on turingpi-rk1-3"],
        )

    def test_eviction_allows_degraded_only_when_drained(self):
        items = [
            _lh_node("turingpi-rk1-1", disk_uuid="d1"),
            _lh_node("turingpi-rk1-2", disk_uuid="d2"),
            _lh_volume("vol-3", replicas=3, state="attached", robustness="degraded"),
            _lh_replica("r1", "vol-3", "turingpi-rk1-1", disk_id="d1"),
            _lh_replica("r2", "vol-3", "turingpi-rk1-2", disk_id="d2"),
            _lh_replica("r3", "vol-3", "turingpi-rk1-3", disk_id="d3"),
            _lh_engine("e1", "vol-3", "turingpi-rk1-1", {"r1": "RW", "r2": "RW"}),
        ]
        before_drain = cluster_checks.longhorn_eviction_problems(
            _kubectl_ok(items), "turingpi-rk1-3", self.STORAGE_NODES, node_drained=False
        )
        after_drain = cluster_checks.longhorn_eviction_problems(
            _kubectl_ok(items), "turingpi-rk1-3", self.STORAGE_NODES, node_drained=True
        )
        self.assertEqual(before_drain, ["vol-3 (default/data) is degraded"])
        self.assertEqual(after_drain, [])

    def test_eviction_catches_orphaned_replica_and_engine_on_drained_node(self):
        items = [
            _lh_node("turingpi-rk1-1", disk_uuid="d1"),
            _lh_node("turingpi-rk1-2", disk_uuid="d2"),
            _lh_replica("orphan-r", "missing-vol", "turingpi-rk1-3", disk_id="d3"),
            _lh_engine("stale-e", "other-vol", "turingpi-rk1-3", {}),
        ]
        problems = cluster_checks.longhorn_eviction_problems(
            _kubectl_ok(items),
            "turingpi-rk1-3",
            self.STORAGE_NODES,
            node_drained=True,
        )
        self.assertEqual(
            problems,
            [
                "replica orphan-r on turingpi-rk1-3 has no volume",
                "engine stale-e is on turingpi-rk1-3",
            ],
        )

    def test_eviction_rejects_unhealthy_other_storage_node(self):
        items = [
            _lh_node("turingpi-rk1-1", disk_uuid="d1"),
            _lh_node("turingpi-rk1-2", disk_uuid="d2", disk_allow_scheduling=False),
        ]
        problems = cluster_checks.longhorn_eviction_problems(
            _kubectl_ok(items), "turingpi-rk1-3", self.STORAGE_NODES
        )
        self.assertEqual(
            problems,
            [
                "the healthy storage nodes besides turingpi-rk1-3 are "
                "[turingpi-rk1-1], not [turingpi-rk1-1, turingpi-rk1-2]"
            ],
        )


class EtcdFiltersTest(unittest.TestCase):
    def test_etcd_member_problems_ok(self):
        response = {
            "status": 200,
            "json": {
                "members": [
                    {"ID": "10", "peerURLs": ["https://192.168.178.31:2380"]},
                    {"ID": "20", "peerURLs": ["https://192.168.178.32:2380"]},
                ]
            },
        }
        expected = ["https://192.168.178.32:2380", "https://192.168.178.31:2380"]
        self.assertEqual(cluster_checks.etcd_member_problems(response, expected), [])

    def test_etcd_member_problems_detects_mismatch_and_learner(self):
        response = {
            "status": 200,
            "json": {
                "members": [
                    {"ID": "10", "peerURLs": ["https://192.168.178.31:2380"], "isLearner": True},
                ]
            },
        }
        problems = cluster_checks.etcd_member_problems(
            response, ["https://192.168.178.31:2380", "https://192.168.178.32:2380"]
        )
        self.assertEqual(len(problems), 2)
        self.assertIn("is a learner", problems[1])

    def test_etcd_member_problems_rejects_malformed_entries(self):
        expected = ["https://192.168.178.31:2380"]
        self.assertEqual(
            cluster_checks.etcd_member_problems({"status": 200, "json": None}, expected),
            ["the member list response is malformed"],
        )
        self.assertEqual(
            cluster_checks.etcd_member_problems(
                {
                    "status": 200,
                    "json": {
                        "members": [
                            {"ID": "10", "peerURLs": ["https://192.168.178.31:2380"]},
                            "not-a-member",
                        ]
                    },
                },
                expected,
            ),
            ["the member list contains a malformed member entry"],
        )

    def test_etcd_missing_peer_metrics(self):
        members = [
            {"ID": "26", "peerURLs": ["https://192.168.178.31:2380"]},
            {"ID": "42", "peerURLs": ["https://192.168.178.32:2380"]},
        ]
        metrics = 'etcd_network_active_peers{Local="1a",Remote="2a"} 1\n'
        self.assertEqual(
            cluster_checks.etcd_missing_peer_metrics(
                metrics, members, "https://192.168.178.31:2380", ["https://192.168.178.32:2380"]
            ),
            [],
        )
        self.assertEqual(
            cluster_checks.etcd_missing_peer_metrics(
                "", members, "https://192.168.178.31:2380", ["https://192.168.178.32:2380"]
            ),
            ['etcd_network_active_peers{Local="1a",Remote="2a"} 1'],
        )


class Rk1FanPendingTest(unittest.TestCase):
    VALID = {
        "attempt": 1,
        "boot_id": "12345678-1234-1234-1234-123456789abc",
        "cooling_levels": [0, 100, 255],
        "temp_trips": [50000, 1, 70000, 2],
    }

    def test_valid_record(self):
        self.assertEqual(cluster_checks.rk1_fan_parse_pending(json.dumps(self.VALID)), self.VALID)

    def test_rejects_malformed_and_booleans(self):
        self.assertIsNone(cluster_checks.rk1_fan_parse_pending("not json"))
        self.assertIsNone(cluster_checks.rk1_fan_parse_pending(json.dumps({**self.VALID, "attempt": True})))
        self.assertIsNone(cluster_checks.rk1_fan_parse_pending(json.dumps({**self.VALID, "attempt": 3})))
        self.assertIsNone(
            cluster_checks.rk1_fan_parse_pending(
                json.dumps({**self.VALID, "boot_id": self.VALID["boot_id"] + "\n"})
            )
        )
        self.assertIsNone(
            cluster_checks.rk1_fan_parse_pending(json.dumps({**self.VALID, "cooling_levels": "0 100"}))
        )
        self.assertIsNone(
            cluster_checks.rk1_fan_parse_pending(json.dumps({**self.VALID, "cooling_levels": [0, True]}))
        )
        self.assertIsNone(
            cluster_checks.rk1_fan_parse_pending(json.dumps({**self.VALID, "extra": 1}))
        )


if __name__ == "__main__":
    unittest.main()
