"""Blame and squash: line origins, and one change that does a run's work."""

import random
import unittest

from conflux.vcs import commands as cmd
from conflux.vcs.repo import RepoError, head_commit, init_repo, order_of, resolve
from fancy_data_store.files import Line, insert_with_ids, render
from fancy_data_store.history import tree_at
from fancy_data_store.objects import load_commit
from test_vcs_cli import Sandbox


class InsertWithIdsTests(unittest.TestCase):
    def lines(self, *ids):
        return tuple(Line(i, i) for i in ids)

    def ids(self, lines):
        return [line.id for line in lines]

    def test_inserts_a_chain_after_the_anchor(self):
        out = insert_with_ids(self.lines("a", "b"), "a", ["x", "y"], ["x", "y"])
        self.assertEqual(self.ids(out), ["a", "x", "y", "b"])

    def test_at_the_start(self):
        out = insert_with_ids(self.lines("a"), None, ["x"], ["x"])
        self.assertEqual(self.ids(out), ["x", "a"])

    def test_applying_twice_changes_nothing(self):
        once = insert_with_ids(self.lines("a", "b"), "a", ["x", "y"], ["x", "y"])
        self.assertEqual(insert_with_ids(once, "a", ["x", "y"], ["x", "y"]), once)

    def test_existing_lines_stay_and_the_chain_follows_them(self):
        lines = self.lines("a", "q", "x", "b")
        out = insert_with_ids(lines, "a", ["x", "y"], ["x", "y"])
        self.assertEqual(self.ids(out), ["a", "q", "x", "y", "b"])


class Repo(Sandbox):
    """A repository driven through the command functions, with authors."""

    def setUp(self):
        super().setUp()
        self.repo = init_repo(self.root / "r")
        self.clock = 100

    def put(self, files, author="ann", message=None):
        for path, text in files.items():
            target = self.repo.root / path
            if text is None:
                target.unlink(missing_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text if isinstance(text, bytes) else text.encode())
        cmd.add(self.repo, ["."])
        self.clock += 1
        message = message or f"{author} {sorted(files)}"
        return cmd.commit(self.repo, message, author=author, time=self.clock)

    def blame(self, path, rev="HEAD"):
        return cmd.blame_file(self.repo, path, rev)

    def authors(self, path, rev="HEAD"):
        return [(b.text, b.origin.author) for b in self.blame(path, rev)]

    def squash(self, base, strategy="blame"):
        self.clock += 1
        return cmd.squash(
            self.repo, base, author="sq", time=self.clock, strategy=strategy
        )

    def files(self, rev="HEAD"):
        tip = resolve(self.repo, rev)
        return render(tree_at(self.repo.objects, tip, order_of(self.repo)))

    def merge(self, rev):
        self.clock += 1
        return cmd.merge(self.repo, rev, author="m", time=self.clock)


class BlameTests(Repo):
    def test_each_line_names_its_author(self):
        self.put({"f": "one\ntwo\nthree\n"}, "ann")
        self.put({"f": "one\nTWO\nthree\nfour\n"}, "bo")
        self.assertEqual(
            self.authors("f"),
            [("one", "ann"), ("TWO", "bo"), ("three", "ann"), ("four", "bo")],
        )
        blamed = self.blame("f")
        self.assertEqual([b.number for b in blamed], [1, 2, 3, 4])
        self.assertEqual(blamed[1].commit, head_commit(self.repo))
        self.assertEqual(blamed[1].change, blamed[1].origin.change)

    def test_older_revision(self):
        first = self.put({"f": "a\n"}, "ann")
        self.put({"f": "b\n"}, "bo")
        self.assertEqual(self.authors("f", first), [("a", "ann")])

    def test_merged_lines_keep_their_authors(self):
        self.put({"f": "1\n2\n3\n"}, "ann")
        cmd.create_branch(self.repo, "side")
        self.put({"f": "1\n2\n3\nmain\n"}, "bo")
        cmd.checkout(self.repo, "side")
        self.put({"f": "side\n1\n2\n3\n"}, "cy")
        self.merge("main")
        self.assertEqual(
            self.authors("f"),
            [("side", "cy"), ("1", "ann"), ("2", "ann"), ("3", "ann"), ("main", "bo")],
        )

    def test_binary_files_are_blamed_whole(self):
        self.put({"b": b"\x00one"}, "ann")
        self.put({"b": b"\x00two"}, "bo")
        [line] = self.blame("b")
        self.assertEqual(
            (line.number, line.text, line.origin.author), (0, "(binary)", "bo")
        )

    def test_missing_file(self):
        self.put({"f": "x\n"})
        with self.assertRaises(RepoError):
            self.blame("nope")


