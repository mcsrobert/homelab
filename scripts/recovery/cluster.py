import json
import shlex
import subprocess
import sys
from urllib.parse import urlsplit


class Cluster:
    def __init__(self, *, report=False):
        try:
            context = subprocess.check_output(
                ["kubectl", "config", "current-context"], text=True
            ).strip()
            if not context:
                raise SystemExit("No current Kubernetes context")
            self.command = ["kubectl", "--context", context]
            server = urlsplit(subprocess.check_output(
                [*self.command, "config", "view", "--minify", "-o",
                 "jsonpath={.clusters[0].cluster.server}"], text=True
            ).strip())
        except (ValueError, subprocess.CalledProcessError):
            raise SystemExit("Cannot resolve Kubernetes context or API server")
        if not server.hostname or server.username is not None:
            raise SystemExit("Unexpected API server address")
        print(f"Context: {context} ({server.scheme}://{server.netloc})",
              file=sys.stdout if report else sys.stderr)

    def get(self, *args):
        data = subprocess.check_output([*self.command, "get", *args, "-o", "json"])
        return json.loads(data.strip() or b"null")

    def review(self, manifest):
        print(
            "After review only:",
            shlex.join([*self.command, "create", "-f", "reviewed.json"]),
            file=sys.stderr,
        )
        print(json.dumps(manifest, indent=2))
