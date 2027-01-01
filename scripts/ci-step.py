#!/usr/bin/env -S uv run --script
# /// script
# dependencies = ["pyyaml==6.0.5"]
# ///
"""Run one step of a PR check as its workflow defines it, without GitHub."""

import argparse
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.request

import yaml

ROOT = Path(__file__).resolve().parent.parent
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "homelab-check"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

# Runs the npm release of the image that the workflow starts.
DOCKER = """
docker() {
  while [[ $1 != renovate/renovate:* ]]; do shift; done
  local version=${1#*:}
  npx --yes --package "renovate@${version%@*}" "${@:2}"
}
"""


def git(*args):
    # A split index would write to the real Git directory.
    command = ["git", "-c", "core.splitIndex=false", *args]
    return subprocess.run(command, cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True).stdout.removesuffix("\n")


def snapshot(tmp):
    """Commit the working tree, untracked files included, outside the repository."""
    index, objects = git(
        "rev-parse", "--path-format=absolute", "--git-path", "index", "--git-path", "objects"
    ).split("\n")
    # Git rereads files as new as the index, so keep its mtime.
    shutil.copy2(index, tmp / "index")
    (tmp / "objects").mkdir()
    os.environ.update(
        GIT_INDEX_FILE=str(tmp / "index"),
        GIT_OBJECT_DIRECTORY=str(tmp / "objects"),
        GIT_ALTERNATE_OBJECT_DIRECTORIES=objects,
    )
    git("add", "--all")
    # CI also checks this subject.
    return git(
        "-c", "user.name=check", "-c", "user.email=check@localhost",
        "commit-tree", "-p", "HEAD", "-m", "chore(check): working tree", git("write-tree"),
    )


