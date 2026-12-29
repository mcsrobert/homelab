from datetime import datetime, timedelta
from pathlib import Path
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

import soak

BEFORE = "2026-11-30T10:00:00Z"
OPENED = "2026-12-01T10:00:00Z"
FIRST = "2026-12-02T10:00:00Z"
SECOND = "2026-12-03T10:00:00Z"
NOW = datetime.fromisoformat("2026-12-04T10:00:00Z")

APP = "image: {}\nport: 80\n"
SCHEMA = "# yaml-language-server: $schema=https://example.com/{}/job.json\nkind: Job\n"
ENVIRONMENT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def history(head, *events, original=None, truncated=False, replaced=None):
    """Build the push history of a PR from (sha, time) force pushes.

    replaced maps a force push to the head it replaced, if normal pushes came before it.
    """
    before = [original, *(after for after, _ in events)]
    if replaced:
        before = [replaced.get(after, old) for old, (after, _) in zip(before, events)]
    return {
        "createdAt": OPENED,
        "headRefOid": head,
        "timelineItems": {
            "pageInfo": {"hasPreviousPage": truncated},
            "nodes": [
                {
                    "createdAt": time,
                    "beforeCommit": {"oid": old} if old else None,
                    "afterCommit": {"oid": after} if after else None,
                }
                for old, (after, time) in zip(before, events)
            ],
        },
    }


class Repository(soak.Git):
    """A git repository where main can move while a PR is open."""

    def __init__(self, path):
        super().__init__(path)
        self.run("init", "--quiet", "--initial-branch=main")
        self.main = None
        self.update_main(dict.fromkeys(("app.yaml", "copy.yaml"), APP.format("1.0.0")))

    def commit(self, files, on, date=BEFORE):
        """Write files, or delete the ones that are None, and return the new commit."""
        if on:
            self.run("checkout", "--quiet", "--detach", on)
        for name, content in files.items():
            path = Path(self.path, name)
            if content is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content if isinstance(content, bytes) else content.encode())
        self.run("add", "--all")
        return self.finish(date, "commit", "--quiet", "--allow-empty", "--message=test")

    def merge_main(self, on, date=SECOND):
        self.run("checkout", "--quiet", "--detach", on)
        return self.finish(date, "merge", "--quiet", "--no-ff", "--message=merge", self.main)

    def finish(self, date, *command):
        with mock.patch.dict(os.environ, GIT_COMMITTER_DATE=date, GIT_AUTHOR_DATE=date):
            self.run(*command)
        return self.run("rev-parse", "HEAD").strip()

    def update_main(self, files):
        self.main = self.commit(files, self.main)
        self.run("update-ref", soak.MAIN, self.main)
        self.run("update-ref", "refs/heads/main", self.main)

    def update(self, version="1.0.1", date=BEFORE):
        """Return a Renovate commit on the current main."""
        return self.commit({"app.yaml": APP.format(version)}, self.main, date)


