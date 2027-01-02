#!/usr/bin/env python3
"""Set the soak status of open pull requests.

A Renovate PR soaks from the push that last changed its update. A rebase or a
merge of main keeps the start.
"""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
import subprocess
import sys
from zoneinfo import ZoneInfo

SOAK_DAYS = 6
TIME_ZONE = ZoneInfo("Europe/Amsterdam")
# Trusted because a ruleset lets only Renovate and admins push to renovate/ branches here.
OWN_IMAGE_PREFIX = "renovate/own-image/"
RECORDED = "Soaking since "
MAIN = "refs/remotes/origin/main"
VERSION = re.compile(r"(?<![\w.])v?\d+(\.\d+)+([-+][\w.+-]+)?(@sha256:[0-9a-f]{64})?")

PULL_REQUESTS = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, baseRefName: "main", first: 100) {
      pageInfo { hasNextPage }
      nodes {
        number
        headRefName
        headRefOid
        isCrossRepository
        commits(last: 1) {
          nodes { commit { status { context(name: "soak") { state description } } } }
        }
      }
    }
  }
}
"""

# Queried per PR: GitHub silently drops the newest events when one query spans many PRs.
PUSHES = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      createdAt
      headRefOid
      timelineItems(itemTypes: [HEAD_REF_FORCE_PUSHED_EVENT], last: 100) {
        pageInfo { hasPreviousPage }
        nodes {
          ... on HeadRefForcePushedEvent {
            createdAt
            beforeCommit { oid }
            afterCommit { oid }
          }
        }
      }
    }
  }
}
"""


class IncompleteHistory(ValueError):
    pass


def parse_time(text):
    return datetime.fromisoformat(text)


