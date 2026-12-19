import json
from pathlib import Path
import subprocess
import sys
import tempfile


def fixture():
    import gzip
    import hashlib
    import os

    Path("src").mkdir()
    Path("src/node_key").write_text("example")
    Path("src/db.sqlite").write_text("database")
    subprocess.run(
        ["/usr/sbin/mke2fs", "-q", "-t", "ext4", "-d", "src", "image", "1G"], check=True
    )
    p = "/store/backupstore/volumes/09/2e/garage-meta/"
    os.makedirs(p + "backups")
    json.dump(dict(Name="garage-meta", Size="1073741824"), open(p + "volume.cfg", "w"))
    blocks = []
    with open("image", "rb") as f:
        for i in range(512):
            b = f.read(2097152)
            if b == bytes(len(b)):
                continue
            h = hashlib.sha512(b).hexdigest()[:64]
            d = p + "blocks/" + h[:2] + "/" + h[2:4] + "/"
            os.makedirs(d, exist_ok=True)
            gzip.open(d + h + ".blk", "wb").write(b)
            blocks.append(dict(Offset=i * 2097152, BlockChecksum=h))
    name = "backup-1234567890abcdef"
    json.dump(
        dict(
            Name=name,
            VolumeName="garage-meta",
            Size="1073741824",
            SnapshotCreatedAt="2026-12-18T00:37:55Z",
            CreatedTime="2026-12-18T00:38:00Z",
            CompressionMethod="gzip",
            Blocks=blocks,
        ),
        open(p + "backups/backup_" + name + ".cfg", "w"),
    )


if __name__ == "__main__":
    if len(sys.argv) > 1:
        fixture()
        subprocess.run(
            ["python3", "-c", Path("/extract.py").read_text(), *sys.argv[1:]],
            check=True,
        )
        for name in ("node_key", "db.sqlite"):
            assert (Path("src") / name).read_bytes() == (
                Path("/out/meta") / name
            ).read_bytes()
        assert (
            json.loads(Path("/out/generation.json").read_text())["backup"]
            == sys.argv[1]
        )
    else:
        import runpy

        backup = "backup-1234567890abcdef"
        task = runpy.run_path("mise-tasks/recovery/longhorn")
        garage = {**task["repo"].garage(), "volume": "garage-meta", "size": 2**30}
        job = task["offsite"](
            {"server": "fixture", "path": "/volume1/longhorn"},
            garage,
            backup,
            "2026-12-18T00:37:55Z",
        )["items"][-1]
        pod = job["spec"]["template"]["spec"]
        container = pod["containers"][0]
        ids = pod["securityContext"]
        with tempfile.TemporaryDirectory() as d:
            script = Path(d) / "extract.py"
            script.write_text(container["command"][2])
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--user",
                    f"{ids['runAsUser']}:{ids['runAsGroup']}",
                    "--read-only",
                    "--cap-drop",
                    "ALL",
                    "--tmpfs",
                    "/work:mode=1777,size=3g",
                    "--tmpfs",
                    "/store:mode=1777",
                    "--tmpfs",
                    "/out:mode=1777",
                    "-w",
                    "/work",
                    "-v",
                    f"{script}:/extract.py:ro",
                    "-v",
                    f"{Path(__file__).resolve()}:/test.py:ro",
                    "--entrypoint",
                    "python3",
                    container["image"],
                    "/test.py",
                    *container["command"][3:],
                ],
                check=True,
            )
