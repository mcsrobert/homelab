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

    def test_smaller_update_on_main_keeps_start(self):
        for old, new in {"1.1.0": "2.0.0", f"1.1.0@sha256:{'a' * 64}": "v2.0.0"}.items():
            with self.subTest(old):
                original = self.repo.update(new)
                self.repo.update_main({"app.yaml": APP.format(old)})
                rebased = self.repo.update(new)
                start = self.start(rebased, (rebased, FIRST), original=original)
                self.assertEqual(start, OPENED)

    def test_removing_another_line_with_a_version_is_a_change(self):
        urls = "- example.com/v1.0.0/policy\n", "- example.com/v1.0.0/app\n"
        for name, (main, old, new) in {
            "deletion": ("- 1.0\n- 1.1\n", "- 1.1\n", "- 1.0\n"),
            "path": ("".join(urls), urls[0] + "- example.com/v2.0.0/app\n",
                     "- example.com/v2.0.0/app\n" + urls[1]),
            "place": ("a:\n- 1.1\nb:\n- 1.2\n", "a:\n- 1.1\nb:\n- 1.3\n",
                      "a:\nb:\n- 1.2\n- 1.3\n"),
        }.items():
            with self.subTest(name):
                self.repo.update_main({"list.yaml": main})
                original = self.repo.commit({"list.yaml": old}, self.repo.main)
                changed = self.repo.commit({"list.yaml": new}, self.repo.main)
                self.assertEqual(self.start(changed, (changed, FIRST), original=original), FIRST)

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

    def test_lists_only_renovate_heads(self):
        clone = soak.Git(self.directory())
        clone.run("clone", "--quiet", self.repo.path, clone.path)
        update, own_image = self.repo.update(), self.repo.update("1.0.2")
        for branch, sha in {
            "renovate/app": update,
            "renovate/own-image/app": own_image,
            "fix/app": self.repo.update("1.0.3"),
            "fix/renovate/app": self.repo.update("1.0.4"),
        }.items():
            self.repo.run("update-ref", f"refs/heads/{branch}", sha)
        self.assertEqual(clone.renovate_heads(), {update, own_image})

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

    def __init__(self, *renovate_heads):
        self.heads = set(renovate_heads)

    def renovate_heads(self):
        return self.heads

    def fetch(self, shas):
        pass

    def commits(self, sha):
        return [(sha, soak.parse_time(BEFORE))]

    def diff(self, sha):
        return ""


class FakeGitHub:
    def __init__(self, *prs, more=False):
        self.prs, self.more = prs, more
        self.heads = {pr["number"]: pr["headRefOid"] for pr in prs}
        self.histories, self.written = 0, []

    def pull_requests(self):
        return {"pageInfo": {"hasNextPage": self.more}, "nodes": self.prs}

    def history(self, number):
        self.histories += 1
        if number == 13:
            raise RuntimeError("HTTP 502")
        return history(self.heads[number])

    def set_status(self, sha, state, description):
        self.written.append((sha, state, description))


def pull_request(number, branch="renovate/app", status=None, sha=None, fork=False):
    if status:
        status = {"context": {"state": status[0], "description": status[1]}}
    return {
        "number": number,
        "headRefName": branch,
        "headRefOid": sha or f"sha{number}",
        "isCrossRepository": fork,
        "commits": {"nodes": [{"commit": {"status": status}}]},
    }


class RunTest(unittest.TestCase):
    def run_soak(self, github, git=None, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            ok = soak.run(github, git or FakeGit(), NOW, **kwargs)
        return ok, output.getvalue()

    def test_sets_statuses(self):
        github = FakeGitHub(
            pull_request(1),
            pull_request(2, branch="fix/app"),
            pull_request(3, branch="renovate/own-image/ghcr.io-mcsrobert-app-1.x"),
            pull_request(4, branch="renovate/own-image-app-1.x"),
        )
        self.assertTrue(self.run_soak(github)[0])
        self.assertEqual(
            github.written,
            [
                ("sha1", "pending", f"Soaking since {OPENED}"),
                ("sha2", "success", "No soak needed"),
                ("sha3", "success", "No soak needed for own images"),
                ("sha4", "pending", f"Soaking since {OPENED}"),
            ],
        )

    def test_other_prs_do_not_exempt_a_renovate_commit(self):
        copies = {
            "branch": pull_request(1, branch="fix/app", sha="update"),
            "fork": pull_request(1, branch="fix/app", sha="update", fork=True),
            "fork with the prefix": pull_request(
                1, branch="renovate/own-image/app", sha="update", fork=True
            ),
        }
        for name, copy in copies.items():
            with self.subTest(name):
                github = FakeGitHub(copy, pull_request(2, sha="update"))
                ok, output = self.run_soak(github, FakeGit("update"))
                self.assertTrue(ok)
                self.assertIn("#1: skipped", output)
                self.assertEqual(github.written, [("update", "pending", f"Soaking since {OPENED}")])
            with self.subTest(f"{name}, before Renovate opens its PR"):
                github = FakeGitHub(copy)
                self.run_soak(github, FakeGit("update"))
                self.assertEqual(github.written, [])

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