def format_time(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def changes(diff):
    """Return the changed lines in a diff, without the ones that do not affect the update."""
    result = []
    file, blob, in_header, removed = None, None, True, []
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            file, in_header = line, True
        elif line.startswith("@@ "):
            in_header, removed = False, []
        elif in_header:
            if line.startswith(("old mode ", "new mode ", "new file ", "deleted file ")):
                result.append((file, line))
            elif line.startswith("index "):
                blob = line.split()[1].partition("..")[2]
            elif line.startswith("Binary files "):
                result.append((file, blob))
        # A k3s update touches this comment in every new manifest on main.
        # A backslash marks a missing newline at the end of a file.
        elif line[:1] in ("+", "-", "\\") and not line[1:].startswith("# yaml-language-server:"):
            if line[0] == "-":
                removed.append(len(result))
            elif line[0] == "+" and removed:
                # Ignore the version this line replaces. A smaller update on main changes it.
                index = removed.pop(0)
                old = VERSION.sub("", result[index][1])
                if old[1:] == VERSION.sub("", line[1:]):
                    result[index] = (file, old)
            result.append((file, line))
    return result


def branch_changes(sha, git):
    """Return the changes of a branch, or None when its commits do not all have the same.

    They do after a merge of main. Otherwise nothing tells when the last changes were pushed.
    """
    result = changes(git.diff(sha))
    if all(changes(git.diff(commit)) == result for commit, _ in git.commits(sha)):
        return result
    return None


def heads(history):
    """Return every known head of a PR."""
    commits = [{"oid": history["headRefOid"]}]
    for event in history["timelineItems"]["nodes"]:
        commits += [event["beforeCommit"], event["afterCommit"]]
    return list(dict.fromkeys(commit["oid"] for commit in commits if commit))


def pushes(history, git):
    """Yield (sha, time) for each known push of a PR, newest first.

    Normal pushes leave no event, so this includes the head that a force push replaced.
    """
    timeline = history["timelineItems"]
    events = timeline["nodes"]
    created = parse_time(history["createdAt"])

    if events:
        newest = events[-1]["afterCommit"]
        commits = [commit for commit, _ in git.commits(history["headRefOid"])]
        if not newest or newest["oid"] not in commits:
            raise IncompleteHistory("the newest force push is not part of the PR")
    for index in reversed(range(len(events))):
        event = events[index]
        known = [event["afterCommit"]]
        if index and event["beforeCommit"] != events[index - 1]["afterCommit"]:
            known.append(event["beforeCommit"])
        for head in known:
            if not head:
                return
            yield head["oid"], parse_time(event["createdAt"])

    if timeline["pageInfo"]["hasPreviousPage"]:
        return
    original = events[0]["beforeCommit"] if events else {"oid": history["headRefOid"]}
    if original:
        # Later commits may be newer than the PR, but the first one was there when it opened.
        commits = git.commits(original["oid"])
        if commits and commits[0][1] > created:
            raise IncompleteHistory("the first commit is newer than the PR")
        yield original["oid"], created


def soak_start(history, git, now):
    """Return when the current changes of a PR were first pushed."""
    start = now
    current = branch_changes(history["headRefOid"], git)
    if current is None:
        return start
    for sha, pushed in pushes(history, git):
        if branch_changes(sha, git) != current:
            break
        start = pushed
    return start


def current_status(pr):
    status = pr["commits"]["nodes"][0]["commit"]["status"]
    context = (status or {}).get("context") or {}
    return context.get("state", "").lower(), context.get("description") or ""


def recorded_start(status):
    state, description = status
    if state == "pending" and description.startswith(RECORDED):
        return parse_time(description.removeprefix(RECORDED))
    return None


def is_renovate(pr):
    return pr["headRefName"].startswith("renovate/") and not pr["isCrossRepository"]


def exemption(pr):
    """Return the status of a PR that does not need to soak, or None."""
    if not is_renovate(pr):
        return "success", "No soak needed"
    if pr["headRefName"].startswith(OWN_IMAGE_PREFIX):
        return "success", "No soak needed for own images"
    return None


def in_merge_window(now):
    local = now.astimezone(TIME_ZONE)
    return local.isoweekday() <= 5 and 9 <= local.hour < 18


def soak_status(start, now):
    if in_merge_window(now) and now >= start + timedelta(days=SOAK_DAYS):
        return "success", f"Soaked for {SOAK_DAYS} days"
    return "pending", RECORDED + format_time(start)


class Git:
    """Compares pushes locally. Comparing them through the API would take a request per push."""

    def __init__(self, path="."):
        self.path = path

    def run(self, *args):
        result = subprocess.run(["git", "-C", self.path, *args], capture_output=True)
        if result.returncode:
            raise RuntimeError(f"git {args[0]}: {result.stderr.decode(errors='replace').strip()}")
        return result.stdout.decode(errors="surrogateescape")

    def fetch(self, shas):
        # GitHub still serves commits that a force push replaced. Fetch main as well, because
        # commits it is missing here would count as changes of the PR.
        options = "--quiet", "--no-tags", "--no-write-fetch-head"
        self.run("fetch", *options, "origin", f"+refs/heads/main:{MAIN}", *shas)

    def renovate_heads(self):
        output = self.run("ls-remote", "origin", "refs/heads/renovate/*")
        return {line.split()[0] for line in output.splitlines()}

    def commits(self, sha):
        """Return (sha, time) for each commit that is not on main, oldest first."""
        options = "--no-show-signature", "--reverse", "--topo-order", "--format=%H %cI"
        output = self.run("log", *options, f"{MAIN}..{sha}")
        lines = [line.split() for line in output.splitlines()]
        return [(commit, parse_time(time)) for commit, time in lines]

    def diff(self, sha):
        options = "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-relative"
        return self.run("diff", *options, "--full-index", "--unified=0", f"{MAIN}...{sha}", "--")


class GitHub:
    """Reads and writes through gh, which fills in {owner} and {repo}."""

    def api(self, *args):
        result = subprocess.run(["gh", "api", *args], capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or f"gh exited with {result.returncode}")
        return json.loads(result.stdout)

    def graphql(self, query, **variables):
        fields = [f"-F{key}={value}" for key, value in variables.items()]
        data = self.api(
            "graphql", "-Fowner={owner}", "-Fname={repo}", *fields, "-f", f"query={query}"
        )
        return data["data"]["repository"]

    def pull_requests(self):
        return self.graphql(PULL_REQUESTS)["pullRequests"]

    def history(self, number):
        return self.graphql(PUSHES, number=number)["pullRequest"]

    def set_status(self, sha, state, description):
        self.api(
            f"repos/{{owner}}/{{repo}}/statuses/{sha}",
            *("-f", f"state={state}", "-f", "context=soak", "-f", f"description={description}"),
        )


def run(github, git, now, only=None, dry_run=False):
    """Update the soak statuses and return whether all of them succeeded."""
    listing = github.pull_requests()
    renovate_heads = git.renovate_heads()
    ok = True
    if listing["pageInfo"]["hasNextPage"]:
        print("::error::More open PRs than one query returns")
        ok = False
    for pr in listing["nodes"]:
        number, sha, old = pr["number"], pr["headRefOid"], current_status(pr)
        if only not in (None, number) or (old[0] == "success" and not dry_run):
            continue
        if not is_renovate(pr) and sha in renovate_heads:
            # PRs with the same head share its status, so this one could end the soak.
            print(f"#{number}: skipped, a Renovate branch has the same commit")
            continue
        try:
            new = exemption(pr)
            if not new:
                start = None if dry_run else recorded_start(old)
                if not start:
                    history = github.history(number)
                    if history["headRefOid"] != sha:
                        # The new push has its own run. Its soak does not apply to this commit.
                        print(f"#{number}: skipped, a new commit was pushed")
                        continue
                    git.fetch(heads(history))
                    start = soak_start(history, git, now)
                new = soak_status(start, now)
            if dry_run:
                print(f"#{number}: {old[1] or 'no status'} -> {new[1]}")
            elif new != old:
                github.set_status(sha, *new)
                print(f"#{number}: {new[0]}, {new[1]}")
        except (RuntimeError, ValueError) as error:
            print(f"::error::#{number}: {error}")
            ok = False
    return ok


def main():
    parser = argparse.ArgumentParser(description="Set the soak status of open pull requests")
    parser.add_argument("--pr", type=int, help="only this PR")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="recalculate every start and compare it with the current status",
    )
    args = parser.parse_args()
    only = args.pr or int(os.environ.get("PR_NUMBER") or 0) or None
    sys.exit(not run(GitHub(), Git(), datetime.now(timezone.utc), only, args.dry_run))


if __name__ == "__main__":
    main()