class RepositoryTest(unittest.TestCase):
    def setUp(self):
        environment = mock.patch.dict(os.environ, ENVIRONMENT)
        environment.start()
        self.addCleanup(environment.stop)
        self.repo = Repository(self.directory())

    def directory(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return directory.name


class SoakStartTest(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.original = self.repo.update()

    def start(self, head, *pushes, **kwargs):
        kwargs.setdefault("original", self.original)
        start = soak.soak_start(history(head, *pushes, **kwargs), self.repo, NOW)
        return soak.format_time(start)

    def assert_restarts(self, head):
        self.assertEqual(self.start(head), soak.format_time(NOW))

    def rebase(self, version="1.0.1"):
        """Return the same kind of update on a newer main."""
        self.repo.update_main({"other.yaml": f"after: {self.repo.main}\n"})
        return self.repo.update(version)

    def test_new_pr_starts_when_opened(self):
        self.assertEqual(self.start(self.original), OPENED)

    def test_rebase_keeps_start(self):
        self.repo.update_main({"app.yaml": "# moves the lines\n" + APP.format("1.0.0")})
        content = "# moves the lines\n" + APP.format("1.0.1")
        rebased = self.repo.commit({"app.yaml": content}, self.repo.main)
        self.assertEqual(self.start(rebased, (rebased, FIRST)), OPENED)

    def test_merge_of_main_keeps_start(self):
        self.repo.update_main({"other.yaml": "new: true\n"})
        self.assertEqual(self.start(self.repo.merge_main(self.original)), OPENED)

    def test_merge_of_main_after_force_push_keeps_start(self):
        changed = self.rebase("2.0.0")
        self.repo.update_main({"new.yaml": "new: true\n"})
        merge = self.repo.merge_main(changed)
        self.assertEqual(self.start(merge, (changed, FIRST)), FIRST)

    def test_new_manifest_with_schema_comment_keeps_start(self):
        self.repo.update_main({"job.yaml": SCHEMA.format("v1.0.0")})
        files = {"app.yaml": APP.format("1.0.1"), "job.yaml": SCHEMA.format("v1.0.1")}
        rebased = self.repo.commit(files, self.repo.main)
        self.assertEqual(self.start(rebased, (rebased, FIRST)), OPENED)

    def test_schema_comment_with_yaml_line_break_restarts(self):
        for name, sep in (("CR", "\r"), ("NEL", "\u0085"), ("LS", "\u2028"), ("PS", "\u2029")):
            with self.subTest(name):
                smuggled = f"# yaml-language-server: $schema=v1{sep}metadata: {{evil: true}}\n" + APP.format("1.0.1")
                pushed = self.repo.commit({"app.yaml": smuggled}, self.repo.main)
                self.assertEqual(self.start(pushed, (pushed, FIRST)), FIRST)

    def test_changed_update_starts_at_its_push(self):
        changed, rebased = self.rebase("2.0.0"), self.rebase("2.0.0")
        self.assertEqual(self.start(rebased, (changed, FIRST), (rebased, SECOND)), FIRST)

    def test_restored_update_starts_at_its_last_push(self):
        changed, restored = self.rebase("2.0.0"), self.rebase()
        self.assertEqual(self.start(restored, (changed, FIRST), (restored, SECOND)), SECOND)

    def test_other_changes_restart(self):
        update = {"app.yaml": APP.format("1.0.1")}
        for name, files in {
            "deleted line": {"app.yaml": "image: 1.0.1\n"},
            "deleted file": {"app.yaml": None},
            "same change in another file": {"copy.yaml": APP.format("1.0.1")},
            "renamed file": {**update, "copy.yaml": None, "moved.yaml": APP.format("1.0.0")},
            "extra empty file": {**update, "empty.yaml": ""},
            "extra binary file": {**update, "image.png": b"\0\1"},
            "line that looks like a header": {"app.yaml": APP.format("1.0.1") + "++ b/app.yaml\n"},
        }.items():
            with self.subTest(name):
                changed = self.repo.commit(files, self.repo.main)
                self.assertEqual(self.start(changed, (changed, FIRST)), FIRST)

    def test_file_mode_is_a_change(self):
        self.repo.run("checkout", "--quiet", "--detach", self.original)
        self.repo.run("update-index", "--chmod=+x", "app.yaml")
        changed = self.repo.finish(BEFORE, "commit", "--quiet", "--amend", "--no-edit")
        self.assertEqual(self.start(changed, (changed, FIRST)), FIRST)

    def test_binary_files_are_compared_by_content(self):
        old = self.repo.commit({"image.png": b"\0\xff"}, self.repo.main)
        for content, expected in {
            b"\0\xff": OPENED,
            b"\0\xfe": FIRST,
            b"\0\xff\n": FIRST,
            b"\0\xff\n# yaml-language-server: ": FIRST,
        }.items():
            with self.subTest(content):
                new = self.repo.commit({"image.png": content}, self.repo.main, FIRST)
                self.assertEqual(self.start(new, (new, FIRST), original=old), expected)

    def test_missing_final_newline_is_a_change(self):
        self.repo.update_main({"version": "1.0.0\n"})
        old = self.repo.commit({"version": "1.0.1\n"}, self.repo.main)
        new = self.repo.commit({"version": "1.0.1"}, self.repo.main)
        self.assertEqual(self.start(new, (new, FIRST), original=old), FIRST)

    def test_relative_diffs_in_the_git_config_are_ignored(self):
        self.repo.run("config", "diff.relative", "true")
        changed = self.rebase("2.0.0")
        directory = Path(self.repo.path, "directory")
        directory.mkdir()
        self.repo.path = str(directory)
        self.assertEqual(self.start(changed, (changed, FIRST)), FIRST)

    def test_extra_commit_restarts(self):
        extra = self.repo.commit({"app.yaml": APP.format("2.0.0")}, self.original)
        self.assert_restarts(extra)
        self.assert_restarts(self.repo.commit({"app.yaml": APP.format("1.0.1")}, extra))

    def test_change_in_a_merge_restarts(self):
        self.repo.update_main({"other.yaml": "new: true\n"})
        self.repo.merge_main(self.original)
        Path(self.repo.path, "app.yaml").write_text(APP.format("2.0.0"))
        self.repo.run("add", "--all")
        self.assert_restarts(self.repo.finish(SECOND, "commit", "--quiet", "--amend", "--no-edit"))

    def test_extra_commit_between_force_pushes_is_a_change(self):
        first = self.rebase()
        extra = self.repo.commit({"app.yaml": APP.format("2.0.0")}, first)
        second = self.rebase()
        for replaced in extra, None:
            with self.subTest(replaced):
                pushes = (first, FIRST), (second, SECOND)
                self.assertEqual(self.start(second, *pushes, replaced={second: replaced}), SECOND)

    def test_merge_of_main_between_force_pushes_keeps_start(self):
        first = self.rebase()
        self.repo.update_main({"new.yaml": "new: true\n"})
        merge, second = self.repo.merge_main(first), self.rebase()
        pushes = (first, FIRST), (second, SECOND)
        replaced = {first: self.original, second: merge}
        self.assertEqual(self.start(second, *pushes, replaced=replaced), OPENED)

    def test_squashed_extra_commit_starts_at_the_squash(self):
        extra = self.repo.commit({"app.yaml": APP.format("2.0.0")}, self.original)
        squashed = self.repo.update("2.0.0")
        self.assertEqual(self.start(squashed, (squashed, FIRST), original=extra), FIRST)

    def test_unknown_older_pushes_are_not_credited(self):
        rebased = self.rebase()
        self.assertEqual(self.start(rebased, (rebased, FIRST), original=None), FIRST)
        self.assertEqual(self.start(rebased, (rebased, FIRST), truncated=True), FIRST)
        self.assertEqual(self.start(rebased, (None, FIRST), (rebased, SECOND)), SECOND)

    def test_missing_newest_push_is_an_error(self):
        changed, rebased = self.rebase("2.0.0"), self.rebase("2.0.0")
        for newest in changed, None:
            with self.subTest(newest), self.assertRaises(soak.IncompleteHistory):
                self.start(rebased, (newest, FIRST))

    def test_missing_all_pushes_is_an_error(self):
        with self.assertRaises(soak.IncompleteHistory):
            self.start(self.repo.update(date=SECOND))


class FetchTest(RepositoryTest):
    def test_fetches_replaced_pushes_and_the_current_main(self):
        # GitHub allows this too.
        self.repo.run("config", "uploadpack.allowAnySHA1InWant", "true")
        clone = soak.Git(self.directory())
        clone.run("clone", "--quiet", f"file://{self.repo.path}", ".")
        original = self.repo.update()
        self.repo.update_main({"other.yaml": "new: true\n"})
        rebased = self.repo.update()
        pushes = history(rebased, (rebased, FIRST), original=original)
        self.assertEqual(soak.heads(pushes), [rebased, original])
        clone.fetch(soak.heads(pushes))
        self.assertEqual(soak.format_time(soak.soak_start(pushes, clone, NOW)), OPENED)

    def test_unknown_commit_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, "git diff: "):
            soak.soak_start(history("0" * 40), self.repo, NOW)


class SoakStatusTest(unittest.TestCase):
    def state(self, start, now):
        return soak.soak_status(soak.parse_time(start), soak.parse_time(now))[0]

    def test_soaks_for_six_days(self):
        self.assertEqual(self.state("2026-12-03T12:00:00Z", "2026-12-09T11:59:59Z"), "pending")
        self.assertEqual(self.state("2026-12-03T12:00:00Z", "2026-12-09T12:00:00Z"), "success")

    def test_merge_window_follows_local_time(self):
        for now, expected in {
            "2026-12-09T07:59:59Z": "pending",  # 08:59 in winter
            "2026-12-09T08:00:00Z": "success",
            "2026-12-09T16:59:59Z": "success",
            "2026-12-09T17:00:00Z": "pending",
            "2026-12-12T12:00:00Z": "pending",  # Saturday
            "2026-07-08T06:59:59Z": "pending",  # 08:59 in summer
            "2026-07-08T07:00:00Z": "success",
            "2026-07-08T16:00:00Z": "pending",
        }.items():
            with self.subTest(now):
                self.assertEqual(self.state("2026-01-01T00:00:00Z", now), expected)

    def test_recorded_start_round_trips(self):
        status = soak.soak_status(NOW, NOW)
        self.assertEqual(status, ("pending", "Soaking since 2026-12-04T10:00:00Z"))
        self.assertEqual(soak.recorded_start(status), NOW)
        self.assertIsNone(soak.recorded_start(("", "")))


class FakeGit:
    """Every commit is a PR of its own with the same changes."""

    def fetch(self, shas):
        pass

    def commits(self, sha):
        return [(sha, soak.parse_time(BEFORE))]

    def diff(self, sha):
        return ""

    def merge_bases(self, sha):
        return ["base"]

    def tree(self, sha):
        return "tree"

    def merge_tree(self, merge_base, target, source):
        return "tree"

    def diff_raw(self, base, sha):
        return []

    def blob(self, oid):
        return b""


def label_event(event_type, label, login=None, actor_type="User", created_at=FIRST):
    actor = {"login": login, "__typename": actor_type} if login is not None else None
    event = {"__typename": event_type, "actor": actor, "label": {"name": label}}
    if event_type == "LabeledEvent" and created_at is not None:
        event["createdAt"] = created_at
    return event


class FakeGitHub:
    def __init__(self, *prs, more=False, owner="mcsrobert", label_pages=None, histories_by_pr=None):
        self.prs, self.more, self.owner = prs, more, owner
        self.heads = {pr["number"]: pr["headRefOid"] for pr in prs}
        self.label_pages = label_pages or {}
        self.histories_by_pr = histories_by_pr or {}
        self.histories, self.written = 0, []

    def repo_owner(self):
        return self.owner

    def pull_requests(self):
        return {"pageInfo": {"hasNextPage": self.more}, "nodes": self.prs}

    def history(self, number):
        self.histories += 1
        if number == 13:
            raise RuntimeError("HTTP 502")
        if number in self.histories_by_pr:
            return self.histories_by_pr[number]
        return history(self.heads[number])

    def label_events(self, number, before=None):
        pages = self.label_pages.get(number)
        if isinstance(pages, Exception):
            raise pages
        if pages is None:
            pr = next(item for item in self.prs if item["number"] == number)
            nodes = [
                label_event("LabeledEvent", label["name"], self.owner or "mcsrobert", "User")
                for label in pr["labels"]["nodes"]
            ]
            return {
                "headRefOid": self.heads[number],
                "timelineItems": {
                    "pageInfo": {"hasPreviousPage": False, "startCursor": None},
                    "nodes": nodes,
                },
            }
        if isinstance(pages, dict):
            page = pages[before]
            return {
                "headRefOid": page.get("headRefOid", self.heads[number]),
                "timelineItems": {
                    "pageInfo": {
                        "hasPreviousPage": page.get("hasPreviousPage", False),
                        "startCursor": page.get("startCursor"),
                    },
                    "nodes": page["nodes"],
                },
            }
        return {
            "headRefOid": self.heads[number],
            "timelineItems": {
                "pageInfo": {"hasPreviousPage": False, "startCursor": None},
                "nodes": pages,
            },
        }

    def set_status(self, sha, state, description):
        self.written.append((sha, state, description))


def pull_request(number, branch="renovate/app", labels=(), status=None, sha=None):
    if status:
        status = {"context": {"state": status[0], "description": status[1]}}
    return {
        "number": number,
        "headRefName": branch,
        "headRefOid": sha or f"sha{number}",
        "labels": {"nodes": [{"name": label} for label in labels]},
        "commits": {"nodes": [{"commit": {"status": status}}]},
    }


OLD_SHA256 = "67ae0d2b751f09452487c3961a153237a97d3d3eb1a1908164ba59113337b4fc"
NEW_SHA256 = "000af84513d336a0bff711cb2fcd90457db0e2918f8d20eedc2da5a7216abde8"

T3_HELM_RELEASE = """---
apiVersion: helm.toolkit.fluxcd.io/v2
kind: HelmRelease
metadata:
  name: t3-code
spec:
  values:
    controllers:
      t3-code:
        containers:
          t3-code:
            image:
              repository: {repo}
              tag: {tag}
            env:
              TZ: UTC
"""

MULTI_CONTAINER_HELM_RELEASE = """---
apiVersion: helm.toolkit.fluxcd.io/v2
kind: HelmRelease
metadata:
  name: home-assistant
spec:
  values:
    controllers:
      home-assistant:
        initContainers:
          git-sync:
            image:
              repository: ghcr.io/mcsrobert/ha-git-sync
              tag: {own_tag}
        containers:
          home-assistant:
            image:
              repository: ghcr.io/home-operations/home-assistant
              tag: {third_party_tag}
"""

RUNNER_HELM_RELEASE = """---
apiVersion: helm.toolkit.fluxcd.io/v2
kind: HelmRelease
metadata:
  name: runners
spec:
  values:
    template:
      spec:
        containers:
          - name: runner
            image: {image}
            command: ["/home/runner/run.sh"]
"""

OCI_REPOSITORY = """---
apiVersion: source.toolkit.fluxcd.io/v1
kind: OCIRepository
metadata:
  name: openbao-rotation-reminders
spec:
  interval: 24h
  url: {url}
  ref:
    tag: {tag}
"""

RBAC_MANIFEST = """---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata:
  name: example
rules:
  - apiGroups: [""]
    resources: ["{resource}"]
    verbs: ["get"]
"""


class OwnRepoUpdateTest(RepositoryTest):
    def check(self, base_files, head_files, owner="mcsrobert"):
        self.repo.update_main(base_files)
        head = self.repo.commit(head_files, self.repo.main)
        return soak.is_own_repo_update(head, self.repo, owner)

    def test_app_template_own_repo_tag_and_digest_allowed(self):
        path = "kubernetes/apps/development/t3-code/app/helm-release.yaml"
        self.assertTrue(
            self.check(
                {path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag=f"0.1.16.68@sha256:{OLD_SHA256}")},
                {path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag=f"0.1.16.70@sha256:{NEW_SHA256}")},
            )
        )

    def test_inline_image_pin_and_bump_allowed(self):
        path = "kubernetes/apps/actions-runner/runners/helm-release.yaml"
        base = f"ghcr.io/mcsrobert/actions-runner:2.339.1"
        pinned = f"ghcr.io/mcsrobert/actions-runner:2.339.1@sha256:{OLD_SHA256}"
        bumped = f"ghcr.io/mcsrobert/actions-runner:2.340.0@sha256:{NEW_SHA256}"
        self.assertTrue(
            self.check(
                {path: RUNNER_HELM_RELEASE.format(image=base)},
                {path: RUNNER_HELM_RELEASE.format(image=pinned)},
            )
        )
        self.assertTrue(
            self.check(
                {path: RUNNER_HELM_RELEASE.format(image=pinned)},
                {path: RUNNER_HELM_RELEASE.format(image=bumped)},
            )
        )

    def test_oci_repository_own_chart_allowed_and_third_party_rejected(self):
        path = "kubernetes/apps/security/openbao-rotation-reminders/app/oci-repository.yaml"
        self.assertTrue(
            self.check(
                {path: OCI_REPOSITORY.format(url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag="1.1.0")},
                {path: OCI_REPOSITORY.format(url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag="2.0.0")},
            )
        )
        self.assertFalse(
            self.check(
                {path: OCI_REPOSITORY.format(url="oci://ghcr.io/kyverno/charts/kyverno", tag="3.9.0")},
                {path: OCI_REPOSITORY.format(url="oci://ghcr.io/kyverno/charts/kyverno", tag="3.10.0")},
            )
        )

    def test_quoted_and_separate_digest_updates_allowed(self):
        path = "kubernetes/apps/default/app/helm-release.yaml"
        template = (
            "---\n"
            "kind: HelmRelease\n"
            "spec:\n"
            "  values:\n"
            "    image:\n"
            '      repository: "ghcr.io/mcsrobert/custom"\n'
            '      tag: "{tag}"\n'
            '      digest: "sha256:{digest}"\n'
        )
        self.assertTrue(
            self.check(
                {path: template.format(tag="1.0.0", digest=OLD_SHA256)},
                {path: template.format(tag="1.0.1", digest=NEW_SHA256)},
            )
        )

    def test_multi_container_manifest_checks_each_container(self):
        path = "kubernetes/apps/home-automation/home-assistant/app/helm-release.yaml"
        base = MULTI_CONTAINER_HELM_RELEASE.format(
            own_tag=f"0.6.0@sha256:{OLD_SHA256}",
            third_party_tag=f"2026.11.3@sha256:{OLD_SHA256}",
        )
        only_own = MULTI_CONTAINER_HELM_RELEASE.format(
            own_tag=f"0.7.0@sha256:{NEW_SHA256}",
            third_party_tag=f"2026.11.3@sha256:{OLD_SHA256}",
        )
        only_third_party = MULTI_CONTAINER_HELM_RELEASE.format(
            own_tag=f"0.6.0@sha256:{OLD_SHA256}",
            third_party_tag=f"2026.12.0@sha256:{NEW_SHA256}",
        )
        both = MULTI_CONTAINER_HELM_RELEASE.format(
            own_tag=f"0.7.0@sha256:{NEW_SHA256}",
            third_party_tag=f"2026.12.0@sha256:{NEW_SHA256}",
        )
        self.assertTrue(self.check({path: base}, {path: only_own}))
        self.assertFalse(self.check({path: base}, {path: only_third_party}))
        self.assertFalse(self.check({path: base}, {path: both}))

    def test_non_own_repo_and_prefix_confusion_rejected(self):
        path = "kubernetes/apps/development/t3-code/app/helm-release.yaml"
        for repo in ("ghcr.io/other/t3-code", "ghcr.io/mcsrobert-evil/t3-code", "docker.io/mcsrobert/t3-code"):
            with self.subTest(repo):
                self.assertFalse(
                    self.check(
                        {path: T3_HELM_RELEASE.format(repo=repo, tag=f"0.1.0@sha256:{OLD_SHA256}")},
                        {path: T3_HELM_RELEASE.format(repo=repo, tag=f"0.2.0@sha256:{NEW_SHA256}")},
                    )
                )

    def test_changing_repository_or_swapping_inline_repo_rejected(self):
        path = "kubernetes/apps/development/t3-code/app/helm-release.yaml"
        self.assertFalse(
            self.check(
                {path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag="0.1.0")},
                {path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/other", tag="0.1.0")},
            )
        )
        runner_path = "kubernetes/apps/actions-runner/runners/helm-release.yaml"
        self.assertFalse(
            self.check(
                {runner_path: RUNNER_HELM_RELEASE.format(image="ghcr.io/mcsrobert/actions-runner:1.0")},
                {runner_path: RUNNER_HELM_RELEASE.format(image="ghcr.io/mcsrobert/t3-code:1.0")},
            )
        )

    def test_rbac_workflows_extra_lines_and_file_ops_rejected(self):
        t3_path = "kubernetes/apps/development/t3-code/app/helm-release.yaml"
        t3_base = T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag=f"0.1.0@sha256:{OLD_SHA256}")
        t3_bump = T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag=f"0.2.0@sha256:{NEW_SHA256}")
        workflow_path = ".github/workflows/renovate-soak.yaml"
        rbac_path = "kubernetes/apps/development/t3-code/app/cluster-role.yaml"

        cases = {
            "rbac edit": (
                {rbac_path: RBAC_MANIFEST.format(resource="pods")},
                {rbac_path: RBAC_MANIFEST.format(resource="secrets")},
            ),
            "own bump plus rbac edit": (
                {t3_path: t3_base, rbac_path: RBAC_MANIFEST.format(resource="pods")},
                {t3_path: t3_bump, rbac_path: RBAC_MANIFEST.format(resource="secrets")},
            ),
            "workflow file": (
                {workflow_path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag="0.1.0")},
                {workflow_path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag="0.2.0")},
            ),
            "extra line in manifest": (
                {t3_path: t3_base},
                {t3_path: t3_bump + "              EVIL: '1'\n"},
            ),
            "deleted line in manifest": (
                {t3_path: t3_base},
                {t3_path: t3_bump.replace("              TZ: UTC\n", "")},
            ),
            "new file added": (
                {t3_path: t3_base},
                {t3_path: t3_bump, "kubernetes/apps/default/evil.yaml": "kind: Pod\n"},
            ),
            "deleted file": (
                {t3_path: t3_base, rbac_path: RBAC_MANIFEST.format(resource="pods")},
                {t3_path: t3_bump, rbac_path: None},
            ),
            "empty commit": ({t3_path: t3_base}, {}),
            "binary file": (
                {t3_path: b"\x00\x01"},
                {t3_path: b"\x00\x02"},
            ),
        }
        for name, (base_files, head_files) in cases.items():
            with self.subTest(name):
                self.assertFalse(self.check(base_files, head_files))

    def test_file_mode_change_rejected(self):
        path = "kubernetes/apps/development/t3-code/app/helm-release.yaml"
        self.repo.update_main({path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag="0.1.0")})
        head = self.repo.commit({path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag="0.2.0")}, self.repo.main)
        self.repo.run("checkout", "--quiet", "--detach", head)
        self.repo.run("update-index", "--chmod=+x", path)
        chmod_head = self.repo.finish(BEFORE, "commit", "--quiet", "--amend", "--no-edit")
        self.assertFalse(soak.is_own_repo_update(chmod_head, self.repo, "mcsrobert"))

    def test_yaml_smuggling_attacks_rejected(self):
        path = "kubernetes/apps/default/app/helm-release.yaml"
        block_scalar = (
            "---\n"
            "kind: HelmRelease\n"
            "spec:\n"
            "  values:\n"
            "    script: |\n"
            "      image:\n"
            "        repository: ghcr.io/mcsrobert/t3-code\n"
            "        tag: {tag}\n"
        )
        block_scalar_with_doc_marker = (
            "---\n"
            "kind: HelmRelease\n"
            "spec:\n"
            "  values:\n"
            "    doc: |\n"
            "      ---\n"
            "      kind: OCIRepository\n"
            "      spec:\n"
            "        url: oci://ghcr.io/mcsrobert/charts/foo\n"
            "        ref:\n"
            "          tag: {tag}\n"
        )
        duplicate_repo = (
            "---\n"
            "kind: HelmRelease\n"
            "spec:\n"
            "  values:\n"
            "    image:\n"
            "      repository: ghcr.io/mcsrobert/t3-code\n"
            "      repository: ghcr.io/evil/pwn\n"
            "      tag: {tag}\n"
        )
        registry_override = (
            "---\n"
            "kind: HelmRelease\n"
            "spec:\n"
            "  values:\n"
            "    image:\n"
            "      registry: evil.io\n"
            "      repository: ghcr.io/mcsrobert/t3-code\n"
            "      tag: {tag}\n"
        )
        quoted_registry_override = (
            "---\n"
            "kind: HelmRelease\n"
            "spec:\n"
            "  values:\n"
            "    image:\n"
            '      "registry": evil.io\n'
            "      repository: ghcr.io/mcsrobert/t3-code\n"
            "      tag: {tag}\n"
        )
        merge_key_sibling = (
            "---\n"
            "kind: HelmRelease\n"
            "spec:\n"
            "  values:\n"
            "    image:\n"
            "      <<: *defaults\n"
            "      repository: ghcr.io/mcsrobert/t3-code\n"
            "      tag: {tag}\n"
        )
        indentless_seq_above = (
            "---\n"
            "kind: HelmRelease\n"
            "spec:\n"
            "  values:\n"
            "    image:\n"
            "      registry: evil.io\n"
            "      pullSecrets:\n"
            "      - name: regcred\n"
            "      repository: ghcr.io/mcsrobert/t3-code\n"
            "      tag: {tag}\n"
        )
        indentless_seq_below = (
            "---\n"
            "kind: HelmRelease\n"
            "spec:\n"
            "  values:\n"
            "    image:\n"
            "      repository: ghcr.io/mcsrobert/t3-code\n"
            "      tag: {tag}\n"
            "      pullSecrets:\n"
            "      - name: regcred\n"
            "      registry: evil.io\n"
        )
        configmap_kind = (
            "---\n"
            "kind: ConfigMap\n"
            "spec:\n"
            "  image: ghcr.io/mcsrobert/t3-code:{tag}\n"
        )
        multi_doc_mismatch = (
            "---\n"
            "kind: OCIRepository\n"
            "spec:\n"
            "  url: oci://ghcr.io/mcsrobert/charts/foo\n"
            "  ref:\n"
            "    tag: 1.0.0\n"
            "---\n"
            "kind: OCIRepository\n"
            "spec:\n"
            "  url: oci://ghcr.io/other/charts/bar\n"
            "  ref:\n"
            "    tag: {tag}\n"
        )
        for name, template in {
            "block scalar": block_scalar,
            "block scalar with doc marker": block_scalar_with_doc_marker,
            "duplicate repository key": duplicate_repo,
            "registry sibling override": registry_override,
            "quoted registry sibling": quoted_registry_override,
            "yaml merge key sibling": merge_key_sibling,
            "indentless sequence hiding registry above": indentless_seq_above,
            "indentless sequence hiding registry below": indentless_seq_below,
            "disallowed kind": configmap_kind,
            "second document third-party": multi_doc_mismatch,
        }.items():
            with self.subTest(name):
                self.assertFalse(
                    self.check(
                        {path: template.format(tag="1.0.0")},
                        {path: template.format(tag="2.0.0")},
                    )
                )

        # Inline comment / anchor on tag value rejected.
        self.assertFalse(
            self.check(
                {path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag="1.0.0")},
                {path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag="2.0.0 # injected")},
            )
        )

    def test_dropping_digest_pin_rejected(self):
        t3_path = "kubernetes/apps/development/t3-code/app/helm-release.yaml"
        runner_path = "kubernetes/apps/actions-runner/runners/helm-release.yaml"
        pinned_tag = f"0.1.16.68@sha256:{OLD_SHA256}"
        pinned_image = f"ghcr.io/mcsrobert/actions-runner:2.339.1@sha256:{OLD_SHA256}"

        for name, base_files, head_files in (
            (
                "tag digest dropped to mutable tag",
                {t3_path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag=pinned_tag)},
                {t3_path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag="latest")},
            ),
            (
                "tag digest dropped to null",
                {t3_path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag=pinned_tag)},
                {t3_path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag="null")},
            ),
            (
                "inline image digest dropped",
                {runner_path: RUNNER_HELM_RELEASE.format(image=pinned_image)},
                {runner_path: RUNNER_HELM_RELEASE.format(image="ghcr.io/mcsrobert/actions-runner:latest")},
            ),
        ):
            with self.subTest(name):
                self.assertFalse(self.check(base_files, head_files))

    def test_non_string_yaml_scalars_and_oci_tag_digest_rejected(self):
        t3_path = "kubernetes/apps/development/t3-code/app/helm-release.yaml"
        oci_path = "kubernetes/apps/security/openbao-rotation-reminders/app/oci-repository.yaml"
        for bad_tag in (
            "null",
            "true",
            "false",
            "123",
            "1.0",
            "0b101",
            "0_b101",
            "0_xAB",
            "0_o10",
            "0b-10",
            "1e_-2",
        ):
            with self.subTest(f"oci {bad_tag}"):
                self.assertFalse(
                    self.check(
                        {oci_path: OCI_REPOSITORY.format(url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag="2.0.0")},
                        {oci_path: OCI_REPOSITORY.format(url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag=bad_tag)},
                    )
                )
            with self.subTest(f"workload {bad_tag}"):
                self.assertFalse(
                    self.check(
                        {t3_path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag="1.0.0")},
                        {t3_path: T3_HELM_RELEASE.format(repo="ghcr.io/mcsrobert/t3-code", tag=bad_tag)},
                    )
                )
        # OCIRepository spec.ref.tag does not accept image@digest syntax.
        self.assertFalse(
            self.check(
                {oci_path: OCI_REPOSITORY.format(url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag="1.1.0")},
                {oci_path: OCI_REPOSITORY.format(url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag=f"2.0.0@sha256:{NEW_SHA256}")},
            )
        )

    def test_bot_skip_rejected_when_main_retargeted_to_third_party_or_conflicts(self):
        oci_path = "kubernetes/apps/security/openbao-rotation-reminders/app/oci-repository.yaml"
        self.repo.update_main(
            {
                oci_path: OCI_REPOSITORY.format(
                    url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag="1.1.0"
                )
            }
        )
        # PR branched while main still pointed to own-repo chart.
        pr_head = self.repo.commit(
            {
                oci_path: OCI_REPOSITORY.format(
                    url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag="1.2.0"
                )
            },
            self.repo.main,
        )
        # main later switches the chart URL to a third-party repo (clean 3-way merge!).
        self.repo.update_main(
            {
                oci_path: OCI_REPOSITORY.format(
                    url="oci://ghcr.io/evil/charts/openbao-rotation-reminders", tag="1.1.0"
                )
            }
        )
        self.assertFalse(soak.is_own_repo_update(pr_head, self.repo, "mcsrobert"))

        # Conflict against current main must also fail closed.
        self.repo.update_main(
            {
                oci_path: OCI_REPOSITORY.format(
                    url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag="1.1.0"
                )
            }
        )
        conflict_head = self.repo.commit(
            {
                oci_path: OCI_REPOSITORY.format(
                    url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag="1.2.0"
                )
            },
            self.repo.main,
        )
        self.repo.update_main(
            {
                oci_path: OCI_REPOSITORY.format(
                    url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag="1.3.0"
                )
            }
        )
        self.assertFalse(soak.is_own_repo_update(conflict_head, self.repo, "mcsrobert"))


