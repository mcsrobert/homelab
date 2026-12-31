import subprocess
import sys
import unittest

import repo


class RecoveryCliTest(unittest.TestCase):
    def test_task_help(self):
        for task, argument in {
            "cnpg": "--target-time",
            "garage": "backup_id",
            "hold": "allow",
            "inventory": "--snapshots",
            "longhorn": "--store",
        }.items():
            with self.subTest(task=task):
                help_text = subprocess.check_output(
                    [sys.executable, repo.ROOT / "mise-tasks/recovery" / task, "--help"],
                    text=True,
                )
                self.assertIn(argument, help_text)
