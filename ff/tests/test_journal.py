"""The journal and undo: Versioned's undo and memo, and `cc journal` / `cc undo`."""

import shutil
import unittest

from fancy_types.change import Change
from fancy_types.versioned import Memo, Versioned
from test_vcs_cli import Sandbox


def log_of(calls=None, **options):
    """A Versioned list whose edits are ("add", x) or ("undo", hash)."""

    def apply(state, edit):
        if calls is not None:
            calls.append(edit)
        return [*state, edit[1]]

    return Versioned(
        [],
        encode=lambda e: repr(e).encode(),
        decode=lambda p: eval(p.decode()),
        apply=apply,
        undoes=lambda e: e[1] if e[0] == "undo" else None,
        **options,
    )


class ActiveTests(unittest.TestCase):
    """What applies once undos are taken into account (the core log's)."""

    def setUp(self):
        self.log = log_of()
        self.changes = [
            self.log.write_edit(("add", n), replica="r") for n in range(1, 5)
        ]

    def undo(self, target):
        return self.log.write_edit(("undo", target), replica="r")

    def added(self):
        return [eval(c.payload.decode())[1] for c in self.log.applied_changes()]

    def test_no_undos(self):
        self.assertEqual(self.added(), [1, 2, 3, 4])

    def test_undo_cancels_its_target(self):
        self.undo(self.changes[1])
        self.assertEqual(self.added(), [1, 3, 4])

    def test_undoing_an_undo_redoes(self):
        first = self.undo(self.changes[1])
        second = self.undo(first)
        self.assertEqual(self.added(), [1, 2, 3, 4])
        self.assertEqual(self.log.undone_hashes(), {first})
        self.undo(second)
        self.assertEqual(self.added(), [1, 3, 4])

    def test_undo_of_a_later_change_is_ignored(self):
        early = Change(0, "r", repr(("undo", self.changes[2])).encode())
        self.log.merge_changes([early])
        self.assertEqual(self.added(), [1, 2, 3, 4])


class VersionedUndoTests(unittest.TestCase):
    def test_value_skips_undone(self):
        log = log_of()
        log.write_edit(("add", 1), replica="a")
        two = log.write_edit(("add", 2), replica="a")
        log.write_edit(("add", 3), replica="a")
        undo = log.write_edit(("undo", two), replica="a")
        self.assertEqual(log.value, [1, 3])
        self.assertEqual(log.undone_hashes(), {two})
        log.write_edit(("undo", undo), replica="a")
        self.assertEqual(log.value, [1, 2, 3])

    def test_undos_merge_between_replicas(self):
        a, b = log_of(), log_of()
        one = a.write_edit(("add", 1), replica="a")
        b.merge_changes(a.changes())
        b.write_edit(("undo", one), replica="b")
        a.sync_changes(b)
        self.assertEqual(a.value, b.value)
        self.assertEqual(a.value, [])

    def test_memo_applies_each_step_once(self):
        calls = []
        log = log_of(calls, memo=Memo(key=tuple))
        for n in range(3):
            log.write_edit(("add", n), replica="a")
        self.assertEqual(log.value, [0, 1, 2])
        self.assertEqual(log.value, [0, 1, 2])
        self.assertEqual(len(calls), 3)

    def test_written_results_are_not_recomputed(self):
        calls = []
        log = log_of(calls, memo=Memo(key=tuple))
        one = log.write_edit(("add", 1), replica="a")
        log.memo.remember_result([], one, [1])
        two = log.write_edit(("add", 2), replica="a")
        log.memo.remember_result([1], two, [1, 2])
        self.assertEqual(log.value, [1, 2])
        self.assertEqual(calls, [])

    def test_undo_reruns_only_what_follows(self):
        calls = []
        log = log_of(calls, memo=Memo(key=tuple))
        hashes = [log.write_edit(("add", n), replica="a") for n in range(4)]
        _ = log.value
        calls.clear()
        log.write_edit(("undo", hashes[1]), replica="a")
        self.assertEqual(log.value, [0, 2, 3])
        self.assertEqual(calls, [("add", 2), ("add", 3)])

    def test_results_carry_over(self):
        calls = []
        log = log_of(calls, memo=Memo(key=tuple))
        log.write_edit(("add", 1), replica="a")
        _ = log.value
        copy = log_of(calls, memo=Memo(tuple, dict(log.memo.results)))
        copy.merge_changes(log.changes())
        self.assertEqual(copy.value, [1])
        self.assertEqual(len(calls), 1)

    def test_trace(self):
        log = log_of()
        log.write_edit(("add", 1), replica="a")
        log.write_edit(("add", 2), replica="a")
        self.assertEqual(
            [(b, a) for _, b, a in log.trace_changes()], [([], [1]), ([1], [1, 2])]
        )


class JournalTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()

    def journal(self):
        return self.run_cc(self.repo, "journal").splitlines()

    def number(self, text):
        """The journal number of the last entry for `text`."""
        line = [line for line in self.journal() if line.split("  (")[0].endswith(text)][
            -1
        ]
        return line.split()[0].rstrip("x")

    def log(self):
        return self.run_cc(self.repo, "log", "--oneline")

    def test_records_every_command(self):
        self.commit_file(self.repo, "a.txt", "1\n", "first")
        self.run_cc(self.repo, "status")
        self.run_cc(self.repo, "checkout", "nope", ok=False)
        lines = self.journal()
        self.assertTrue(lines[0].endswith("init"))
        self.assertIn("changed outside cc: a.txt", lines[1])
        self.assertTrue(lines[2].endswith("add a.txt"))
        self.assertTrue(lines[3].endswith("commit -m first"))
        self.assertTrue(lines[4].endswith("status"))
        self.assertTrue(lines[5].endswith("checkout nope  (failed)"))

    def test_records_the_directory(self):
        self.commit_file(self.repo, "c.txt", "c\n", "first")
        self.run_cc(self.repo, "tag", "t")
        self.write(f"{self.repo}/sub/a.txt", "1\n")
        self.run_cc(f"{self.repo}/sub", "add", "a.txt")
        self.run_cc(self.repo, "commit", "-m", "in sub")
        out = self.run_cc(self.repo, "undo", self.number("tag t"))
        # "add a.txt" only works when re-run from sub/.
        self.assertIn("re-ran: add a.txt", out)
        self.assertIn("in sub", self.log())
        self.assertEqual(self.run_cc(self.repo, "tag"), "")

    def test_undo_last_commit(self):
        self.commit_file(self.repo, "a.txt", "1\n", "first")
        self.commit_file(self.repo, "a.txt", "2\n", "second")
        out = self.run_cc(self.repo, "undo")
        self.assertIn("Undid", out)
        self.assertIn("commit -m second", out)
        self.assertNotIn("second", self.log())
        # Like a soft reset: the file and the staged copy keep the edit.
        self.assertEqual(self.read(f"{self.repo}/a.txt"), "2\n")
        self.assertIn("M  a.txt", self.run_cc(self.repo, "status", "-s"))

    def test_undo_skips_read_only_commands(self):
        self.commit_file(self.repo, "a.txt", "1\n", "first")
        self.run_cc(self.repo, "log")
        self.run_cc(self.repo, "branch")
        self.assertIn("commit -m first", self.run_cc(self.repo, "undo"))

    def test_undo_a_middle_command_replays_the_rest(self):
        self.commit_file(self.repo, "a.txt", "1\n", "first")
        self.run_cc(self.repo, "checkout", "-b", "topic")
        self.commit_file(self.repo, "b.txt", "b\n", "on topic")
        out = self.run_cc(self.repo, "undo", self.number("checkout -b topic"))
        self.assertIn("re-ran: commit -m 'on topic'", out)
        self.assertIn("HEAD -> main", self.log())
        self.assertIn("on topic", self.log())
        self.assertEqual(self.run_cc(self.repo, "branch"), "* main\n")

    def test_undo_restores_the_work_tree(self):
        self.commit_file(self.repo, "a.txt", "1\n", "first")
        self.commit_file(self.repo, "a.txt", "2\n", "second")
        self.run_cc(self.repo, "checkout", "HEAD~1")
        self.assertEqual(self.read(f"{self.repo}/a.txt"), "1\n")
        self.run_cc(self.repo, "undo")
        self.assertEqual(self.read(f"{self.repo}/a.txt"), "2\n")
        self.assertIn("On branch main", self.run_cc(self.repo, "status"))

    def test_undo_that_breaks_a_later_command_changes_nothing(self):
        self.commit_file(self.repo, "a.txt", "1\n", "first")
        self.run_cc(self.repo, "branch", "topic")
        self.run_cc(self.repo, "checkout", "topic")
        self.commit_file(self.repo, "a.txt", "2\n", "second")
        before = self.log()
        err = self.run_cc(self.repo, "undo", self.number("branch topic"), ok=False)
        self.assertIn("would now fail", err)
        self.assertEqual(self.log(), before)
        self.assertEqual(self.read(f"{self.repo}/a.txt"), "2\n")
        failed = [line for line in self.journal() if "undo" in line]
        self.assertTrue(failed[-1].endswith("(failed)"))

    def test_commit_left_empty_by_an_undo_is_skipped(self):
        self.commit_file(self.repo, "a.txt", "1\n", "first")
        self.commit_file(self.repo, "a.txt", "2\n", "second")
        self.run_cc(self.repo, "undo", self.number("changed outside cc: a.txt"))
        self.assertEqual(self.read(f"{self.repo}/a.txt"), "1\n")
        self.assertNotIn("second", self.log())
        self.assertEqual(self.run_cc(self.repo, "status", "-s"), "")

    def test_redo_by_undoing_the_undo(self):
        self.commit_file(self.repo, "a.txt", "1\n", "first")
        self.commit_file(self.repo, "a.txt", "2\n", "second")
        before = self.log()
        self.run_cc(self.repo, "undo")
        undo = self.number(f"undo {self.number('commit -m second')}")
        out = self.run_cc(self.repo, "undo", undo)
        self.assertNotIn("re-ran", out)  # every step's result was remembered
        self.assertEqual(self.log(), before)
        lines = self.journal()
        self.assertTrue(lines[int(undo)].split()[0].endswith("x"))  # the undo
        self.assertNotIn("undone", lines[int(undo) - 2])  # the commit, live again

    def test_undo_marks_and_refusals(self):
        self.commit_file(self.repo, "a.txt", "1\n", "first")
        commit = self.number("commit -m first")
        self.run_cc(self.repo, "undo", commit)
        line = [line for line in self.journal() if line.endswith(")")][0]
        self.assertTrue(line.split()[0].endswith("x"))
        self.assertIn(
            "already undone", self.run_cc(self.repo, "undo", commit, ok=False)
        )
        self.assertIn(
            "no journal entry", self.run_cc(self.repo, "undo", "999", ok=False)
        )
        status = self.number("journal")
        self.assertIn(
            "changed nothing", self.run_cc(self.repo, "undo", status, ok=False)
        )

    def test_nothing_to_undo(self):
        self.assertIn("nothing to undo", self.run_cc(self.repo, "undo", ok=False))

    def test_hand_edits_can_be_undone(self):
        self.commit_file(self.repo, "a.txt", "1\n", "first")
        self.write(f"{self.repo}/a.txt", "oops\n")
        self.run_cc(self.repo, "status")
        self.run_cc(self.repo, "undo", self.number("changed outside cc: a.txt"))
        self.assertEqual(self.read(f"{self.repo}/a.txt"), "1\n")

    def test_journal_survives_reopening(self):
        self.commit_file(self.repo, "a.txt", "1\n", "first")
        self.assertEqual(self.journal()[-1].split()[-1], "first")


class RemoteJournalTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.run_cc("", "init", "--bare", "origin")
        self.run_cc("", "clone", "origin", "alice")
        self.commit_file("alice", "a.txt", "1\n", "first")
        self.run_cc("alice", "push")
        self.run_cc("", "clone", "origin", "bob")

    def test_clone_is_the_first_entry(self):
        first = self.run_cc("bob", "journal").splitlines()[0]
        self.assertTrue(first.split()[0] == "0" and "clone origin bob" in first)

    def test_replay_never_contacts_the_remote(self):
        self.commit_file("alice", "a.txt", "2\n", "alice two")
        self.run_cc("alice", "push")
        self.run_cc("bob", "tag", "mark")
        self.commit_file("bob", "b.txt", "b\n", "bob one")
        self.run_cc("bob", "pull")
        shutil.rmtree(self.root / "origin")
        journal = self.run_cc("bob", "journal").splitlines()
        tag = [line for line in journal if line.endswith("tag mark")][0].split()[0]
        out = self.run_cc("bob", "undo", tag)
        self.assertIn("re-ran: pull", out)
        log = self.run_cc("bob", "log", "--oneline")
        self.assertIn("alice two", log)
        self.assertIn("bob one", log)
        self.assertNotIn("mark", log)
        self.assertEqual(self.read("bob/a.txt"), "2\n")

    def test_pushes_from_elsewhere_are_outside_changes(self):
        self.commit_file("alice", "a.txt", "2\n", "two")
        self.run_cc("alice", "push")
        journal = self.run_cc("origin", "journal")
        self.assertIn("changed outside cc: refs/heads/main", journal)


if __name__ == "__main__":
    unittest.main()