class Workflow:
    def __init__(self, name, head, everything):
        self.data = yaml.safe_load((ROOT / f".github/workflows/{name}.yaml").read_text())
        self.head = head
        self.base = git("merge-base", "origin/main", "HEAD")
        self.diff_base = EMPTY_TREE if everything else self.base

    def step(self, name):
        for job in self.data["jobs"].values():
            for step in job.get("steps", []):
                if step.get("name") == name:
                    unsupported = (
                        self.data.keys() & {"defaults"}
                        | job.keys() - {"if", "name", "needs", "permissions", "runs-on", "steps", "timeout-minutes"}
                        | step.keys() - {"env", "id", "name", "run", "timeout-minutes", "uses", "with"}
                    )
                    if unsupported:
                        sys.exit(f"scripts/ci-step.py ignores {sorted(unsupported)}, which the step {name!r} uses.")
                    return job, step
        sys.exit(f"The workflow has no step named {name!r}; update its check task in mise.toml.")

    def filter(self, name):
        """Changed files that match a dorny/paths-filter filter."""
        steps = self.data["jobs"]["changes"]["steps"]
        filters = yaml.safe_load(next(s for s in steps if s.get("id") == "filter")["with"]["filters"])
        files, rules = set(), list(filters[name])
        while rules:
            rule = rules.pop()
            if isinstance(rule, list):
                rules += rule
                continue
            status, glob = next(iter(rule.items())) if isinstance(rule, dict) else ("", rule)
            if not re.fullmatch(r"[\w./*-]+", glob):
                sys.exit(f"scripts/ci-step.py cannot match the glob {glob!r} of the filter {name!r} as CI does.")
            letters = "".join(word[0].upper() for word in status.split("|") if word)
            files.update(filter(None, git(
                "diff", "--no-renames", "--name-only", "-z", f"--diff-filter={letters}",
                self.diff_base, self.head, "--", f":(glob){glob}",
            ).split("\0")))
        return files

    def output(self, name):
        """An output of the changes job."""
        expression = self.data["jobs"]["changes"]["outputs"][name]
        match = re.fullmatch(r"\$\{\{\s*steps\.filter\.outputs\.(\w+)\s*\}\}", expression)
        if not match:
            sys.exit(f"scripts/ci-step.py does not evaluate the output {name!r}: {expression}")
        name = match[1]
        # CI lints every file when a linter's config changes. List the files instead,
        # because a glob would also match ignored ones, such as ansible/.ansible.
        if name.endswith("_config"):
            return "false"
        linter = name.removesuffix("_files")
        if f"{linter}_config" in self.data["jobs"]["changes"]["outputs"] and self.filter(f"{linter}_config"):
            self.diff_base = EMPTY_TREE
        files = self.filter(linter)
        return shlex.join(sorted(files)) if name.endswith("_files") else str(bool(files)).lower()

    def lookup(self, name):
        if name[0] == "'":
            return name.strip("'")
        if name.startswith("needs.changes.outputs."):
            return self.output(name.rpartition(".")[2])
        return {
            "github.event.pull_request.base.sha": self.base,
            "github.event.pull_request.head.sha": self.head,
            "github.token": os.environ.get("GH_TOKEN", ""),
            "runner.temp": os.environ["RUNNER_TEMP"],
        }[name]

    def evaluate(self, expression):
        for alternative in expression.split("||"):
            for term in alternative.split("&&"):
                left, equals, right = (part.strip() for part in term.partition("=="))
                value = self.lookup(left)
                if equals:
                    value = value == self.lookup(right)
                if not value:
                    break
            if value:
                break
        return value

    def expand(self, mapping):
        return {
            key: re.sub(r"\$\{\{(.*?)\}\}", lambda m: str(self.evaluate(m[1])), str(value))
            for key, value in (mapping or {}).items()
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unaffected", action="store_true", help="only exit 0 if CI would skip the step")
    parser.add_argument("workflow")
    parser.add_argument("step")
    args = parser.parse_args()

    # mise run adds the tools themselves too, and a shim slows each of the many yq calls down.
    os.environ["PATH"] = ":".join(p for p in os.environ["PATH"].split(":") if not p.endswith("/mise/shims"))
    CACHE.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["RUNNER_TEMP"] = tmp
        Path(tmp, "kubeconform-cache").symlink_to(CACHE)
        original = dict(os.environ)
        workflow = Workflow(args.workflow, snapshot(Path(tmp)), os.environ.get("CHECK_ALL") == "true")
        job, step = workflow.step(args.step)
        # Evaluate this on a normal run too, because mise ignores an error in skip_if.
        affected = workflow.evaluate(job.get("if", "'true'").removeprefix("${{").removesuffix("}}").strip())
        if args.unaffected:
            return 1 if affected else 0

        env = workflow.expand(step.get("env"))
        # An empty token makes zizmor fail, no token makes it run offline.
        env = {key: value for key, value in env.items() if value}
        cwd = ROOT
        if "run" in step:
            # Only steps that inspect the PR see the snapshot. Tests create repositories of their own.
            env = {**(os.environ if re.search(r"\bgit\b", step["run"]) else original), **env}
            command = ["bash", "-ec", DOCKER + step["run"]]
            # The workflow-level variables are the versions of the PyPI packages that CI installs.
            for name, version in workflow.data.get("env", {}).items():
                package = name.removesuffix("_VERSION").lower()
                command = ["uv", "run", "--no-project", "--with", f"{package}=={version}", *command]
        else:
            inputs = workflow.expand(step["with"])
            action, _, sha = step["uses"].partition("@")
            env = {**original, **env}
            if action == "ansible/ansible-lint":
                command, cwd = ["ansible-lint"], ROOT / inputs["working_directory"]
            elif action == "DavidAnson/markdownlint-cli2-action":
                # The action trims its space separator away, so in CI several files become
                # one glob that matches nothing. Newlines are its default. A colon marks a literal path.
                files = shlex.split(inputs["globs"])
                if any("\n" in file for file in files):
                    sys.exit("markdownlint cannot check a file with a newline in its name.")
                env |= {"INPUT_GLOBS": "\n".join(f":{file}" for file in files), "INPUT_FIX": "false"}
                # The action's own bundle contains its markdownlint version.
                url = f"https://raw.githubusercontent.com/{action}/{sha}/dist/index.mjs"
                command = ["node", urllib.request.urlretrieve(url, Path(tmp, "markdownlint.mjs"))[0]]
            else:
                sys.exit(f"Cannot run {action} locally; add it to scripts/ci-step.py.")
        return subprocess.run(command, cwd=cwd, env=env).returncode


if __name__ == "__main__":
    sys.exit(main())
