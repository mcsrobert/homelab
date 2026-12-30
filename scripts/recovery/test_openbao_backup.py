import gzip
import io
import os
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile
import textwrap
import unittest

import hold
import repo

BACKUP_DIR = repo.component("openbao", "backup")
SNAPSHOT_SCRIPT = BACKUP_DIR / "resources/snapshot.sh"
UPLOAD_SCRIPT = BACKUP_DIR / "resources/upload.sh"


def make_snapshot_bytes(members=("meta.json", "state.bin", "SHA256SUMS")):
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        with tarfile.open(fileobj=gz, mode="w") as tf:
            for name in members:
                payload = f"content-of-{name}\n".encode()
                info = tarfile.TarInfo(name=name)
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


def write_executable(path: Path, content: str):
    path.write_text(content)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class SnapshotScriptTest(unittest.TestCase):
    def run_snapshot(self, mock_bao: str, jwt_content: str | None = "test-jwt"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_executable(bin_dir / "bao", mock_bao)

            jwt_path = root / "token"
            if jwt_content is not None:
                jwt_path.write_text(jwt_content)
            archive_path = root / "openbao-raft.snap"
            log_path = root / "bao.log"

            env = {
                **{k: v for k, v in os.environ.items() if k not in ("BAO_TOKEN", "VAULT_TOKEN")},
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "BAO_ADDR": "https://openbao:8200",
                "OPENBAO_K8S_ROLE": "openbao-raft-backup",
                "OPENBAO_JWT_FILE": str(jwt_path),
                "BACKUP_ARCHIVE": str(archive_path),
                "MOCK_LOG": str(log_path),
                "MOCK_ARCHIVE": str(archive_path),
            }
            proc = subprocess.run(
                ["/bin/sh", str(SNAPSHOT_SCRIPT)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            log = log_path.read_text() if log_path.exists() else ""
            return proc, log

    def test_valid_snapshot_succeeds(self):
        snap_hex = make_snapshot_bytes().hex()
        mock_bao = textwrap.dedent(
            f"""\
            #!/bin/sh
            set -eu
            token_state=absent
            if [ "${{BAO_TOKEN:-}}" = "s.mock-token" ]; then
              token_state=expected
            elif [ -n "${{BAO_TOKEN:-}}" ]; then
              token_state=unexpected
            fi
            printf 'ARGS:%s\\nTOKEN_STATE:%s\\n' "$*" "${{token_state}}" >> "${{MOCK_LOG}}"
            if [ "$1" = "write" ]; then
              printf 's.mock-token'
              exit 0
            fi
            if [ "$1" = "operator" ]; then
              python3 -c 'import sys; open(sys.argv[1], "wb").write(bytes.fromhex(sys.argv[2]))' "$5" "{snap_hex}"
              exit 0
            fi
            exit 99
            """
        )
        proc, log = self.run_snapshot(mock_bao)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Verified OpenBao Raft snapshot", proc.stdout)
        self.assertIn("role=openbao-raft-backup", log)
        self.assertIn("jwt=@", log)
        self.assertNotIn("test-jwt", log)
        self.assertIn("TOKEN_STATE:absent", log)
        self.assertIn("TOKEN_STATE:expected", log)
        self.assertNotIn("TOKEN_STATE:unexpected", log)

    def test_missing_or_empty_jwt_fails(self):
        mock_bao = "#!/bin/sh\nexit 0\n"
        for content in (None, ""):
            with self.subTest(content=content):
                proc, log = self.run_snapshot(mock_bao, jwt_content=content)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("token missing or empty", proc.stderr)
                self.assertEqual(log, "")

    def test_empty_login_token_fails(self):
        mock_bao = textwrap.dedent(
            """\
            #!/bin/sh
            if [ "$1" = "write" ]; then
              exit 0
            fi
            echo "should not snapshot" >&2
            exit 99
            """
        )
        proc, _ = self.run_snapshot(mock_bao)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("empty token", proc.stderr)

    def test_corrupt_gzip_snapshot_fails(self):
        mock_bao = textwrap.dedent(
            """\
            #!/bin/sh
            set -eu
            if [ "$1" = "write" ]; then
              printf 's.mock-token'
              exit 0
            fi
            printf 'not-a-gzip-stream' > "$5"
            """
        )
        proc, _ = self.run_snapshot(mock_bao)
        self.assertNotEqual(proc.returncode, 0)

    def test_missing_required_tar_member_fails(self):
        snap_hex = make_snapshot_bytes(members=("meta.json", "SHA256SUMS")).hex()
        mock_bao = textwrap.dedent(
            f"""\
            #!/bin/sh
            set -eu
            if [ "$1" = "write" ]; then
              printf 's.mock-token'
              exit 0
            fi
            python3 -c 'import sys; open(sys.argv[1], "wb").write(bytes.fromhex(sys.argv[2]))' "$5" "{snap_hex}"
            """
        )
        proc, _ = self.run_snapshot(mock_bao)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("missing required member: state.bin", proc.stderr)


class UploadScriptTest(unittest.TestCase):
    def run_upload(
        self,
        *,
        archive_bytes: bytes | None = None,
        retention: str = "2",
        existing_objects: list[str] | None = None,
        fail_copyto: bool = False,
        fail_lsf: bool = False,
        omit_uploaded_in_lsf: bool = False,
        duplicate_lsf: bool = False,
        fixed_timestamp: str = "20261230T002500Z",
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            bucket_dir = root / "bucket"
            bucket_dir.mkdir()
            for obj in existing_objects or []:
                (bucket_dir / obj).write_bytes(b"old")

            deleted_log = root / "deleted.log"
            uploaded_log = root / "uploaded.log"

            write_executable(
                bin_dir / "date",
                f"#!/bin/sh\nprintf '%s\\n' '{fixed_timestamp}'\n",
            )
            write_executable(
                bin_dir / "rclone",
                textwrap.dedent(
                    f"""\
                    #!/bin/sh
                    set -eu
                    cmd="$1"
                    shift
                    case "$cmd" in
                      copyto)
                        if [ "{int(fail_copyto)}" = "1" ]; then
                          echo "simulated copyto failure" >&2
                          exit 1
                        fi
                        [ "$1" = --immutable ] || exit 98
                        src="$2"
                        dst="$3"
                        name="${{dst##*/}}"
                        cp "$src" "{bucket_dir}/${{name}}"
                        printf '%s\\n' "$name" >> "{uploaded_log}"
                        ;;
                      lsf)
                        if [ "{int(fail_lsf)}" = "1" ]; then
                          echo "simulated lsf failure" >&2
                          exit 1
                        fi
                        for f in "{bucket_dir}"/*; do
                          [ -f "$f" ] || continue
                          base="$(basename "$f")"
                          if [ "{int(omit_uploaded_in_lsf)}" = "1" ] && [ "$base" = "openbao-raft-{fixed_timestamp}.snap" ]; then
                            continue
                          fi
                          printf '%s\\n' "$base"
                          [ "{int(duplicate_lsf)}" = "0" ] || printf '%s\\n' "$base"
                        done
                        ;;
                      deletefile)
                        target="$1"
                        name="${{target##*/}}"
                        rm -f "{bucket_dir}/${{name}}"
                        printf '%s\\n' "$name" >> "{deleted_log}"
                        ;;
                      *)
                        echo "unexpected rclone subcommand: $cmd" >&2
                        exit 99
                        ;;
                    esac
                    """
                ),
            )

            archive_path = root / "openbao-raft.snap"
            if archive_bytes is not None:
                archive_path.write_bytes(archive_bytes)

            env = {
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "BACKUP_BUCKET": "openbao-raft-backups",
                "BACKUP_ARCHIVE": str(archive_path),
                "RETENTION_COUNT": retention,
            }
            proc = subprocess.run(
                ["/bin/sh", str(UPLOAD_SCRIPT)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            uploaded = uploaded_log.read_text().splitlines() if uploaded_log.exists() else []
            deleted = deleted_log.read_text().splitlines() if deleted_log.exists() else []
            remaining = sorted(p.name for p in bucket_dir.iterdir())
            return proc, uploaded, deleted, remaining

    def test_upload_and_prune_keeps_newest_and_ignores_other_files(self):
        existing = [
            "openbao-raft-20261227T002500Z.snap",
            "openbao-raft-20261228T002500Z.snap",
            "openbao-raft-20261229T002500Z.snap",
            "unrelated-notes.txt",
            "openbao-raft-manual.snap",
        ]
        proc, uploaded, deleted, remaining = self.run_upload(
            archive_bytes=make_snapshot_bytes(),
            retention="2",
            existing_objects=existing,
            fixed_timestamp="20261230T002500Z",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(uploaded, ["openbao-raft-20261230T002500Z.snap"])
        self.assertEqual(
            deleted,
            [
                "openbao-raft-20261228T002500Z.snap",
                "openbao-raft-20261227T002500Z.snap",
            ],
        )
        self.assertEqual(
            remaining,
            sorted(
                [
                    "openbao-raft-20261229T002500Z.snap",
                    "openbao-raft-20261230T002500Z.snap",
                    "unrelated-notes.txt",
                    "openbao-raft-manual.snap",
                ]
            ),
        )

    def test_counts_duplicate_listing_entries_once(self):
        existing = [
            "openbao-raft-20261227T002500Z.snap",
            "openbao-raft-20261228T002500Z.snap",
            "openbao-raft-20261229T002500Z.snap",
        ]
        proc, _, deleted, _ = self.run_upload(
            archive_bytes=make_snapshot_bytes(),
            retention="3",
            existing_objects=existing,
            duplicate_lsf=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(deleted, ["openbao-raft-20261227T002500Z.snap"])

    def test_newer_backup_in_listing_skips_prune(self):
        existing = [
            "openbao-raft-20261231T002500Z.snap",
            "openbao-raft-20261229T002500Z.snap",
        ]
        proc, uploaded, deleted, remaining = self.run_upload(
            archive_bytes=make_snapshot_bytes(),
            retention="1",
            existing_objects=existing,
            fixed_timestamp="20261230T002500Z",
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("skipping prune", proc.stderr)
        self.assertEqual(uploaded, ["openbao-raft-20261230T002500Z.snap"])
        self.assertEqual(deleted, [])
        self.assertEqual(
            remaining,
            sorted([*existing, "openbao-raft-20261230T002500Z.snap"]),
        )

    def test_upload_failure_never_prunes(self):
        existing = [
            "openbao-raft-20261227T002500Z.snap",
            "openbao-raft-20261228T002500Z.snap",
            "openbao-raft-20261229T002500Z.snap",
        ]
        proc, uploaded, deleted, remaining = self.run_upload(
            archive_bytes=make_snapshot_bytes(),
            retention="1",
            existing_objects=existing,
            fail_copyto=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(uploaded, [])
        self.assertEqual(deleted, [])
        self.assertEqual(remaining, sorted(existing))

    def test_listing_failure_never_prunes(self):
        existing = [
            "openbao-raft-20261227T002500Z.snap",
            "openbao-raft-20261228T002500Z.snap",
        ]
        proc, uploaded, deleted, remaining = self.run_upload(
            archive_bytes=make_snapshot_bytes(),
            retention="1",
            existing_objects=existing,
            fail_lsf=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(uploaded, ["openbao-raft-20261230T002500Z.snap"])
        self.assertEqual(deleted, [])
        self.assertEqual(
            remaining,
            sorted([*existing, "openbao-raft-20261230T002500Z.snap"]),
        )

    def test_missing_uploaded_object_in_listing_skips_prune(self):
        existing = [
            "openbao-raft-20261227T002500Z.snap",
            "openbao-raft-20261228T002500Z.snap",
        ]
        proc, _, deleted, remaining = self.run_upload(
            archive_bytes=make_snapshot_bytes(),
            retention="1",
            existing_objects=existing,
            omit_uploaded_in_lsf=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("skipping prune", proc.stderr)
        self.assertEqual(deleted, [])
        self.assertEqual(
            remaining,
            sorted([*existing, "openbao-raft-20261230T002500Z.snap"]),
        )

    def test_rejects_missing_empty_or_corrupt_archive(self):
        for payload in (None, b"", b"corrupt-data"):
            with self.subTest(payload=payload):
                proc, uploaded, deleted, _ = self.run_upload(archive_bytes=payload)
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(uploaded, [])
                self.assertEqual(deleted, [])

    def test_rejects_invalid_retention_counts(self):
        for bad in ("", "0", "00", "08", "-1", "thirty"):
            with self.subTest(retention=bad):
                proc, uploaded, deleted, _ = self.run_upload(
                    archive_bytes=make_snapshot_bytes(),
                    retention=bad,
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("RETENTION_COUNT", proc.stderr)
                self.assertEqual(uploaded, [])
                self.assertEqual(deleted, [])


class BackupScheduleTest(unittest.TestCase):
    def test_upload_window_precedes_garage_index_backup(self):
        def daily_seconds(cron):
            minute, hour, *days = cron.split()
            self.assertEqual(days, ["*", "*", "*"])
            return (int(hour) * 60 + int(minute)) * 60

        job = repo.manifest(BACKUP_DIR / "cron-job.yaml", "CronJob")["spec"]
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
        self.assertLess(deadline, daily_seconds(backup["cron"]))


class OpenBaoHoldTest(unittest.TestCase):
    def test_openbao_backup_held_separately_from_openbao(self):
        apps = hold.applications()
        self.assertIn("openbao-backup", apps)
        deps = {dep["name"] for dep in apps["openbao-backup"].get("dependsOn", [])}
        self.assertEqual(deps, {"external-secrets", "prometheus-operator-crds"})
        # OpenBao itself must remain releasable before external-secrets.
        openbao_deps = {dep["name"] for dep in apps["openbao"].get("dependsOn", [])}
        self.assertNotIn("external-secrets", openbao_deps)


if __name__ == "__main__":
    unittest.main()
