import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

backup, expected, volume, size, *options = sys.argv[1:]
if options not in ([], ["inspect"]):
    raise SystemExit("Unexpected extraction mode")

if Path.cwd() != Path("/work") or not re.fullmatch("backup-[a-z0-9-]+", backup):
    raise SystemExit("Expected a backup ID and scratch working directory")
url = f"vfs:///store?backup={backup}&volume={volume}"
info = json.loads(subprocess.check_output(["longhorn", "backup", "inspect", url]))
if (
    info["Name"] != backup
    or info["VolumeName"] != volume
    or info["VolumeSize"] != size
    or info.get("VolumeBackingImageName")
):
    raise SystemExit("Unexpected backup metadata")
if info["SnapshotCreated"] != expected:
    raise SystemExit("Staged snapshot changed")
datetime.strptime(info["SnapshotCreated"], "%Y-%m-%dT%H:%M:%SZ")
generation = json.dumps({"volume": volume, "backup": backup, "snapshot": info["SnapshotCreated"]})
print(generation, flush=True)
subprocess.run(
    [
        "longhorn",
        "backup",
        "restore-to-file",
        "--output-format",
        "raw",
        "--output-file",
        "meta.raw",
        url,
    ],
    check=True,
)
if Path("meta.raw").stat().st_size != int(size):
    raise SystemExit("Unexpected image size")
repair = subprocess.run(["/usr/sbin/e2fsck", "-p", "meta.raw"])
if repair.returncode != 1:
    repair.check_returncode()
subprocess.run(["/usr/sbin/e2fsck", "-fn", "meta.raw"], check=True)
if options:
    import shutil

    with Path("meta.raw").open("rb") as source, Path("/out/volume.raw").open("xb") as output:
        shutil.copyfileobj(source, output)
    Path("/out/generation.json").write_text(generation)
    sys.exit()

dest = Path("/out/meta")
dest.mkdir()
result = subprocess.run(
    ["/usr/sbin/debugfs", "-R", "rdump / /out/meta", "meta.raw"],
    stderr=subprocess.PIPE,
    check=True,
)
for line in result.stderr.decode().splitlines():
    if not line.startswith(
        ("debugfs ", "rdump: Operation not permitted while changing ownership of ")
    ):
        raise SystemExit(line)
for name in ("db.sqlite", "node_key"):
    path = dest / name
    if path.is_symlink() or not path.is_file() or not path.stat().st_size:
        raise SystemExit(f"Invalid restored file: {name}")
Path("/out/generation.json").write_text(generation)