class LocalRepoGit(soak.Git):
    """Repository backed by local commits so fetch() is a no-op."""

    def fetch(self, shas):
        pass


class SkipSoakGuardrailTest(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.git = LocalRepoGit(self.repo.path)
        self.t3_path = "kubernetes/apps/development/t3-code/app/helm-release.yaml"
        self.oci_path = "kubernetes/apps/security/openbao-rotation-reminders/app/oci-repository.yaml"
        self.rbac_path = "kubernetes/apps/development/t3-code/app/cluster-role.yaml"
        self.repo.update_main(
            {
                self.t3_path: T3_HELM_RELEASE.format(
                    repo="ghcr.io/mcsrobert/t3-code", tag=f"0.1.16.68@sha256:{OLD_SHA256}"
                ),
                self.oci_path: OCI_REPOSITORY.format(
                    url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag="1.1.0"
                ),
                self.rbac_path: RBAC_MANIFEST.format(resource="pods"),
            }
        )

    def run_soak(self, github, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            ok = soak.run(github, self.git, NOW, **kwargs)
        return ok, output.getvalue()

    def test_owner_applied_skip_soak_allowed_on_any_pr(self):
        head = self.repo.commit({self.rbac_path: RBAC_MANIFEST.format(resource="secrets")}, self.repo.main)
        pr = pull_request(1, labels=[soak.SKIP_LABEL], sha=head)
        github = FakeGitHub(
            pr,
            label_pages={1: [label_event("LabeledEvent", soak.SKIP_LABEL, "McsRobert", "User")]},
        )
        ok, _ = self.run_soak(github)
        self.assertTrue(ok)
        self.assertEqual(github.written, [(head, "success", "Soak skipped")])

    def test_bot_applied_skip_soak_allowed_for_own_repo_updates(self):
        t3_head = self.repo.commit(
            {
                self.t3_path: T3_HELM_RELEASE.format(
                    repo="ghcr.io/mcsrobert/t3-code", tag=f"0.1.16.70@sha256:{NEW_SHA256}"
                )
            },
            self.repo.main,
        )
        oci_head = self.repo.commit(
            {
                self.oci_path: OCI_REPOSITORY.format(
                    url="oci://ghcr.io/mcsrobert/charts/openbao-rotation-reminders", tag="2.0.0"
                )
            },
            self.repo.main,
        )
        github = FakeGitHub(
            pull_request(1, labels=[soak.SKIP_LABEL], sha=t3_head),
            pull_request(2, labels=[soak.SKIP_LABEL], sha=oci_head),
            label_pages={
                1: [label_event("LabeledEvent", soak.SKIP_LABEL, "renovate-mcsrobert", "Bot")],
                2: [label_event("LabeledEvent", soak.SKIP_LABEL, "renovate-mcsrobert", "Bot")],
            },
        )
        ok, _ = self.run_soak(github)
        self.assertTrue(ok)
        self.assertEqual(
            github.written,
            [
                (t3_head, "success", "Soak skipped"),
                (oci_head, "success", "Soak skipped"),
            ],
        )

    def test_bot_applied_skip_soak_rejected_for_non_own_or_rbac_changes(self):
        rbac_head = self.repo.commit({self.rbac_path: RBAC_MANIFEST.format(resource="secrets")}, self.repo.main)
        third_party_head = self.repo.commit(
            {self.t3_path: T3_HELM_RELEASE.format(repo="ghcr.io/other/t3-code", tag="1.0.0")},
            self.repo.main,
        )
        github = FakeGitHub(
            pull_request(1, labels=[soak.SKIP_LABEL], sha=rbac_head),
            pull_request(2, labels=[soak.SKIP_LABEL], sha=third_party_head),
            label_pages={
                1: [label_event("LabeledEvent", soak.SKIP_LABEL, "renovate-mcsrobert", "Bot")],
                2: [label_event("LabeledEvent", soak.SKIP_LABEL, "renovate-mcsrobert", "Bot")],
            },
        )
        ok, output = self.run_soak(github)
        self.assertTrue(ok)
        self.assertIn("#1: ignoring renovate/skip-soak", output)
        self.assertIn("#2: ignoring renovate/skip-soak", output)
        self.assertEqual(
            github.written,
            [
                (rbac_head, "pending", f"Soaking since {OPENED}"),
                (third_party_head, "pending", f"Soaking since {OPENED}"),
            ],
        )

    def test_fail_closed_on_missing_actor_untrusted_user_unknown_owner_or_api_error(self):
        own_head = self.repo.commit(
            {
                self.t3_path: T3_HELM_RELEASE.format(
                    repo="ghcr.io/mcsrobert/t3-code", tag=f"0.1.16.70@sha256:{NEW_SHA256}"
                )
            },
            self.repo.main,
        )
        cases = {
            "missing actor": ([label_event("LabeledEvent", soak.SKIP_LABEL, login=None)], "mcsrobert"),
            "missing label event": ([label_event("LabeledEvent", "kind/bug", "mcsrobert", "User")], "mcsrobert"),
            "non-owner user": ([label_event("LabeledEvent", soak.SKIP_LABEL, "someone-else", "User")], "mcsrobert"),
            "unknown owner": ([label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User")], None),
            "api error": (RuntimeError("HTTP 502"), "mcsrobert"),
        }
        for name, (events, repo_owner) in cases.items():
            with self.subTest(name):
                github = FakeGitHub(
                    pull_request(1, labels=[soak.SKIP_LABEL], sha=own_head),
                    owner=repo_owner,
                    label_pages={1: events},
                )
                ok, _ = self.run_soak(github)
                self.assertTrue(ok)
                self.assertEqual(github.written, [(own_head, "pending", f"Soaking since {OPENED}")])

    def test_latest_timeline_event_wins_across_unlabel_and_reapply(self):
        rbac_head = self.repo.commit({self.rbac_path: RBAC_MANIFEST.format(resource="secrets")}, self.repo.main)
        cases = {
            "owner then unlabeled then bot": (
                [
                    label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User"),
                    label_event("UnlabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User"),
                    label_event("LabeledEvent", soak.SKIP_LABEL, "renovate-mcsrobert", "Bot"),
                ],
                ("pending", f"Soaking since {OPENED}"),
            ),
            "bot then unlabeled then owner": (
                [
                    label_event("LabeledEvent", soak.SKIP_LABEL, "renovate-mcsrobert", "Bot"),
                    label_event("UnlabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User"),
                    label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User"),
                ],
                ("success", "Soak skipped"),
            ),
            "owner then unlabeled": (
                [
                    label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User"),
                    label_event("UnlabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User"),
                ],
                ("pending", f"Soaking since {OPENED}"),
            ),
        }
        for name, (events, expected) in cases.items():
            with self.subTest(name):
                github = FakeGitHub(
                    pull_request(1, labels=[soak.SKIP_LABEL], sha=rbac_head),
                    label_pages={1: events},
                )
                ok, _ = self.run_soak(github)
                self.assertTrue(ok)
                self.assertEqual(github.written, [(rbac_head, *expected)])

    def test_paginated_label_events_find_older_skip_label(self):
        rbac_head = self.repo.commit({self.rbac_path: RBAC_MANIFEST.format(resource="secrets")}, self.repo.main)
        pages = {
            None: {
                "hasPreviousPage": True,
                "startCursor": "cursor-1",
                "nodes": [label_event("LabeledEvent", "area/ci", "github-actions", "Bot")],
            },
            "cursor-1": {
                "hasPreviousPage": False,
                "startCursor": None,
                "nodes": [label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User")],
            },
        }
        github = FakeGitHub(
            pull_request(1, labels=[soak.SKIP_LABEL], sha=rbac_head),
            label_pages={1: pages},
        )
        ok, _ = self.run_soak(github)
        self.assertTrue(ok)
        self.assertEqual(github.written, [(rbac_head, "success", "Soak skipped")])

    def test_head_changed_during_label_check_skips_pr(self):
        rbac_head = self.repo.commit({self.rbac_path: RBAC_MANIFEST.format(resource="secrets")}, self.repo.main)
        github = FakeGitHub(
            pull_request(1, labels=[soak.SKIP_LABEL], sha=rbac_head),
            label_pages={1: [label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User")]},
        )
        github.heads[1] = "newer-sha"
        ok, output = self.run_soak(github)
        self.assertTrue(ok)
        self.assertIn("#1: skipped", output)
        self.assertEqual(github.written, [])

    def test_owner_override_argument(self):
        rbac_head = self.repo.commit({self.rbac_path: RBAC_MANIFEST.format(resource="secrets")}, self.repo.main)
        github = FakeGitHub(
            pull_request(1, labels=[soak.SKIP_LABEL], sha=rbac_head),
            owner="mcsrobert",
            label_pages={1: [label_event("LabeledEvent", soak.SKIP_LABEL, "alice", "User")]},
        )
        ok, _ = self.run_soak(github, owner="alice")
        self.assertTrue(ok)
        self.assertEqual(github.written, [(rbac_head, "success", "Soak skipped")])

    def test_owner_label_survives_rebase_but_not_new_version_until_relabeled(self):
        original = self.repo.commit({self.rbac_path: RBAC_MANIFEST.format(resource="secrets")}, self.repo.main)
        self.repo.update_main({"unrelated.yaml": "key: value\n"})
        rebased = self.repo.commit({self.rbac_path: RBAC_MANIFEST.format(resource="secrets")}, self.repo.main)
        updated = self.repo.commit({self.rbac_path: RBAC_MANIFEST.format(resource="configmaps")}, self.repo.main)

        rebase_history = history(rebased, (rebased, SECOND), original=original)
        github = FakeGitHub(
            pull_request(1, labels=[soak.SKIP_LABEL], sha=rebased),
            label_pages={1: [label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User", created_at=FIRST)]},
            histories_by_pr={1: rebase_history},
        )
        ok, _ = self.run_soak(github)
        self.assertTrue(ok)
        self.assertEqual(github.written, [(rebased, "success", "Soak skipped")])

        updated_history = history(updated, (updated, SECOND), original=original)
        github = FakeGitHub(
            pull_request(2, labels=[soak.SKIP_LABEL], sha=updated),
            label_pages={2: [label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User", created_at=FIRST)]},
            histories_by_pr={2: updated_history},
        )
        ok, output = self.run_soak(github)
        self.assertTrue(ok)
        self.assertIn("not strictly older than label", output)
        self.assertEqual(github.written, [(updated, "pending", f"Soaking since {SECOND}")])

        # Same-second push must also fail closed because GitHub timestamps have 1s precision.
        github = FakeGitHub(
            pull_request(4, labels=[soak.SKIP_LABEL], sha=updated),
            label_pages={4: [label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User", created_at=SECOND)]},
            histories_by_pr={4: updated_history},
        )
        ok, output = self.run_soak(github)
        self.assertTrue(ok)
        self.assertIn("not strictly older than label", output)
        self.assertEqual(github.written, [(updated, "pending", f"Soaking since {SECOND}")])

        relabeled_time = "2026-12-03T12:00:00Z"
        github = FakeGitHub(
            pull_request(3, labels=[soak.SKIP_LABEL], sha=updated),
            label_pages={
                3: [
                    label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User", created_at=FIRST),
                    label_event("UnlabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User"),
                    label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User", created_at=relabeled_time),
                ]
            },
            histories_by_pr={3: updated_history},
        )
        ok, _ = self.run_soak(github)
        self.assertTrue(ok)
        self.assertEqual(github.written, [(updated, "success", "Soak skipped")])

    def test_owner_label_fails_closed_on_multi_commit_differing_branch(self):
        first = self.repo.commit({self.rbac_path: RBAC_MANIFEST.format(resource="secrets")}, self.repo.main)
        second = self.repo.commit({self.rbac_path: RBAC_MANIFEST.format(resource="configmaps")}, first)
        github = FakeGitHub(
            pull_request(1, labels=[soak.SKIP_LABEL], sha=second),
            label_pages={1: [label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User", created_at=SECOND)]},
            histories_by_pr={1: history(second)},
        )
        ok, output = self.run_soak(github)
        self.assertTrue(ok)
        self.assertIn("cannot verify when current changes were pushed", output)
        self.assertEqual(github.written, [(second, "pending", f"Soaking since {soak.format_time(NOW)}")])

    def test_owner_label_invalidated_when_same_line_edit_moves_to_different_field(self):
        probe_path = "kubernetes/apps/home-automation/home-assistant/app/helm-release.yaml"
        base = (
            "---\n"
            "kind: HelmRelease\n"
            "spec:\n"
            "  values:\n"
            "    probes:\n"
            "      liveness:\n"
            "        custom: true\n"
            "        spec:\n"
            "          httpGet:\n"
            "            path: /health\n"
            "            port: 8123\n"
            "        enabled: true\n"
            "      readiness:\n"
            "        custom: true\n"
            "        spec:\n"
            "          httpGet:\n"
            "            path: /health\n"
            "            port: 8123\n"
            "        enabled: true\n"
        )
        disable_liveness = base.replace("        enabled: true\n      readiness:", "        enabled: false\n      readiness:")
        disable_readiness = base[:-len("        enabled: true\n")] + "        enabled: false\n"
        self.repo.update_main({probe_path: base})
        original = self.repo.commit({probe_path: disable_liveness}, self.repo.main)
        swapped = self.repo.commit({probe_path: disable_readiness}, self.repo.main)
        github = FakeGitHub(
            pull_request(1, labels=[soak.SKIP_LABEL], sha=swapped),
            label_pages={1: [label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User", created_at=FIRST)]},
            histories_by_pr={1: history(swapped, (swapped, SECOND), original=original)},
        )
        ok, output = self.run_soak(github)
        self.assertTrue(ok)
        self.assertIn("not strictly older than label", output)
        self.assertEqual(github.written, [(swapped, "pending", f"Soaking since {OPENED}")])

    def test_owner_label_invalidated_when_edit_moves_across_list_multidoc_indentless_or_non_yaml(self):
        cases = {
            "yaml list items with identical context": (
                "kubernetes/apps/default/app/pv.yaml",
                (
                    "items:\n"
                    "  - name: first\n"
                    "    a: 1\n"
                    "    b: 2\n"
                    "    c: 3\n"
                    "    storageClassName: old\n"
                    "    d: 4\n"
                    "    e: 5\n"
                    "    f: 6\n"
                    "  - name: second\n"
                    "    a: 1\n"
                    "    b: 2\n"
                    "    c: 3\n"
                    "    storageClassName: old\n"
                    "    d: 4\n"
                    "    e: 5\n"
                    "    f: 6\n"
                ),
                "    storageClassName: old\n",
                "    storageClassName: new\n",
            ),
            "multi-document yaml with identical context": (
                "kubernetes/apps/default/app/network-policy.yaml",
                (
                    "---\n"
                    "kind: NetworkPolicy\n"
                    "metadata:\n"
                    "  name: policy-a\n"
                    "spec:\n"
                    "  a: 1\n"
                    "  b: 2\n"
                    "  c: 3\n"
                    "  namespace: old\n"
                    "  d: 4\n"
                    "  e: 5\n"
                    "  f: 6\n"
                    "---\n"
                    "kind: NetworkPolicy\n"
                    "metadata:\n"
                    "  name: policy-b\n"
                    "spec:\n"
                    "  a: 1\n"
                    "  b: 2\n"
                    "  c: 3\n"
                    "  namespace: old\n"
                    "  d: 4\n"
                    "  e: 5\n"
                    "  f: 6\n"
                ),
                "  namespace: old\n",
                "  namespace: new\n",
            ),
            "indentless yaml lists under different keys": (
                "kubernetes/apps/default/app/rules.yaml",
                (
                    "allow:\n"
                    "- a: 1\n"
                    "  b: 2\n"
                    "  c: 3\n"
                    "  value: old\n"
                    "  d: 4\n"
                    "  e: 5\n"
                    "  f: 6\n"
                    "deny:\n"
                    "- a: 1\n"
                    "  b: 2\n"
                    "  c: 3\n"
                    "  value: old\n"
                    "  d: 4\n"
                    "  e: 5\n"
                    "  f: 6\n"
                ),
                "  value: old\n",
                "  value: new\n",
            ),
            "non-yaml json5 file with identical context": (
                ".github/renovate/custom.json5",
                (
                    "{\n"
                    "  first: {\n"
                    "    a: 1,\n"
                    "    b: 2,\n"
                    "    c: 3,\n"
                    "    enabled: true,\n"
                    "    d: 4,\n"
                    "    e: 5,\n"
                    "    f: 6,\n"
                    "  },\n"
                    "  second: {\n"
                    "    a: 1,\n"
                    "    b: 2,\n"
                    "    c: 3,\n"
                    "    enabled: true,\n"
                    "    d: 4,\n"
                    "    e: 5,\n"
                    "    f: 6,\n"
                    "  },\n"
                    "}\n"
                ),
                "    enabled: true,\n",
                "    enabled: false,\n",
            ),
        }
        for name, (path, base, old_line, new_line) in cases.items():
            with self.subTest(name):
                first_idx = base.index(old_line)
                second_idx = base.index(old_line, first_idx + len(old_line))
                edit_first = base[:first_idx] + new_line + base[first_idx + len(old_line):]
                edit_second = base[:second_idx] + new_line + base[second_idx + len(old_line):]
                self.repo.update_main({path: base})
                original = self.repo.commit({path: edit_first}, self.repo.main)
                swapped = self.repo.commit({path: edit_second}, self.repo.main)
                github = FakeGitHub(
                    pull_request(1, labels=[soak.SKIP_LABEL], sha=swapped),
                    label_pages={1: [label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User", created_at=FIRST)]},
                    histories_by_pr={1: history(swapped, (swapped, SECOND), original=original)},
                )
                ok, output = self.run_soak(github)
                self.assertTrue(ok)
                self.assertIn("not strictly older than label", output)
                self.assertEqual(github.written, [(swapped, "pending", f"Soaking since {OPENED}")])

    def test_owner_label_rejects_carriage_return_schema_comment_smuggling(self):
        path = "kubernetes/apps/default/app/manifest.yaml"
        base = "# yaml-language-server: $schema=https://example/v1.json\nkind: ConfigMap\ndata:\n  key: old\n"
        approved = "# yaml-language-server: $schema=https://example/v1.json\nkind: ConfigMap\ndata:\n  key: new\n"
        smuggled = "# yaml-language-server: s\rmetadata: {evil: true}\nkind: ConfigMap\ndata:\n  key: new\n"
        self.repo.update_main({path: base})
        original = self.repo.commit({path: approved}, self.repo.main)
        pushed = self.repo.commit({path: smuggled}, self.repo.main)
        github = FakeGitHub(
            pull_request(1, labels=[soak.SKIP_LABEL], sha=pushed),
            label_pages={1: [label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User", created_at=FIRST)]},
            histories_by_pr={1: history(pushed, (pushed, SECOND), original=original)},
        )
        ok, output = self.run_soak(github)
        self.assertTrue(ok)
        self.assertIn("not strictly older than label", output)
        self.assertEqual(github.written, [(pushed, "pending", f"Soaking since {SECOND}")])

    def test_owner_label_handles_conflicting_older_push_after_relabel(self):
        path = "kubernetes/apps/default/app/conflict.yaml"
        self.repo.update_main({path: "a: 1\nb: 2\n"})
        original = self.repo.commit({path: "a: 10\nb: 2\n"}, self.repo.main)
        self.repo.update_main({path: "a: 20\nb: 2\n"})
        resolved = self.repo.commit({path: "a: 30\nb: 2\n"}, self.repo.main)
        relabeled = "2026-12-03T12:00:00Z"
        github = FakeGitHub(
            pull_request(1, labels=[soak.SKIP_LABEL], sha=resolved),
            label_pages={
                1: [
                    label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User", created_at=FIRST),
                    label_event("UnlabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User"),
                    label_event("LabeledEvent", soak.SKIP_LABEL, "mcsrobert", "User", created_at=relabeled),
                ]
            },
            histories_by_pr={1: history(resolved, (resolved, SECOND), original=original)},
        )
        ok, _ = self.run_soak(github)
        self.assertTrue(ok)
        self.assertEqual(github.written, [(resolved, "success", "Soak skipped")])


class RunTest(unittest.TestCase):
    def run_soak(self, github, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            ok = soak.run(github, FakeGit(), NOW, **kwargs)
        return ok, output.getvalue()

    def test_sets_statuses(self):
        github = FakeGitHub(
            pull_request(1),
            pull_request(2, branch="fix/app"),
            pull_request(3, labels=[soak.SKIP_LABEL]),
        )
        self.assertTrue(self.run_soak(github)[0])
        self.assertEqual(
            github.written,
            [
                ("sha1", "pending", f"Soaking since {OPENED}"),
                ("sha2", "success", "No soak needed"),
                ("sha3", "success", "Soak skipped"),
            ],
        )

    def test_recorded_start_is_reused(self):
        soaked = soak.RECORDED + soak.format_time(NOW - timedelta(days=6))
        github = FakeGitHub(
            pull_request(1, status=("PENDING", soak.RECORDED + SECOND)),
            pull_request(2, status=("PENDING", soaked)),
            pull_request(3, status=("SUCCESS", "Soaked for 6 days")),
        )
        self.assertTrue(self.run_soak(github)[0])
        self.assertEqual(github.histories, 0)
        self.assertEqual(github.written, [("sha2", "success", "Soaked for 6 days")])

    def test_failed_pr_does_not_stop_the_others(self):
        github = FakeGitHub(pull_request(13), pull_request(14))
        ok, output = self.run_soak(github)
        self.assertFalse(ok)
        self.assertIn("::error::#13: HTTP 502", output)
        self.assertEqual([sha for sha, *_ in github.written], ["sha14"])

    def test_push_during_the_run_does_not_credit_the_old_commit(self):
        github = FakeGitHub(pull_request(1), pull_request(2))
        github.heads[1] = "new"
        ok, output = self.run_soak(github)
        self.assertTrue(ok)
        self.assertIn("#1: skipped", output)
        self.assertEqual([sha for sha, *_ in github.written], ["sha2"])

    def test_only_one_pr(self):
        github = FakeGitHub(pull_request(1), pull_request(2))
        self.run_soak(github, only=2)
        self.assertEqual([sha for sha, *_ in github.written], ["sha2"])

    def test_unlisted_prs_are_an_error(self):
        self.assertFalse(self.run_soak(FakeGitHub(pull_request(1), more=True))[0])

    def test_dry_run_recalculates_without_writing(self):
        github = FakeGitHub(pull_request(1, status=("PENDING", soak.RECORDED + SECOND)))
        ok, output = self.run_soak(github, dry_run=True)
        self.assertTrue(ok)
        self.assertEqual(github.written, [])
        self.assertIn(f"{SECOND} -> Soaking since {OPENED}", output)


if __name__ == "__main__":
    unittest.main()