class SquashTests(Repo):
    def setUp(self):
        super().setUp()
        self.base = self.put({"f": "one\ntwo\nthree\n"}, "ann", "base")
        self.put({"f": "one\nTWO\nthree\nfour\n"}, "bo")
        self.put({"f": "one\nTWO\nthree\nfour\nscratch\n", "tmp": "t\n"}, "cy")
        self.head = self.put({"f": "zero\none\nTWO\nthree\nfour\n", "tmp": None}, "di")
        self.original = self.files()
        cmd.create_branch(self.repo, "unsquashed")

    def check_squash(self, strategy):
        result = self.squash(self.base, strategy)
        commit = load_commit(self.repo.objects, head_commit(self.repo))
        self.assertEqual(commit.parents, (self.base,))
        self.assertEqual(len(commit.changes), 1)
        self.assertEqual(result.squashed, 3)
        self.assertEqual(self.files(), self.original)
        old = load_commit(self.repo.objects, self.head)
        self.assertEqual(commit.instance, old.instance)  # same instance
        self.assertEqual(cmd.verify(self.repo, "HEAD")[0], commit.instance)
        self.assertTrue(cmd.status(self.repo).clean)
        self.assertIn("* bo", commit.message)

    def test_blame_strategy(self):
        self.check_squash("blame")
        self.assertEqual(
            self.authors("f"),
            [
                ("zero", "di"),
                ("one", "ann"),
                ("TWO", "bo"),
                ("three", "ann"),
                ("four", "bo"),
            ],
        )
        carried = self.blame("f")[0]
        self.assertNotEqual(carried.change, carried.origin.change)
        self.assertEqual(carried.commit, head_commit(self.repo))

    def test_diff_strategy(self):
        self.check_squash("diff")
        self.assertEqual(
            self.authors("f"),
            [
                ("zero", "sq"),
                ("one", "ann"),
                ("TWO", "sq"),
                ("three", "ann"),
                ("four", "sq"),
            ],
        )

    def test_blame_squash_merges_with_the_original_history(self):
        self.squash(self.base, "blame")
        self.merge("unsquashed")
        self.assertEqual(self.files(), self.original)

    def test_diff_squash_duplicates_when_merged_with_the_original(self):
        self.squash(self.base, "diff")
        self.merge("unsquashed")
        self.assertEqual(self.files()["f"].decode().count("zero"), 2)

    def test_blame_squash_merges_with_work_based_on_a_squashed_commit(self):
        # Someone branched at "bo", before "cy" added and "di" deleted
        # "scratch", and edited near lines the run wrote.
        cmd.checkout(self.repo, "unsquashed~2", new_branch="early")
        self.put({"f": "one\nTWO\nnew\nthree\nfour\n"}, "eve")
        cmd.checkout(self.repo, "unsquashed")
        self.merge("early")
        expected = self.files()
        cmd.checkout(self.repo, "main")
        self.squash(self.base, "blame")
        self.merge("early")
        self.assertEqual(self.files(), expected)
        self.assertNotIn(b"scratch", self.files()["f"])

    def test_squashing_a_squash_keeps_the_first_authors(self):
        self.squash(resolve(self.repo, "HEAD~2"))
        self.squash(self.base)
        self.assertEqual(self.authors("f")[2], ("TWO", "bo"))
        self.assertEqual(self.files(), self.original)

    def test_bad_ranges(self):
        with self.assertRaises(RepoError):
            self.squash("HEAD")
        cmd.checkout(self.repo, self.base, new_branch="other")
        self.put({"g": "g\n"})
        with self.assertRaises(RepoError):
            self.squash("unsquashed")


