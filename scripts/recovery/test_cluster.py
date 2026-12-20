import io
import subprocess
import unittest
from unittest.mock import patch

from cluster import Cluster


class ClusterTest(unittest.TestCase):
    @patch("cluster.subprocess.check_output")
    def test_context_is_pinned(self, command):
        command.side_effect = ["test cluster\n", "https://test.invalid", b"\n", b'{"items": []}']
        with patch("sys.stderr", new_callable=io.StringIO) as err, patch(
            "sys.stdout", new_callable=io.StringIO
        ) as out:
            cluster = Cluster()
            self.assertIsNone(cluster.get("pod", "verify", "--ignore-not-found"))
            cluster.review(cluster.get("pvc"))
        self.assertIn("kubectl --context 'test cluster' create", err.getvalue())
        self.assertIn('"items": []', out.getvalue())
        for call in command.call_args_list[2:]:
            self.assertEqual(call.args[0][:4], ["kubectl", "--context", "test cluster", "get"])

    @patch("cluster.subprocess.check_output", side_effect=subprocess.CalledProcessError(1, "kubectl"))
    def test_no_context(self, command):
        with self.assertRaises(SystemExit):
            Cluster()

    @patch("cluster.subprocess.check_output", side_effect=["default", "https://example.invalid:6443"])
    def test_inventory_context(self, command):
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            Cluster(report=True)
        self.assertIn("default (https://example.invalid:6443)", out.getvalue())
