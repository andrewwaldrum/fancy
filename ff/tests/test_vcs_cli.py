"""The cc command line, end to end, in temporary directories."""

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from conflux.vcs.cli import main
from conflux.vcs.repo import (
    head_commit,
    open_repo,
    read_config,
    read_ref,
    write_config,
    write_ref,
)
from fancy_data_store.objects import load_commit


class Sandbox(unittest.TestCase):
    """Each test gets a temporary directory and a fixed author and clock."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.time = 1_700_000_000
        env = mock.patch.dict(
            os.environ,
            {
                "CC_AUTHOR": "tester",
                "CIT_CONFIG": str(self.root / "user-config.json"),
                "CIT_CACHE": str(self.root / "plugin-index.json"),
            },
        )
        env.start()
        self.addCleanup(env.stop)

    def run_cc(self, where, *args, ok=True):
        """Runs cc in `where` (a name under the sandbox). Returns stdout, or
        stderr if `ok` is False (and checks the exit status either way)."""
        self.time += 60
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"CC_TIME": str(self.time)}):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(["-C", str(self.root / where), *args])
        self.assertEqual(
            code,
            0 if ok else 1,
            f"cc {' '.join(args)}\n{out.getvalue()}{err.getvalue()}",
        )
        return out.getvalue() if ok else err.getvalue()

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            target.write_bytes(text)
        else:
            target.write_text(text)

    def read(self, path):
        return (self.root / path).read_text()

    def init(self, name="repo"):
        (self.root / name).mkdir()
        self.run_cc(name, "init")
        return name

    def commit_file(self, repo, path, text, message=None):
        self.write(f"{repo}/{path}", text)
        self.run_cc(repo, "add", path)
        return self.run_cc(repo, "commit", "-m", message or f"write {path}")

    def head(self, repo):
        return self.run_cc(repo, "log", "--oneline", "-n", "1").split()[0]


class BasicTests(Sandbox):
    def test_init(self):
        out = self.run_cc("", "init", "fresh")
        self.assertIn("Initialized empty cc repository", out)
        self.assertTrue((self.root / "fresh/.cc/objects").is_dir())
        self.run_cc("", "init", "fresh", ok=False)

    def test_commands_need_a_repository(self):
        self.assertIn("not a cc repository", self.run_cc("", "status", ok=False))

    def test_add_commit_log(self):
        repo = self.init()
        self.write("repo/a.txt", "hello\n")
        self.assertIn("Untracked files:\n  a.txt", self.run_cc(repo, "status"))
        self.run_cc(repo, "add", "a.txt")
        self.assertIn("added:    a.txt", self.run_cc(repo, "status"))
        out = self.run_cc(repo, "commit", "-m", "first")
        self.assertRegex(out, r"^\[main [0-9a-f]{8}\] first")
        self.assertIn(
            "nothing to commit, working tree clean", self.run_cc(repo, "status")
        )
        log = self.run_cc(repo, "log")
        self.assertIn("Author: tester", log)
        self.assertIn("    first", log)
        self.assertIn("(HEAD -> main)", log)

    def test_nothing_to_commit(self):
        repo = self.init()
        self.assertIn(
            "nothing to commit", self.run_cc(repo, "commit", "-m", "x", ok=False)
        )
        self.commit_file(repo, "a.txt", "x\n")
        self.assertIn(
            "nothing to commit", self.run_cc(repo, "commit", "-m", "x", ok=False)
        )

    def test_short_status(self):
        repo = self.init()
        self.commit_file(repo, "a.txt", "a\n")
        self.commit_file(repo, "b.txt", "b\n")
        self.write("repo/a.txt", "changed\n")
        self.write("repo/c.txt", "new\n")
        self.run_cc(repo, "rm", "--cached", "b.txt")
        out = self.run_cc(repo, "status", "-s")
        self.assertEqual(
            out.splitlines(), [" M a.txt", "D  b.txt", "?? b.txt", "?? c.txt"]
        )

    def test_commit_all_stages_tracked_files_only(self):
        repo = self.init()
        self.commit_file(repo, "a.txt", "a\n")
        self.write("repo/a.txt", "a2\n")
        self.write("repo/new.txt", "untracked\n")
        self.run_cc(repo, "commit", "-am", "update")
        self.assertEqual(self.run_cc(repo, "status", "-s"), "?? new.txt\n")

    def test_add_directory_and_deletions(self):
        repo = self.init()
        self.write("repo/src/a.py", "a\n")
        self.write("repo/src/deep/b.py", "b\n")
        self.write("repo/top.txt", "top\n")
        self.run_cc(repo, "add", "src")
        self.assertEqual(
            self.run_cc(repo, "status", "-s").splitlines(),
            ["A  src/a.py", "A  src/deep/b.py", "?? top.txt"],
        )
        self.run_cc(repo, "commit", "-m", "src")
        (self.root / "repo/src/a.py").unlink()
        self.run_cc(repo, "add", ".")
        self.assertEqual(
            self.run_cc(repo, "status", "-s").splitlines(),
            ["D  src/a.py", "A  top.txt"],
        )

    def test_paths_are_relative_to_the_current_directory(self):
        repo = self.init()
        self.write("repo/sub/a.txt", "a\n")
        self.run_cc("repo/sub", "add", "a.txt")
        self.assertEqual(self.run_cc(repo, "status", "-s"), "A  sub/a.txt\n")
        self.assertIn(
            "outside the repository",
            self.run_cc("repo/sub", "add", "../../x", ok=False),
        )

    def test_unmatched_pathspec(self):
        repo = self.init()
        self.assertIn("did not match", self.run_cc(repo, "add", "nope", ok=False))

    def test_ignore_file(self):
        repo = self.init()
        self.write("repo/.ccignore", "*.log\nbuild/\n")
        self.write("repo/a.log", "x")
        self.write("repo/build/out.txt", "x")
        self.write("repo/keep.txt", "x")
        self.assertEqual(
            self.run_cc(repo, "status", "-s").splitlines(),
            ["?? .ccignore", "?? keep.txt"],
        )

    def test_rm(self):
        repo = self.init()
        self.commit_file(repo, "a.txt", "a\n")
        self.assertEqual(self.run_cc(repo, "rm", "a.txt"), "rm 'a.txt'\n")
        self.assertFalse((self.root / "repo/a.txt").exists())
        self.run_cc(repo, "commit", "-m", "remove")
        self.assertEqual(self.run_cc(repo, "status", "-s"), "")

    def test_restore(self):
        repo = self.init()
        self.commit_file(repo, "a.txt", "a\n")
        self.write("repo/a.txt", "oops\n")
        self.run_cc(repo, "add", "a.txt")
        self.run_cc(repo, "restore", "--staged", "a.txt")
        self.assertEqual(self.run_cc(repo, "status", "-s"), " M a.txt\n")
        self.run_cc(repo, "restore", "a.txt")
        self.assertEqual(self.read("repo/a.txt"), "a\n")
        self.assertEqual(self.run_cc(repo, "status", "-s"), "")

    def test_binary_files(self):
        repo = self.init()
        self.commit_file(repo, "img.bin", b"\x00\x01\xff")
        self.commit_file(repo, "img.bin", b"\x00\x02\xff")
        self.assertIn("Binary files", self.run_cc(repo, "show"))
        self.run_cc(repo, "checkout", "HEAD~1")
        self.assertEqual((self.root / "repo/img.bin").read_bytes(), b"\x00\x01\xff")


class DiffTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()
        self.commit_file(self.repo, "a.txt", "one\ntwo\n")

    def test_work_tree_vs_index(self):
        self.write("repo/a.txt", "one\n2\n")
        out = self.run_cc(self.repo, "diff")
        self.assertIn("--- a/a.txt", out)
        self.assertIn("-two\n+2", out)
        self.run_cc(self.repo, "add", "a.txt")
        self.assertEqual(self.run_cc(self.repo, "diff"), "")
        self.assertIn("+2", self.run_cc(self.repo, "diff", "--staged"))

    def test_untracked_files_are_not_diffed(self):
        self.write("repo/new.txt", "x\n")
        self.assertEqual(self.run_cc(self.repo, "diff"), "")

    def test_between_revisions(self):
        self.commit_file(self.repo, "b.txt", "b\n")
        out = self.run_cc(self.repo, "diff", "HEAD~1", "HEAD")
        self.assertIn("--- /dev/null\n+++ b/b.txt", out)
        self.assertIn("+b", out)

    def test_show(self):
        self.write("repo/a.txt", "one\nTWO\n")
        self.run_cc(self.repo, "commit", "-am", "shout")
        out = self.run_cc(self.repo, "show")
        self.assertIn("    shout", out)
        self.assertIn("Changes: 1 new", out)
        self.assertIn("-two\n+TWO", out)

    def test_new_empty_file(self):
        self.commit_file(self.repo, "empty", "")
        self.assertIn("new empty file empty", self.run_cc(self.repo, "show"))


class BranchTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()
        self.commit_file(self.repo, "a.txt", "one\ntwo\nthree\n", "base")

    def test_branch_and_checkout(self):
        self.run_cc(self.repo, "branch", "feature")
        self.assertEqual(self.run_cc(self.repo, "branch"), "  feature\n* main\n")
        self.assertIn(
            "Switched to branch 'feature'",
            self.run_cc(self.repo, "checkout", "feature"),
        )
        self.commit_file(self.repo, "f.txt", "feature\n")
        self.run_cc(self.repo, "checkout", "main")
        self.assertFalse((self.root / "repo/f.txt").exists())
        self.run_cc(self.repo, "checkout", "feature")
        self.assertEqual(self.read("repo/f.txt"), "feature\n")

    def test_checkout_new_branch(self):
        out = self.run_cc(self.repo, "checkout", "-b", "topic", "HEAD")
        self.assertIn("Switched to a new branch 'topic'", out)

    def test_detached_checkout(self):
        self.commit_file(self.repo, "a.txt", "changed\n")
        self.assertIn("HEAD is now at", self.run_cc(self.repo, "checkout", "HEAD~1"))
        self.assertEqual(self.read("repo/a.txt"), "one\ntwo\nthree\n")
        self.assertIn("HEAD detached at", self.run_cc(self.repo, "status"))

    def test_checkout_refuses_uncommitted_changes(self):
        self.run_cc(self.repo, "branch", "other")
        self.write("repo/a.txt", "dirty\n")
        self.assertIn(
            "commit or restore", self.run_cc(self.repo, "checkout", "other", ok=False)
        )

    def test_checkout_refuses_to_overwrite_untracked_files(self):
        self.run_cc(self.repo, "checkout", "-b", "other")
        self.commit_file(self.repo, "b.txt", "tracked on other\n")
        self.run_cc(self.repo, "checkout", "main")
        self.write("repo/b.txt", "mine\n")
        self.assertIn(
            "untracked files would be overwritten",
            self.run_cc(self.repo, "checkout", "other", ok=False),
        )
        self.assertEqual(self.read("repo/b.txt"), "mine\n")

    def test_delete_branch(self):
        self.run_cc(self.repo, "checkout", "-b", "topic")
        self.commit_file(self.repo, "t.txt", "t\n")
        self.run_cc(self.repo, "checkout", "main")
        self.assertIn(
            "isn't merged", self.run_cc(self.repo, "branch", "-d", "topic", ok=False)
        )
        self.assertIn(
            "Deleted branch topic", self.run_cc(self.repo, "branch", "-D", "topic")
        )
        self.assertIn(
            "checked-out", self.run_cc(self.repo, "branch", "-d", "main", ok=False)
        )

    def test_tags(self):
        self.run_cc(self.repo, "tag", "v1")
        self.commit_file(self.repo, "a.txt", "changed\n")
        self.assertEqual(self.run_cc(self.repo, "tag"), "v1\n")
        self.assertIn("tag: v1", self.run_cc(self.repo, "log", "--oneline"))
        self.run_cc(self.repo, "checkout", "v1")
        self.assertEqual(self.read("repo/a.txt"), "one\ntwo\nthree\n")
        self.assertIn("already exists", self.run_cc(self.repo, "tag", "v1", ok=False))
        self.run_cc(self.repo, "tag", "-d", "v1")
        self.assertEqual(self.run_cc(self.repo, "tag"), "")

    def test_bad_names_and_revisions(self):
        self.run_cc(self.repo, "branch", "../escape", ok=False)
        self.assertIn(
            "unknown revision", self.run_cc(self.repo, "log", "nope", ok=False)
        )
        self.assertIn(
            "past the first commit", self.run_cc(self.repo, "log", "HEAD~5", ok=False)
        )


class MergeTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()
        self.commit_file(self.repo, "a.txt", "one\ntwo\nthree\nfour\n", "base")
        self.run_cc(self.repo, "branch", "topic")

    def diverge(
        self, main_text="ONE\ntwo\nthree\nfour\n", topic_text="one\ntwo\nthree\nFOUR\n"
    ):
        self.commit_file(self.repo, "a.txt", main_text, "main edit")
        self.run_cc(self.repo, "checkout", "topic")
        self.commit_file(self.repo, "a.txt", topic_text, "topic edit")
        self.run_cc(self.repo, "checkout", "main")

    def test_fast_forward(self):
        self.run_cc(self.repo, "checkout", "topic")
        self.commit_file(self.repo, "b.txt", "b\n")
        self.run_cc(self.repo, "checkout", "main")
        self.assertIn("Fast-forward", self.run_cc(self.repo, "merge", "topic"))
        self.assertEqual(self.read("repo/b.txt"), "b\n")
        self.assertIn("Already up to date", self.run_cc(self.repo, "merge", "topic"))

    def test_diverged_edits_merge_without_conflict(self):
        self.diverge()
        out = self.run_cc(self.repo, "merge", "topic")
        self.assertIn("Merged without conflicts", out)
        self.assertIn("Combined concurrent edits in:\n  a.txt", out)
        self.assertEqual(self.read("repo/a.txt"), "ONE\ntwo\nthree\nFOUR\n")
        log = self.run_cc(self.repo, "log")
        self.assertIn("Merge: ", log)
        self.assertIn("Changes: 0 new (merge)", self.run_cc(self.repo, "show"))
        self.assertEqual(self.run_cc(self.repo, "status", "-s"), "")

    def test_merge_of_separate_files_reports_no_overlap(self):
        self.commit_file(self.repo, "m.txt", "m\n")
        self.run_cc(self.repo, "checkout", "topic")
        self.commit_file(self.repo, "t.txt", "t\n")
        self.run_cc(self.repo, "checkout", "main")
        out = self.run_cc(self.repo, "merge", "topic")
        self.assertNotIn("Combined", out)
        self.assertEqual(self.read("repo/t.txt"), "t\n")

    def test_ff_only_and_no_ff(self):
        self.diverge()
        self.assertIn(
            "diverged", self.run_cc(self.repo, "merge", "--ff-only", "topic", ok=False)
        )
        self.run_cc(self.repo, "checkout", "-b", "behind", "HEAD~1")
        self.assertIn("Merged", self.run_cc(self.repo, "merge", "--no-ff", "main"))

    def test_merge_refuses_uncommitted_changes(self):
        self.diverge()
        self.write("repo/a.txt", "dirty\n")
        self.run_cc(self.repo, "merge", "topic", ok=False)

    def test_same_instance_by_two_paths(self):
        # main merges topic, and topic merges main: two merge commits with
        # different parents, one instance.
        self.diverge()
        self.run_cc(self.repo, "merge", "topic")
        main_merge = self.head(self.repo)
        self.run_cc(self.repo, "checkout", "topic")
        self.run_cc(self.repo, "merge", "main~1")
        topic_merge = self.head(self.repo)
        self.assertNotEqual(main_merge, topic_merge)
        self.assertEqual(self.read("repo/a.txt"), "ONE\ntwo\nthree\nFOUR\n")
        out = self.run_cc(self.repo, "instance")
        self.assertIn("reached by 2 commit(s)", out)
        self.assertIn(main_merge, out)
        self.assertIn(topic_merge, out)

    def test_verify_and_history(self):
        self.diverge()
        self.run_cc(self.repo, "merge", "topic")
        self.assertIn("ok: history builds instance", self.run_cc(self.repo, "verify"))
        full = self.run_cc(self.repo, "history").splitlines()
        self.assertEqual(len(full), 3)
        self.assertTrue(all("a.txt" in line for line in full))
        clocks = [int(line.split()[2]) for line in full]
        self.assertEqual(clocks, sorted(clocks))

    def test_minimal_history_skips_overwritten_changes(self):
        for text in ("x\n", "y\n", "z\n"):
            self.commit_file(self.repo, "scratch.txt", text)
        self.run_cc(self.repo, "rm", "scratch.txt")
        self.run_cc(self.repo, "commit", "-m", "drop scratch")
        full = self.run_cc(self.repo, "history").splitlines()
        minimal = self.run_cc(self.repo, "history", "--minimal").splitlines()
        self.assertEqual(len(full), 5)
        self.assertEqual(len(minimal), 1)
        self.assertIn("minimal history: 1 changes", self.run_cc(self.repo, "instance"))

    def test_cat_file(self):
        commit = self.head(self.repo)
        out = self.run_cc(self.repo, "cat-file", commit)
        self.assertIn('"message": "base"', out)
        repo = open_repo(self.root / self.repo)
        change = load_commit(repo.objects, head_commit(repo)).changes[0]
        out = self.run_cc(self.repo, "cat-file", change[:10])
        self.assertIn('"insert"', out)


class RemoteTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.run_cc("", "init", "--bare", "origin")
        self.run_cc("", "clone", "origin", "alice")
        self.commit_file("alice", "a.txt", "one\ntwo\nthree\nfour\n", "base")
        self.run_cc("alice", "push")
        self.run_cc("", "clone", "origin", "bob")

    def test_clone_checks_out_files(self):
        self.assertEqual(self.read("bob/a.txt"), "one\ntwo\nthree\nfour\n")
        self.assertIn("origin/main", self.run_cc("bob", "log", "--oneline"))
        self.assertEqual(self.run_cc("bob", "remote", "-v").split()[0], "origin")

    def test_clones_are_separate_replicas(self):
        replicas = {
            read_config(open_repo(self.root / name))["replica"]
            for name in ("alice", "bob")
        }
        self.assertEqual(len(replicas), 2)

    def test_concurrent_work_merges_on_pull(self):
        self.commit_file("alice", "a.txt", "ONE\ntwo\nthree\nfour\n", "alice")
        self.run_cc("alice", "push")
        self.commit_file("bob", "a.txt", "one\ntwo\nthree\nFOUR\n", "bob")
        self.assertIn(
            "pull (merges never conflict)", self.run_cc("bob", "push", ok=False)
        )
        self.assertIn("Merged without conflicts", self.run_cc("bob", "pull"))
        self.run_cc("bob", "push")
        self.assertIn("Fast-forward", self.run_cc("alice", "pull"))
        for name in ("alice", "bob"):
            self.assertEqual(self.read(f"{name}/a.txt"), "ONE\ntwo\nthree\nFOUR\n")
        self.assertEqual(self.head("alice"), self.head("bob"))

    def test_fetch_reports_moved_branches(self):
        self.commit_file("alice", "b.txt", "b\n")
        self.run_cc("alice", "push")
        self.assertIn("origin/main", self.run_cc("bob", "fetch"))
        self.assertEqual(self.run_cc("bob", "fetch"), "")
        self.assertFalse((self.root / "bob/b.txt").exists())

    def test_push_up_to_date(self):
        self.assertIn("Everything up to date", self.run_cc("bob", "push"))

    def test_push_new_branch(self):
        self.run_cc("alice", "checkout", "-b", "feature")
        self.commit_file("alice", "f.txt", "f\n")
        self.run_cc("alice", "push", "origin", "feature")
        self.run_cc("bob", "fetch")
        self.run_cc("bob", "checkout", "-b", "feature", "origin/feature")
        self.assertEqual(self.read("bob/f.txt"), "f\n")

    def test_push_to_checked_out_branch_is_refused(self):
        self.run_cc("bob", "remote", "add", "alice", "../alice")
        self.commit_file("bob", "b.txt", "b\n")
        self.assertIn(
            "checked out", self.run_cc("bob", "push", "alice", "main", ok=False)
        )

    def test_tags_are_fetched(self):
        self.run_cc("alice", "tag", "v1")
        self.run_cc("alice", "push")  # up to date; tags travel by fetch
        bare = open_repo(self.root / "origin")
        alice = open_repo(self.root / "alice")
        write_ref(bare, "refs/tags/v1", read_ref(alice, "refs/tags/v1"))
        self.run_cc("bob", "fetch")
        self.assertEqual(self.run_cc("bob", "tag"), "v1\n")

    def test_remotes_must_order_history_the_same_way(self):
        origin = open_repo(self.root / "origin")
        config = read_config(origin)
        config["order"] = "something-else"
        write_config(origin, config)
        self.assertIn("orders history", self.run_cc("bob", "fetch", ok=False))

    def test_remote_add_and_remove(self):
        self.run_cc("bob", "remote", "add", "alice", "../alice")
        self.assertEqual(self.run_cc("bob", "remote").split(), ["alice", "origin"])
        self.run_cc("bob", "fetch", "alice")
        self.assertIn("alice/main", self.run_cc("bob", "log", "--oneline"))
        self.run_cc("bob", "remote", "remove", "alice")
        self.assertEqual(self.run_cc("bob", "remote").split(), ["origin"])
        self.assertIn("usage", self.run_cc("bob", "remote", "add", "x", ok=False))

    def test_bare_repositories_have_no_work_tree(self):
        self.assertIn("bare", self.run_cc("origin", "status", ok=False))


if __name__ == "__main__":
    unittest.main()
