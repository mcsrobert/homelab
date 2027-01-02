import gzip
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import repo


MONGODB = repo.component("habitica", "mongodb")
STAMP = "20261230T000700Z"
NEW = f"habitica-mongodb-{STAMP}.archive.gz"
PREVIOUS = "habitica-mongodb-20261229T000700Z.archive.gz"
OLDEST = "habitica-mongodb-20261228T000700Z.archive.gz"


class UploadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / "dump.archive.gz"
        self.archive.write_bytes(gzip.compress(b"test dump"))
        self.calls = self.root / "calls"
        self.calls.touch()
        self.script("date", f"echo {STAMP}")
        self.script("rclone", """
echo "$*" >> calls
[ "$1" != "$FAIL" ] || exit 1
case "$1" in
  copyto|deletefile) ;;
  lsf) printf '%s\\n' "$LISTING" ;;
  *) exit 2 ;;
esac
""")

    def script(self, name, body):
        path = self.root / name
        path.write_text("#!/bin/sh\nset -eu\n" + body)
        path.chmod(0o700)

    def upload(self, *listing, fail="", retention="2"):
        self.calls.write_text("")
        result = subprocess.run(
            ["/bin/sh", MONGODB / "resources/upload.sh"],
            cwd=self.root,
            env={
                "PATH": f"{self.root}:{os.defpath}",
                "BACKUP_BUCKET": "test",
                "BACKUP_ARCHIVE": str(self.archive),
                "RETENTION_COUNT": retention,
                "LISTING": "\n".join(listing),
                "FAIL": fail,
            },
            capture_output=True,
            text=True,
        )
        self.assertEqual("Backup complete" in result.stdout, result.returncode == 0)
        return result

    def test_prunes_only_old_dumps(self):
        result = self.upload(PREVIOUS, NEW, OLDEST, "habitica-mongodb-manual.archive.gz", PREVIOUS)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls.read_text().splitlines()
        self.assertIn(f"garage:test/{NEW}", calls[0])
        self.assertEqual([c for c in calls if c.startswith("deletefile")], [f"deletefile garage:test/{OLDEST}"])

    def test_missing_or_corrupt_archive_never_uploaded(self):
        for data in (b"", b"invalid gzip", gzip.compress(b"test")[:-4], None):
            with self.subTest(data=data):
                if data is None:
                    self.archive.unlink()
                else:
                    self.archive.write_bytes(data)
                self.assertNotEqual(self.upload(NEW).returncode, 0)
                self.assertEqual(self.calls.read_text(), "")

    def test_invalid_retention_never_uploads_or_prunes(self):
        for count in ("", "0", "08", "-1", "abc"):
            with self.subTest(count=count):
                self.assertNotEqual(self.upload(NEW, retention=count).returncode, 0)
                self.assertEqual(self.calls.read_text(), "")

    def test_missing_upload_or_clock_rollback_never_prunes(self):
        future = "habitica-mongodb-20261231T000700Z.archive.gz"
        for listing in ([], [PREVIOUS, OLDEST], [NEW, future, PREVIOUS]):
            with self.subTest(listing=listing):
                self.assertNotEqual(self.upload(*listing, retention="1").returncode, 0)
                self.assertNotIn("deletefile", self.calls.read_text())

    def test_rclone_errors_fail_the_job(self):
        for command in ("copyto", "lsf", "deletefile"):
            with self.subTest(command=command):
                self.assertNotEqual(self.upload(NEW, PREVIOUS, OLDEST, fail=command).returncode, 0)
                if command != "deletefile":
                    self.assertNotIn("deletefile", self.calls.read_text())


class BackupScheduleTest(unittest.TestCase):
    def test_latest_finish_precedes_garage_index_by_five_minutes(self):
        def daily_seconds(cron):
            minute, hour, *days = cron.split()
            self.assertEqual(days, ["*", "*", "*"])
            return (int(hour) * 60 + int(minute)) * 60

        job = repo.manifest(MONGODB / "cron-job.yaml", "CronJob")["spec"]
        jobs = repo.component("longhorn", "jobs") / "recurring-job.yaml"
        backup, = [
            obj["spec"] for obj in repo.manifests(jobs, "RecurringJob")
            if obj["spec"]["task"] == "backup" and "backup" in obj["spec"]["groups"]
        ]
        self.assertEqual(job["timeZone"], "Etc/UTC")
        deadline = (
            daily_seconds(job["schedule"])
            + job["startingDeadlineSeconds"]
            + job["jobTemplate"]["spec"]["activeDeadlineSeconds"]
        )
        self.assertLessEqual(deadline + 5 * 60, daily_seconds(backup["cron"]))
