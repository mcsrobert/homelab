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
SKIP_LABEL = "renovate/skip-soak"
RECORDED = "Soaking since "
MAIN = "refs/remotes/origin/main"
MAX_LABEL_PAGES = 10

WORKLOAD_KINDS = frozenset(
    {"Cluster", "CronJob", "DaemonSet", "Deployment", "HelmRelease", "Job", "Pod", "StatefulSet"}
)
REPO_SEGMENT = r"[a-z0-9]+(?:[._-]+[a-z0-9]+)*"
TAG_RE = r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}"
DIGEST_RE = r"sha256:[0-9a-f]{64}"
OCI_TAG_VALUE_RE = re.compile(rf"^{TAG_RE}$")
TAG_VALUE_RE = re.compile(rf"^(?:{TAG_RE}(?:@{DIGEST_RE})?|{DIGEST_RE})$")
DIGEST_VALUE_RE = re.compile(rf"^{DIGEST_RE}$")
YAML_NON_STRING_KEYWORD_RE = re.compile(
    r"^(?:~|null|true|false|yes|no|on|off|y|n|[+-]?\.(?:inf|nan))$",
    re.IGNORECASE,
)
YAML_NUMERIC_SCALAR_RE = re.compile(
    r"^[+-]?(?:0x[+-]?[0-9a-fA-F]+|0o[+-]?[0-7]+|0b[+-]?[01]+"
    r"|[0-9]+(?:\.[0-9]*)?(?:[eE][+-]?[0-9]+)?"
    r"|\.[0-9]+(?:[eE][+-]?[0-9]+)?)$",
    re.IGNORECASE,
)
YAML_EXTRA_LINE_BREAKS = ("\r", "\u0085", "\u2028", "\u2029")
DOC_MARKER_RE = re.compile(r"^(?:---|\.\.\.)(?:[ ]+#.*|[ ]*)$")
KIND_RE = re.compile(r"^kind:[ ]+([A-Za-z][A-Za-z0-9]*)[ ]*(?:#.*)?$")
KEY_LINE_RE = re.compile(
    r"^(?P<indent>[ ]*)(?P<dash>-[ ]+)?(?P<key>[A-Za-z0-9_.-]+):[ ]+(?P<value>.+)$"
)
STRUCTURAL_KEY_RE = re.compile(
    r"^(?P<key>[A-Za-z0-9_.-]+):[ ]*(?:&[A-Za-z0-9_.-]+[ ]*)?(?:#.*)?$"
)
MAPPING_ENTRY_RE = re.compile(r"^(?P<key>[A-Za-z0-9_.-]+):(?:[ ]+(?P<value>.*))?$")
BLOCK_SCALAR_RE = re.compile(r"^[|>][+-]?[0-9]?[+-]?(?:[ ]+#.*|[ ]*)$")

