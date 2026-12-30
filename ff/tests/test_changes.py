"""cit changes, export, and replay: series of changes in a file."""

import json

from conflux.vcs import series as ser
from conflux.vcs.repo import open_repo
from test_vcs_cli import Sandbox


class ChangesTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()
        self.commit_file(self.repo, "f.txt", "one\ntwo\nthree\n", "add f")
        self.run_cc("", "clone", "repo", "other")
        self.commit_file(self.repo, "f.txt", "one\nTWO\nthree\nfour\n", "edit f")
        self.commit_file(self.repo, "g.txt", "g\n", "add g")
        self.file = str(self.root / "two.json")

    def test_changes_shows_the_last_n_newest_first(self):
        out = self.run_cc(self.repo, "changes", "-n", "2").splitlines()
        self.assertRegex(out[0], r"^[0-9a-f]{8}  .* tester\s+add g$")
        self.assertEqual(out[1].split(), ["+1", "-0", "g.txt"])
        self.assertIn("edit f", out[2])
        self.assertEqual(out[3].split(), ["+2", "-1", "f.txt"])
        self.assertEqual(len(out), 4)
        patch = self.run_cc(self.repo, "changes", "-n", "1", "-p")
        self.assertIn("+++ b/g.txt", patch)
        self.assertIn("add f", self.run_cc(self.repo, "changes", "HEAD~2"))

    def test_merges_are_not_changes(self):
        self.run_cc("other", "pull", "origin")
        self.commit_file("other", "h.txt", "h\n", "add h")
        self.run_cc(self.repo, "remote", "add", "o", "../other")
        self.run_cc(self.repo, "pull", "o")
        out = self.run_cc(self.repo, "changes", "-n", "1")
        self.assertIn("add h", out)

    def test_export_and_replay_onto_diverged_work(self):
        out = self.run_cc(self.repo, "export", self.file, "-n", "2")
        self.assertIn("saved 2 commit(s) (and 1 they build on)", out)
        saved = json.loads(self.read("two.json"))
        self.assertEqual([c["message"] for c in saved["commits"]], ["edit f", "add g"])
        self.commit_file("other", "f.txt", "zero\none\ntwo\nthree\n", "their edit")
        out = self.run_cc("other", "replay", self.file).splitlines()
        self.assertRegex(out[0], r"^replayed: [0-9a-f]{8} edit f -> [0-9a-f]{8}$")
        self.assertEqual(self.read("other/f.txt"), "zero\none\nTWO\nthree\nfour\n")
        self.assertEqual(self.read("other/g.txt"), "g\n")
        log = self.run_cc("other", "log", "--oneline").splitlines()
        self.assertEqual(
            [line.split(" ", 1)[1].split(") ")[-1] for line in log[:3]],
            ["add g", "edit f", "their edit"],
        )
        self.assertIn("Author: tester", self.run_cc("other", "log", "-n", "1"))
        self.assertIn("ok", self.run_cc("other", "verify"))
        # Replaying again changes nothing.
        again = self.run_cc("other", "replay", self.file)
        self.assertEqual(again.count("skipped:"), 2)

    def test_replay_brings_what_it_builds_on(self):
        self.run_cc(self.repo, "export", self.file, "HEAD~1")  # just "edit f"
        self.init("empty")
        out = self.run_cc("empty", "replay", self.file)
        self.assertIn("(+1 it builds on)", out)
        self.assertEqual(self.read("empty/f.txt"), "one\nTWO\nthree\nfour\n")
        self.assertIn("ok", self.run_cc("empty", "verify"))

    def test_replay_onto_the_same_base_rebuilds_the_same_commits(self):
        self.run_cc(self.repo, "export", self.file, "-n", "2")
        self.run_cc("other", "replay", self.file)
        self.assertEqual(self.head("other"), self.head(self.repo))

    def test_builders_through_a_squash(self):
        self.commit_file(self.repo, "f.txt", "one\nTWO\nthree\nfour\nfive\n", "more")
        self.run_cc(self.repo, "squash", "HEAD~3")  # line ids survive the squash
        self.commit_file(self.repo, "f.txt", "one\nTWO\n3\nfour\nfive\n", "three")
        self.run_cc(self.repo, "export", self.file)
        series = ser.loads(self.read("two.json"))
        self.assertEqual(len(series.builders), 2)  # "add f" and the squash
        self.init("empty")
        self.run_cc("empty", "replay", self.file)
        self.assertEqual(self.read("empty/f.txt"), "one\nTWO\n3\nfour\nfive\n")

    def test_replay_is_journaled_and_undone(self):
        self.run_cc(self.repo, "export", self.file, "-n", "2")
        before = self.head("other")
        self.run_cc("other", "replay", self.file)
        self.assertIn("replay", self.run_cc("other", "journal"))
        self.run_cc("other", "undo")
        self.assertEqual(self.head("other"), before)
        self.assertFalse((self.root / "other/g.txt").exists())

    def test_export_to_stdout(self):
        out = self.run_cc(self.repo, "export", "-", "-n", "3")
        series = ser.loads(out)
        self.assertEqual(
            [e.subject for e in series.entries], ["add f", "edit f", "add g"]
        )

    def test_errors(self):
        self.assertIn("not stdin", self.run_cc(self.repo, "replay", "-", ok=False))
        self.assertIn(
            "can't read", self.run_cc(self.repo, "replay", "no.json", ok=False)
        )
        self.write("repo/bad.json", '{"format": "cit-changes", "version": 9}')
        self.assertIn(
            "version 9", self.run_cc(self.repo, "replay", "bad.json", ok=False)
        )
        self.write("repo/bad.json", "not json")
        self.assertIn(
            "bad.json:", self.run_cc(self.repo, "replay", "bad.json", ok=False)
        )
        self.run_cc(self.repo, "export", self.file)
        saved = json.loads(self.read("two.json"))
        cid = next(iter(saved["changes"]))
        saved["changes"][cid]["payload"] = '{"files": {}}'
        self.write("two.json", json.dumps(saved))
        err = self.run_cc("other", "replay", self.file, ok=False)
        self.assertIn("doesn't match its id", err)
        self.run_cc(self.repo, "export", self.file)
        self.write("other/f.txt", "dirty\n")
        err = self.run_cc("other", "replay", self.file, ok=False)
        self.assertIn("can't replay", err)
        self.init("empty")
        self.assertIn(
            "HEAD has no commits", self.run_cc("empty", "export", "x", ok=False)
        )

    def test_missing_builder_is_reported(self):
        series = ser.take(open_repo(self.root / self.repo), "HEAD~1", 1)
        stripped = ser.Series(
            series.entries,
            {c: series.changes[c] for c in series.entries[0].changes},
        )
        self.init("empty")
        with self.assertRaises(ser.RepoError) as caught:
            ser.replay(open_repo(self.root / "empty"), stripped)
        self.assertIn(
            "which neither this repository nor the file has", str(caught.exception)
        )