class SquashEdgeTests(Repo):
    def assert_both_strategies_rebuild(self, base, branch="main"):
        original = self.files()
        for strategy in ("blame", "diff"):
            cmd.checkout(self.repo, branch)
            cmd.checkout(self.repo, branch, new_branch=f"try-{strategy}")
            self.squash(base, strategy)
            self.assertEqual(self.files(), original, strategy)
            if strategy == "blame":
                self.merge(branch)
                self.assertEqual(self.files(), original, "blame union")

    def test_binary_removed_created_and_recreated_files(self):
        base = self.put({"keep": "k\n", "gone": "g\n", "flip": "text\n"})
        self.put({"gone": None, "new": "n\n", "flip": b"\x00bin", "blob": b"\x00a"})
        self.put({"blob": b"\x00b", "flip": "text again\n", "brief": "b\n"})
        self.put({"brief": None, "gone": "back\n"})
        self.assert_both_strategies_rebuild(base)

    def test_runs_with_merges_inside(self):
        base = self.put({"f": "1\n2\n3\n"})
        cmd.create_branch(self.repo, "side")
        self.put({"f": "1\n2\n3\nmain\n"}, "bo")
        cmd.checkout(self.repo, "side")
        self.put({"f": "0\n1\n2\n3\n"}, "cy")
        cmd.checkout(self.repo, "main")
        self.merge("side")
        self.put({"f": "0\n1\nTWO\n3\nmain\n"}, "di")
        self.assert_both_strategies_rebuild(base)
        cmd.checkout(self.repo, "try-blame")
        self.assertEqual(
            [a for _, a in self.authors("f")], ["cy", "ann", "di", "ann", "bo"]
        )

    def test_random_histories(self):
        rng = random.Random(7)
        words = ["alpha", "beta", "gamma", "delta", "eps"]

        def text():
            return "".join(f"{rng.choice(words)}\n" for _ in range(rng.randint(0, 6)))

        base = self.put({"a": text(), "b": text()})
        for _ in range(8):
            files = {p: (text() if rng.random() < 0.8 else None) for p in "abc"}
            try:
                self.put(files, rng.choice(["bo", "cy", "di"]))
            except RepoError:  # nothing changed
                pass
        self.assert_both_strategies_rebuild(base)


class CliTests(Sandbox):
    def test_blame_and_squash_commands(self):
        repo = self.init()
        self.commit_file(repo, "f.txt", "one\n", "base")
        self.run_cc(repo, "tag", "base")
        self.commit_file(repo, "f.txt", "one\ntwo\n", "add two")
        self.commit_file(repo, "f.txt", "one\ntwo\nthree\n", "add three")
        lines = self.run_cc(repo, "blame", "f.txt").splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("(tester", lines[0])
        out = self.run_cc(repo, "squash", "base")
        self.assertIn("Squashed 2 changes (blame)", out)
        self.assertEqual(len(self.run_cc(repo, "log", "--oneline").splitlines()), 2)
        self.assertIn("<-", self.run_cc(repo, "blame", "f.txt").splitlines()[2])
        err = self.run_cc(repo, "squash", "HEAD", ok=False)
        self.assertIn("must come before", err)
        # A squash is journaled, and undoing it brings the commits back.
        self.run_cc(repo, "undo")
        self.assertEqual(len(self.run_cc(repo, "log", "--oneline").splitlines()), 3)
        self.run_cc(repo, "squash", "base", "--strategy", "diff", "-m", "one commit")
        self.assertIn("one commit", self.run_cc(repo, "log", "--oneline"))


if __name__ == "__main__":
    unittest.main()