PULL_REQUESTS = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    owner { login __typename }
    pullRequests(states: OPEN, baseRefName: "main", first: 100) {
      pageInfo { hasNextPage }
      nodes {
        number
        headRefName
        headRefOid
        labels(first: 100) { nodes { name } }
        commits(last: 1) {
          nodes { commit { status { context(name: "soak") { state description } } } }
        }
      }
    }
  }
}
"""

LABEL_EVENTS = """
query($owner: String!, $name: String!, $number: Int!, $before: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      headRefOid
      timelineItems(
        itemTypes: [LABELED_EVENT, UNLABELED_EVENT]
        last: 100
        before: $before
      ) {
        pageInfo {
          hasPreviousPage
          startCursor
        }
        nodes {
          __typename
          ... on LabeledEvent {
            createdAt
            actor { login __typename }
            label { name }
          }
          ... on UnlabeledEvent {
            actor { login __typename }
            label { name }
          }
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


class HeadChanged(Exception):
    pass


def unquote_yaml_scalar(raw):
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        inner = raw[1:-1]
        if raw[0] in inner or "\\" in inner:
            return None
        return inner
    return raw


def unquote_yaml_string_scalar(raw):
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        inner = raw[1:-1]
        if raw[0] in inner or "\\" in inner:
            return None
        return inner
    if YAML_NON_STRING_KEYWORD_RE.match(raw) or YAML_NUMERIC_SCALAR_RE.match(raw.replace("_", "")):
        return None
    return raw


def own_repo_pattern(owner):
    return rf"ghcr\.io/{re.escape(owner.lower())}/{REPO_SEGMENT}(?:/{REPO_SEGMENT})*"


def is_allowed_manifest_path(path):
    parts = path.split("/")
    return (
        len(parts) >= 2
        and parts[0] == "kubernetes"
        and path.endswith((".yaml", ".yml"))
        and all(part not in ("", ".", "..") for part in parts)
    )


def decode_text_lines(data):
    if b"\x00" in data or b"\r" in data:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if any(ch in text for ch in YAML_EXTRA_LINE_BREAKS):
        return None
    return text.splitlines(keepends=True)


def yaml_document_bounds(lines, index):
    start = 0
    for i in range(index - 1, -1, -1):
        if DOC_MARKER_RE.match(lines[i]):
            start = i + 1
            break
    end = len(lines)
    for i in range(index + 1, len(lines)):
        if DOC_MARKER_RE.match(lines[i]):
            end = i
            break
    return start, end


def yaml_document_kind(lines, doc_start, doc_end):
    kinds = [
        match.group(1)
        for i in range(doc_start, doc_end)
        if (match := KIND_RE.match(lines[i]))
    ]
    return kinds[0] if len(kinds) == 1 else None


def yaml_ancestors(lines, doc_start, index, key_col, is_seq_first, seq_indent=None):
    """Return enclosing (line, col, key) mapping ancestors to col 0, or None if invalid.

    Rejects block scalars, inline values, flow collections and tabs so text inside
    embedded scripts or configs cannot pose as manifest fields.
    """
    ancestors = []
    cur_col = key_col
    seq_col = seq_indent if is_seq_first else None

    for i in range(index - 1, doc_start - 1, -1):
        line = lines[i]
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("\t"):
            return None
        indent = len(line) - len(stripped)

        if seq_col is not None:
            if indent > seq_col:
                continue
            if indent == seq_col:
                if stripped == "-" or stripped.startswith("- "):
                    continue
                match = STRUCTURAL_KEY_RE.match(stripped)
                if not match:
                    return None
                ancestors.append((i, indent, match.group("key")))
                cur_col, seq_col = indent, None
                if cur_col == 0:
                    break
                continue
            cur_col, seq_col = seq_col, None

        if indent >= cur_col:
            continue
        if stripped == "-":
            seq_col = indent
            continue
        if stripped.startswith("- "):
            rest = stripped[2:].lstrip(" ")
            entry_col = indent + len(stripped) - len(rest)
            if entry_col == cur_col:
                entry = MAPPING_ENTRY_RE.match(rest)
                if not entry or BLOCK_SCALAR_RE.match((entry.group("value") or "").strip()):
                    return None
                seq_col = indent
                continue
            if entry_col < cur_col:
                match = STRUCTURAL_KEY_RE.match(rest)
                if not match:
                    return None
                ancestors.append((i, entry_col, match.group("key")))
                cur_col, seq_col = entry_col, indent
                continue
            return None

        match = STRUCTURAL_KEY_RE.match(stripped)
        if not match:
            return None
        ancestors.append((i, indent, match.group("key")))
        cur_col = indent
        if cur_col == 0:
            break

    if not ancestors or ancestors[-1][1] != 0:
        return None
    return ancestors


def yaml_mapping_siblings(lines, doc_start, doc_end, index, key_col, is_seq_first):
    """Return (key, raw_value) pairs for sibling keys in the same YAML mapping block."""
    siblings = []
    if not is_seq_first:
        for i in range(index - 1, doc_start - 1, -1):
            line = lines[i]
            stripped = line.lstrip(" ")
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("\t"):
                return None
            indent = len(line) - len(stripped)
            if indent > key_col:
                continue
            if indent < key_col:
                if stripped.startswith("- "):
                    rest = stripped[2:].lstrip(" ")
                    if indent + len(stripped) - len(rest) == key_col:
                        entry = MAPPING_ENTRY_RE.match(rest)
                        if not entry:
                            return None
                        siblings.append((entry.group("key"), entry.group("value") or ""))
                break
            if stripped == "-" or stripped.startswith("- "):
                return None
            entry = MAPPING_ENTRY_RE.match(stripped)
            if not entry:
                return None
            siblings.append((entry.group("key"), entry.group("value") or ""))

    for i in range(index + 1, doc_end):
        line = lines[i]
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("\t"):
            return None
        indent = len(line) - len(stripped)
        if indent > key_col:
            continue
        if indent < key_col:
            break
        if stripped == "-" or stripped.startswith("- "):
            return None
        entry = MAPPING_ENTRY_RE.match(stripped)
        if not entry:
            return None
        siblings.append((entry.group("key"), entry.group("value") or ""))

    return siblings


def is_own_repo_line_update(base_lines, head_lines, index, owner):
    """Return whether a single changed line is exclusively an own-repo tag/digest update."""
    old_match = KEY_LINE_RE.match(base_lines[index])
    new_match = KEY_LINE_RE.match(head_lines[index])
    if not old_match or not new_match:
        return False
    if (
        old_match.group("indent") != new_match.group("indent")
        or old_match.group("dash") != new_match.group("dash")
        or old_match.group("key") != new_match.group("key")
    ):
        return False

    old_value = unquote_yaml_string_scalar(old_match.group("value"))
    new_value = unquote_yaml_string_scalar(new_match.group("value"))
    if old_value is None or new_value is None:
        return False

    doc_start, doc_end = yaml_document_bounds(base_lines, index)
    kind = yaml_document_kind(base_lines, doc_start, doc_end)
    if not kind:
        return False

    indent = len(old_match.group("indent"))
    dash = old_match.group("dash") or ""
    key_col = indent + len(dash)
    ancestors = yaml_ancestors(
        base_lines, doc_start, index, key_col, bool(dash), seq_indent=indent
    )
    if not ancestors or ancestors[-1][2] != "spec":
        return False

    key = old_match.group("key")
    repo_pat = own_repo_pattern(owner)

    if key in ("image", "imageName", "reference"):
        if kind not in WORKLOAD_KINDS:
            return False
        image_re = re.compile(
            rf"^(?P<repo>{repo_pat})(?::{TAG_RE}(?:@(?P<tag_digest>{DIGEST_RE}))?|@(?P<bare_digest>{DIGEST_RE}))$"
        )
        old_image = image_re.match(old_value)
        new_image = image_re.match(new_value)
        if not (old_image and new_image and old_image.group("repo") == new_image.group("repo")):
            return False
        old_has_digest = bool(old_image.group("tag_digest") or old_image.group("bare_digest"))
        new_has_digest = bool(new_image.group("tag_digest") or new_image.group("bare_digest"))
        return not (old_has_digest and not new_has_digest)

    if key in ("tag", "digest"):
        if kind == "OCIRepository":
            validator = OCI_TAG_VALUE_RE if key == "tag" else DIGEST_VALUE_RE
            if not (validator.match(old_value) and validator.match(new_value)):
                return False
            if [name for _, _, name in ancestors] != ["ref", "spec"]:
                return False
            ref_index, ref_col, _ = ancestors[0]
            siblings = yaml_mapping_siblings(
                base_lines, doc_start, doc_end, ref_index, ref_col, False
            )
            if siblings is None:
                return False
            urls = [val for sibling_key, val in siblings if sibling_key == "url"]
            if len(urls) != 1:
                return False
            url = unquote_yaml_scalar(urls[0])
            return bool(url and re.match(rf"^oci://{repo_pat}$", url))

        if kind in WORKLOAD_KINDS:
            validator = TAG_VALUE_RE if key == "tag" else DIGEST_VALUE_RE
            if not (validator.match(old_value) and validator.match(new_value)):
                return False
            if key == "tag":
                old_has_digest = "@sha256:" in old_value or old_value.startswith("sha256:")
                new_has_digest = "@sha256:" in new_value or new_value.startswith("sha256:")
                if old_has_digest and not new_has_digest:
                    return False
            siblings = yaml_mapping_siblings(
                base_lines, doc_start, doc_end, index, key_col, bool(dash)
            )
            if siblings is None or any(sibling_key == "registry" for sibling_key, _ in siblings):
                return False
            repos = [val for sibling_key, val in siblings if sibling_key == "repository"]
            if len(repos) != 1:
                return False
            repo = unquote_yaml_scalar(repos[0])
            return bool(repo and re.match(rf"^{repo_pat}$", repo))

    return False


def is_own_repo_tree_diff(base, head, git, owner):
    """Return whether every change from base to head is an own-repo image/chart tag or digest bump."""
    entries = git.diff_raw(base, head)
    if not entries:
        return False

    for old_mode, new_mode, old_oid, new_oid, status, path in entries:
        if old_mode != "100644" or new_mode != "100644" or status != "M":
            return False
        if not is_allowed_manifest_path(path):
            return False
        base_lines = decode_text_lines(git.blob(old_oid))
        head_lines = decode_text_lines(git.blob(new_oid))
        if base_lines is None or head_lines is None or len(base_lines) != len(head_lines):
            return False
        changed = [
            i for i, (old, new) in enumerate(zip(base_lines, head_lines)) if old != new
        ]
        if not changed:
            return False
        base_plain = [line.rstrip("\n") for line in base_lines]
        head_plain = [line.rstrip("\n") for line in head_lines]
        for i in changed:
            if base_lines[i].endswith("\n") != head_lines[i].endswith("\n"):
                return False
            if not is_own_repo_line_update(base_plain, head_plain, i, owner):
                return False
    return True


def is_own_repo_update(sha, git, owner):
    """Return whether sha is an own-repo tag/digest bump both against its base and current main."""
    if not owner:
        return False
    bases = git.merge_bases(sha)
    if len(bases) != 1:
        return False
    base = bases[0]
    if not is_own_repo_tree_diff(base, sha, git, owner):
        return False
    merged_tree = git.merge_tree(base, MAIN, sha)
    if merged_tree is None:
        return False
    return is_own_repo_tree_diff(MAIN, merged_tree, git, owner)


def latest_skip_label_event(number, sha, github):
    """Return the latest labeled/unlabeled event for SKIP_LABEL, or None if not found."""
    cursor = None
    for _ in range(MAX_LABEL_PAGES):
        page = github.label_events(number, before=cursor)
        if page["headRefOid"] != sha:
            raise HeadChanged()
        timeline = page["timelineItems"]
        for node in reversed(timeline["nodes"]):
            if node and (node.get("label") or {}).get("name") == SKIP_LABEL:
                return node
        page_info = timeline["pageInfo"]
        if not page_info["hasPreviousPage"]:
            return None
        cursor = page_info.get("startCursor")
        if not cursor:
            return None
    return None


def skip_soak_allowed(pr, github, git, owner, now):
    """Verify who applied SKIP_LABEL and restrict skips by actor and diff."""
    number, sha = pr["number"], pr["headRefOid"]
    try:
        event = latest_skip_label_event(number, sha, github)
    except (RuntimeError, ValueError) as error:
        print(f"::warning::#{number}: ignoring {SKIP_LABEL}: {error}")
        return False

    if not event:
        print(f"#{number}: ignoring {SKIP_LABEL}: label event not found")
        return False
    if event.get("__typename") != "LabeledEvent":
        print(f"#{number}: ignoring {SKIP_LABEL}: label was removed")
        return False

    actor = event.get("actor") or {}
    login, actor_type = actor.get("login"), actor.get("__typename")
    if not login:
        print(f"#{number}: ignoring {SKIP_LABEL}: missing actor")
        return False
    if not owner:
        print(f"#{number}: ignoring {SKIP_LABEL}: unknown repository owner")
        return False

    if actor_type == "User" and login.lower() == owner.lower():
        label_time_raw = event.get("createdAt")
        if not label_time_raw:
            print(f"#{number}: ignoring {SKIP_LABEL}: missing label timestamp")
            return False
        try:
            label_time = parse_time(label_time_raw)
            history = github.history(number)
            if history["headRefOid"] != sha:
                raise HeadChanged()
            git.fetch(heads(history))
            if not same_branch_update(sha, sha, git):
                print(
                    f"#{number}: ignoring {SKIP_LABEL}: cannot verify when current changes were pushed"
                )
                return False
            start = owner_soak_start(history, git, now)
        except HeadChanged:
            raise
        except (RuntimeError, ValueError) as error:
            print(f"::warning::#{number}: ignoring {SKIP_LABEL}: {error}")
            return False
        if label_time <= start:
            print(
                f"#{number}: ignoring {SKIP_LABEL}: PR changes were not strictly older than label"
            )
            return False
        return True

    if actor_type == "Bot":
        try:
            git.fetch([sha])
            allowed = is_own_repo_update(sha, git, owner)
        except (RuntimeError, ValueError) as error:
            print(f"::warning::#{number}: ignoring {SKIP_LABEL}: {error}")
            return False
        if not allowed:
            print(f"#{number}: ignoring {SKIP_LABEL}: bot-applied label on non-own-repo change")
        return allowed

    print(f"#{number}: ignoring {SKIP_LABEL}: applied by untrusted actor {login}")
    return False


def parse_time(text):
    return datetime.fromisoformat(text)


def format_time(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def changes(diff):
    """Return the changed lines in a diff, without the ones that do not affect the update."""
    result = []
    file, blob, in_header = None, None, True
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            file, in_header = line, True
        elif line.startswith("@@ "):
            in_header = False
        elif in_header:
            if line.startswith(("old mode ", "new mode ", "new file ", "deleted file ")):
                result.append((file, line))
            elif line.startswith("index "):
                blob = line.split()[1].partition("..")[2]
            elif line.startswith("Binary files "):
                result.append((file, blob))
        # A k3s update touches this comment in every new manifest on main.
        # A backslash marks a missing newline at the end of a file.
        elif line[:1] in ("+", "-", "\\") and not (
            line[1:].startswith("# yaml-language-server:")
            and not any(ch in line[1:].rstrip("\r") for ch in YAML_EXTRA_LINE_BREAKS)
        ):
            result.append((file, line))
    return result


def same_update(old, new, git):
    """Return whether new equals the exact tree delta of old replayed onto new's merge base."""
    old_bases, new_bases = git.merge_bases(old), git.merge_bases(new)
    if len(old_bases) != 1 or len(new_bases) != 1:
        return False
    merged_tree = git.merge_tree(old_bases[0], new_bases[0], old)
    if merged_tree is None:
        return False
    return merged_tree == git.tree(new)


def same_branch_update(sha, target, git):
    """Return whether sha and every commit in it replay the exact same tree delta as target."""
    if not same_update(sha, target, git):
        return False
    return all(same_update(commit, sha, git) for commit, _ in git.commits(sha))


def owner_soak_start(history, git, now):
    """Return when the current exact tree update of a PR was first pushed."""
    start = now
    head = history["headRefOid"]
    if not same_branch_update(head, head, git):
        return start
    for sha, pushed in pushes(history, git):
        if not same_branch_update(sha, head, git):
            break
        start = pushed
    return start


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


def exemption(pr, github, git, owner, now):
    """Return the status of a PR that does not need to soak, or None."""
    if not pr["headRefName"].startswith("renovate/"):
        return "success", "No soak needed"
    if any(label["name"] == SKIP_LABEL for label in pr["labels"]["nodes"]):
        if skip_soak_allowed(pr, github, git, owner, now):
            return "success", "Soak skipped"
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

    def run_bytes(self, *args):
        result = subprocess.run(["git", "-C", self.path, *args], capture_output=True)
        if result.returncode:
            raise RuntimeError(f"git {args[0]}: {result.stderr.decode(errors='replace').strip()}")
        return result.stdout

    def run(self, *args):
        return self.run_bytes(*args).decode(errors="surrogateescape")

    def fetch(self, shas):
        # GitHub still serves commits that a force push replaced. Fetch main as well, because
        # commits it is missing here would count as changes of the PR.
        options = "--quiet", "--no-tags", "--no-write-fetch-head"
        self.run("fetch", *options, "origin", f"+refs/heads/main:{MAIN}", *shas)

    def commits(self, sha):
        """Return (sha, time) for each commit that is not on main, oldest first."""
        options = "--no-show-signature", "--reverse", "--topo-order", "--format=%H %cI"
        output = self.run("log", *options, f"{MAIN}..{sha}")
        lines = [line.split() for line in output.splitlines()]
        return [(commit, parse_time(time)) for commit, time in lines]

    def diff(self, sha):
        options = "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-relative"
        return self.run("diff", *options, "--full-index", "--unified=0", f"{MAIN}...{sha}", "--")

    def merge_bases(self, sha):
        return self.run("merge-base", "--all", MAIN, sha).splitlines()

    def tree(self, sha):
        return self.run("rev-parse", f"{sha}^{{tree}}").strip()

    def merge_tree(self, merge_base, target, source):
        result = subprocess.run(
            [
                "git",
                "-C",
                self.path,
                "merge-tree",
                "--write-tree",
                "--no-messages",
                f"--merge-base={merge_base}",
                target,
                source,
            ],
            capture_output=True,
        )
        if result.returncode == 0:
            return result.stdout.decode(errors="surrogateescape").strip()
        if result.returncode == 1:
            return None
        raise RuntimeError(f"git merge-tree: {result.stderr.decode(errors='replace').strip()}")

    def diff_raw(self, base, sha):
        options = (
            "--raw",
            "--full-index",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--no-relative",
            "-z",
        )
        raw = self.run_bytes("diff", *options, base, sha, "--")
        if not raw:
            return []
        parts = raw.split(b"\x00")
        if parts[-1] != b"":
            raise RuntimeError("git diff: unexpected NUL termination")
        parts.pop()
        if len(parts) % 2:
            raise RuntimeError("git diff: unexpected raw entry")
        entries = []
        for header, path in zip(parts[0::2], parts[1::2]):
            fields = header.decode("ascii").split()
            if len(fields) != 5 or not fields[0].startswith(":"):
                raise RuntimeError("git diff: unexpected raw header")
            old_mode = fields[0][1:]
            new_mode, old_oid, new_oid, status = fields[1:]
            entries.append((old_mode, new_mode, old_oid, new_oid, status, path.decode("utf-8")))
        return entries

    def blob(self, oid):
        return self.run_bytes("cat-file", "blob", oid)


class GitHub:
    """Reads and writes through gh, which fills in {owner} and {repo}."""

    def __init__(self):
        self._owner = None

    def repo_owner(self):
        return self._owner

    def api(self, *args):
        result = subprocess.run(["gh", "api", *args], capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or f"gh exited with {result.returncode}")
        return json.loads(result.stdout)

    def graphql(self, query, **variables):
        fields = [
            f"-f{key}={value}" if isinstance(value, str) else f"-F{key}={value}"
            for key, value in variables.items()
            if value is not None
        ]
        data = self.api(
            "graphql", "-Fowner={owner}", "-Fname={repo}", *fields, "-f", f"query={query}"
        )
        if data.get("errors"):
            raise RuntimeError(f"graphql: {data['errors']}")
        repository = (data.get("data") or {}).get("repository")
        if not repository:
            raise RuntimeError("graphql: repository not found")
        return repository

    def pull_requests(self):
        repository = self.graphql(PULL_REQUESTS)
        owner = repository.get("owner") or {}
        if owner.get("__typename") == "User":
            self._owner = owner.get("login")
        return repository["pullRequests"]

    def history(self, number):
        pr = self.graphql(PUSHES, number=number).get("pullRequest")
        if not pr:
            raise RuntimeError("pull request not found")
        return pr

    def label_events(self, number, before=None):
        pr = self.graphql(LABEL_EVENTS, number=number, before=before).get("pullRequest")
        if not pr:
            raise RuntimeError("pull request not found")
        return pr

    def set_status(self, sha, state, description):
        self.api(
            f"repos/{{owner}}/{{repo}}/statuses/{sha}",
            *("-f", f"state={state}", "-f", "context=soak", "-f", f"description={description}"),
        )


def run(github, git, now, only=None, dry_run=False, owner=None):
    """Update the soak statuses and return whether all of them succeeded."""
    listing = github.pull_requests()
    repo_owner = owner or github.repo_owner()
    ok = True
    if listing["pageInfo"]["hasNextPage"]:
        print("::error::More open PRs than one query returns")
        ok = False
    for pr in listing["nodes"]:
        number, sha, old = pr["number"], pr["headRefOid"], current_status(pr)
        if only not in (None, number) or (old[0] == "success" and not dry_run):
            continue
        try:
            new = exemption(pr, github, git, repo_owner, now)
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
        except HeadChanged:
            print(f"#{number}: skipped, a new commit was pushed")
        except (RuntimeError, ValueError) as error:
            print(f"::error::#{number}: {error}")
            ok = False
    return ok


def main():
    parser = argparse.ArgumentParser(description="Set the soak status of open pull requests")
    parser.add_argument("--pr", type=int, help="only this PR")
    parser.add_argument(
        "--owner",
        help="repository owner allowed to skip soak (defaults to the GitHub repository owner)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="recalculate every start and compare it with the current status",
    )
    args = parser.parse_args()
    only = args.pr or int(os.environ.get("PR_NUMBER") or 0) or None
    sys.exit(
        not run(GitHub(), Git(), datetime.now(timezone.utc), only, args.dry_run, owner=args.owner)
    )


if __name__ == "__main__":
    main()
