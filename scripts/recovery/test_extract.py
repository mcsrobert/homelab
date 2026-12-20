import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import repo


class ExtractTest(unittest.TestCase):
    def test_generic_image(self):
        stamp = "2026-12-20T00:38:09Z"
        info = dict(Name="backup-a", VolumeName="data", VolumeSize="3", SnapshotCreated=stamp)
        args = ["extract.py", "backup-a", stamp, "data", "3"]
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            (directory / "meta.raw").write_bytes(b"abc")

            def mapped(name):
                return Path(name) if name == "/work" else directory / Path(name).name

            def execute(mode):
                with (
                    patch.object(sys, "argv", [*args, mode]),
                    patch("pathlib.Path") as path,
                    patch("subprocess.check_output", return_value=json.dumps(info)),
                    patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)),
                ):
                    path.cwd.return_value = Path("/work")
                    path.side_effect = mapped
                    runpy.run_path(str(repo.ROOT / "scripts/recovery/extract.py"))

            with self.assertRaisesRegex(SystemExit, "Unexpected extraction mode"):
                execute("unknown")
            with self.assertRaises(SystemExit) as exit_status:
                execute("inspect")
            self.assertIsNone(exit_status.exception.code)
            self.assertEqual((directory / "volume.raw").read_bytes(), b"abc")
            self.assertFalse((directory / "meta").exists())
            self.assertEqual(json.loads((directory / "generation.json").read_text()),
                             {"volume": "data", "snapshot": stamp, "backup": "backup-a"})
            with self.assertRaises(FileExistsError):
                execute("inspect")

    def test_empty_size_argument(self):
        result = subprocess.run(
            [sys.executable, repo.ROOT / "mise-tasks/recovery/longhorn",
             "default", "backup-a", "--max-size", ""],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("requires both", result.stderr)
