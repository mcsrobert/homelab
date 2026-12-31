import argparse
from pathlib import Path
import re
import sys

import yaml

import repo


def patches(allow, apps):
    unknown = set(allow) - apps.keys()
    if unknown:
        raise SystemExit(f"Unknown Kustomizations: {sorted(unknown)}")
    for name in allow:
        spec = apps[name]
        if spec.get("suspend"):
            raise SystemExit(f"Already suspended in Git: {name}")
        missing = {dep["name"] for dep in (spec.get("dependsOn") or [])} - set(allow)
        if missing:
            raise SystemExit(f"{name} also requires {sorted(missing)}")
    target = {"group": "kustomize.toolkit.fluxcd.io", "kind": "Kustomization"}
    result = [{"target": target, "patch": "- op: add\n  path: /spec/suspend\n  value: true\n"}]
    if allow:
        names = "|".join(re.escape(name) for name in sorted(set(allow)))
        result.append({
            "target": {**target, "name": f"^({names})$"},
            "patch": "- op: replace\n  path: /spec/suspend\n  value: false\n",
        })
    return result


def applications():
    apps = {}
    paths = []
    for index in sorted(repo.APPS.glob("*/kustomization.yaml")):
        for entry in yaml.safe_load(index.read_text())["resources"]:
            if Path(entry).name == "ks.yaml":
                paths.append(index.parent / entry)
    for path in paths:
        for obj in yaml.safe_load_all(path.read_text()):
            if not obj or obj.get("kind") != "Kustomization":
                continue
            if not obj["apiVersion"].startswith("kustomize.toolkit.fluxcd.io/"):
                raise SystemExit(f"Unexpected Kustomization in {path}")
            name = obj["metadata"]["name"]
            if name in apps:
                raise SystemExit(f"Ambiguous Kustomization: {name}")
            apps[name] = obj["spec"]
    return apps


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("allow", nargs="*", help="Cumulative list of Kustomizations to release")
    args = parser.parse_args(argv)
    print("Replacement only. Append to cluster-apps spec.patches in a reviewed PR.", file=sys.stderr)
    class Dumper(yaml.SafeDumper):
        pass

    Dumper.add_representer(str, lambda dumper, value: dumper.represent_scalar(
        "tag:yaml.org,2002:str", value, style="|" if "\n" in value else None
    ))
    print(yaml.dump(patches(args.allow, applications()), Dumper=Dumper, sort_keys=False), end="")
