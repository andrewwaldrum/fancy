"""cc serve, cc sync, and the repository lock."""

import io
import os
import threading
import time
import unittest
from unittest import mock

from conflux.vcs import serve as srv
from conflux.vcs.cli import run_captured
from conflux.vcs.repo import RepoError, locked, open_repo
from test_vcs_cli import Sandbox


class ServeSandbox(Sandbox):
    def server(self, name, *remotes, settle=1.0):
        repo = open_repo(self.root / name)
        options = srv.ServeOptions(settle=settle, remotes=remotes, sync_every=0)
        return srv.start(repo, options, lambda argv: run_captured(repo.root, argv), 0)

    def head(self, name):
        return self.run_cc(name, "log", "--oneline", "-n", "1").split()[0]

    def subjects(self, name):
        return [
            line.split(") ")[-1] if ") " in line else line.split(" ", 1)[1]
            for line in self.run_cc(name, "log", "--oneline").splitlines()
        ]


class SaveTests(ServeSandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()
        self.s = self.server(self.repo)

    def test_saves_once_files_settle(self):
        self.write(f"{self.repo}/a.txt", "1\n")
        self.assertTrue(srv.tick(self.s, 1.0))
        self.assertEqual(self.s.pending, {"a.txt"})
        srv.tick(self.s, 1.5)  # still settling
        self.assertIn("no commits", self.run_cc(self.repo, "log", ok=False))
        srv.tick(self.s, 2.0)
        self.assertEqual(self.subjects(self.repo), ["save a.txt"])
        self.assertEqual(self.s.pending, set())
        srv.tick(self.s, 3.0)  # notices the test's own `cc log`
        self.assertFalse(srv.tick(self.s, 4.0))

    def test_saves_deletes_and_new_files(self):
        self.write(f"{self.repo}/a.txt", "1\n")
        srv.tick(self.s, 1)
        srv.tick(self.s, 3)
        os.remove(self.root / self.repo / "a.txt")
        self.write(f"{self.repo}/b/c.txt", "c\n")
        srv.tick(self.s, 4)
        srv.tick(self.s, 6)
        self.assertEqual(self.subjects(self.repo)[0], "save a.txt, b/c.txt")
        self.assertEqual(self.run_cc(self.repo, "status", "-s"), "")

    def test_files_that_never_settle_are_saved_after_max_wait(self):
        for now in range(1, 40):
            self.write(f"{self.repo}/log.txt", "x\n" * now)
            srv.tick(self.s, now)
        self.assertIn("save log.txt", self.run_cc(self.repo, "log", "--oneline"))

    def test_changes_from_before_serving_are_saved(self):
        self.write(f"{self.repo}/old.txt", "x\n")
        s = self.server(self.repo)
        srv.tick(s, 2)
        self.assertEqual(self.subjects(self.repo), ["save old.txt"])

    def test_ignored_files_are_not_saved(self):
        self.write(f"{self.repo}/.ccignore", "*.tmp\n")
        self.write(f"{self.repo}/x.tmp", "x\n")
        srv.tick(self.s, 1)
        srv.tick(self.s, 3)
        self.assertEqual(self.subjects(self.repo), ["save .ccignore"])

    def test_typed_commands(self):
        self.write(f"{self.repo}/a.txt", "1\n")
        srv.tick(self.s, 1)
        srv.tick(self.s, 3)
        self.assertTrue(srv.handle(self.s, "cc log --oneline"))
        self.assertIn("save a.txt", self.s.output)
        srv.handle(self.s, "nonsense")
        self.assertIn("invalid choice", self.s.output)
        srv.handle(self.s, "serve")
        self.assertIn("already serving", self.s.output)
        srv.handle(self.s, "help")
        self.assertIn("quit", self.s.output)
        self.assertFalse(srv.handle(self.s, "quit"))

    def test_commands_that_change_files_are_not_saved_again(self):
        self.write(f"{self.repo}/a.txt", "1\n")
        srv.tick(self.s, 1)
        srv.tick(self.s, 3)
        self.write(f"{self.repo}/a.txt", "2\n")
        srv.tick(self.s, 4)
        srv.tick(self.s, 6)
        srv.handle(self.s, "checkout HEAD~1")
        self.assertEqual(self.read(f"{self.repo}/a.txt"), "1\n")
        self.assertFalse(srv.tick(self.s, 10))
        self.assertEqual(self.s.pending, set())

    def test_edits_made_while_a_command_runs_are_kept(self):
        self.write(f"{self.repo}/a.txt", "1\n")
        srv.tick(self.s, 1)
        srv.tick(self.s, 3)
        self.write(f"{self.repo}/a.txt", "1\n2\n")
        srv.handle(self.s, "log")  # runs before the server noticed the edit
        self.assertEqual(self.s.pending, {"a.txt"})
        srv.tick(self.s, 5)
        self.assertEqual(self.subjects(self.repo)[0], "save a.txt")
        self.assertEqual(len(self.subjects(self.repo)), 2)

    def test_undo_takes_back_a_save_and_its_edit(self):
        self.write(f"{self.repo}/a.txt", "1\n")
        srv.tick(self.s, 1)
        srv.tick(self.s, 3)
        self.write(f"{self.repo}/a.txt", "2\n")
        srv.tick(self.s, 4)
        srv.tick(self.s, 6)
        srv.handle(self.s, "undo")
        self.assertIn("changed outside cc: a.txt", self.s.output)
        self.assertEqual(self.read(f"{self.repo}/a.txt"), "1\n")
        self.assertEqual(self.subjects(self.repo), ["save a.txt"])
        srv.tick(self.s, 10)
        self.assertFalse(srv.tick(self.s, 11))

    def test_other_terminals_are_noticed(self):
        self.write(f"{self.repo}/a.txt", "1\n")
        srv.tick(self.s, 1)
        srv.tick(self.s, 3)
        srv.tick(self.s, 4)
        time.sleep(0.01)
        self.run_cc(self.repo, "tag", "v1")
        self.assertTrue(srv.tick(self.s, 5))

    def test_stop_saves_pending_edits(self):
        self.write(f"{self.repo}/a.txt", "1\n")
        srv.tick(self.s, 1)
        srv.stop(self.s)
        self.assertEqual(self.subjects(self.repo), ["save a.txt"])

    def test_screen(self):
        self.write(f"{self.repo}/a.txt", "1\n")
        srv.tick(self.s, 1)
        text = srv.screen(self.s)
        for heading in ("Files", "Revisions", "Journal", "Events"):
            self.assertIn(heading, text)
        self.assertIn("saving soon: a.txt", text)
        srv.tick(self.s, 3)
        self.assertIn("save a.txt", srv.screen(self.s))
        self.assertIn("all saved", srv.screen(self.s))

    def test_serve_loop_takes_commands_until_quit(self):
        self.write(f"{self.repo}/a.txt", "1\n")
        out = io.StringIO()
        repo = open_repo(self.root / self.repo)
        options = srv.ServeOptions(interval=0.01, settle=0)
        srv.serve(
            repo,
            options,
            lambda argv: run_captured(repo.root, argv),
            stdin=io.StringIO("log --oneline\nquit\n"),
            out=out,
        )
        text = out.getvalue()
        self.assertIn("serving", text)
        self.assertIn("stopped", text)
        self.assertIn("save a.txt", self.run_cc(self.repo, "log", "--oneline"))

    def test_cc_serve_is_journaled(self):
        with mock.patch("sys.stdin", io.StringIO("status -s\nquit\n")):
            code, out = run_captured(
                self.root / self.repo, ["serve", "--interval", "0.01"]
            )
        self.assertEqual(code, 0, out)
        self.assertIn("$ cit status -s", out)
        self.assertTrue(
            self.run_cc(self.repo, "journal")
            .splitlines()[1]
            .endswith("serve --interval 0.01")
        )

    def test_bare_repositories_cant_be_served(self):
        self.run_cc("", "init", "--bare", "hub")
        with self.assertRaises(RepoError):
            self.server("hub")


class SyncTests(ServeSandbox):
    def setUp(self):
        super().setUp()
        self.run_cc("", "init", "--bare", "origin")
        self.run_cc("", "clone", "origin", "alice")
        self.commit_file("alice", "plan.txt", "goal\nsteps\nrisks\n", "start")
        self.run_cc("alice", "push")
        self.run_cc("", "clone", "origin", "bob")

    def settle(self, *servers, start=10, rounds=8):
        for t in range(start, start + rounds):
            for s in servers:
                srv.tick(s, t)

    def test_sync_command(self):
        self.commit_file("alice", "plan.txt", "GOAL\nsteps\nrisks\n", "a")
        self.commit_file("bob", "plan.txt", "goal\nsteps\nrisks\nbudget\n", "b")
        self.assertIn("ahead", self.run_cc("alice", "sync"))  # pushed
        self.assertIn("merged", self.run_cc("bob", "sync"))
        self.assertIn("fast-forward", self.run_cc("alice", "sync"))
        self.assertEqual(self.head("alice"), self.head("bob"))
        self.assertEqual(self.read("alice/plan.txt"), "GOAL\nsteps\nrisks\nbudget\n")
        self.assertIn("up-to-date", self.run_cc("bob", "sync"))

    def test_sync_adopts_a_commit_with_the_same_changes(self):
        self.commit_file("alice", "a.txt", "a\n", "a")
        self.run_cc("alice", "push")
        self.commit_file("bob", "b.txt", "b\n", "b")
        self.run_cc("bob", "fetch")
        self.run_cc("bob", "merge", "origin/main")  # bob's merge
        self.run_cc("alice", "remote", "add", "bob", "../bob")
        self.run_cc("alice", "fetch", "bob")
        self.run_cc("alice", "merge", "bob/main~1")  # alice's own merge
        alice, bob = self.head("alice"), self.head("bob")
        self.assertNotEqual(alice, bob)
        out = self.run_cc("alice", "sync", "bob")
        winner = min(alice, bob, key=lambda h: h)  # same changes: lower id wins
        self.assertIn("adopted" if winner != alice else "ahead", out)

    def test_servers_converge_through_a_hub(self):
        a, b = self.server("alice", "origin"), self.server("bob", "origin")
        self.write("alice/plan.txt", "GOAL\nsteps\nrisks\n")
        self.write("bob/plan.txt", "goal\nsteps\nrisks\nbudget\n")
        self.settle(a, b)
        self.assertEqual(self.head("alice"), self.head("bob"))
        merged = "GOAL\nsteps\nrisks\nbudget\n"
        self.assertEqual(self.read("alice/plan.txt"), merged)
        self.assertEqual(self.read("bob/plan.txt"), merged)
        self.assertEqual(a.remote_state["origin"], "in sync")

    def test_peers_converge_and_stay_put(self):
        self.run_cc("alice", "remote", "add", "bob", "../bob")
        a, b = self.server("alice", "bob"), self.server("bob", "alice")
        self.run_cc("bob", "remote", "add", "alice", "../alice")
        self.write("alice/plan.txt", "GOAL\nsteps\nrisks\n")
        self.write("bob/plan.txt", "goal\nsteps\nRISKS\n")
        self.settle(a, b)
        head = self.head("alice")
        self.assertEqual(head, self.head("bob"))
        self.settle(a, b, start=30)
        self.assertEqual(self.head("alice"), head)  # no merges of merges
        self.assertEqual(self.read("bob/plan.txt"), "GOAL\nsteps\nRISKS\n")

    def test_unreachable_remote_is_reported(self):
        a = self.server("alice", "nowhere")
        srv.tick(a, 1)
        self.assertIn("unreachable", a.remote_state["nowhere"])

    def test_undo_replays_sync_without_the_remote(self):
        self.commit_file("alice", "plan.txt", "GOAL\nsteps\nrisks\n", "a")
        self.run_cc("alice", "push")
        self.run_cc("bob", "tag", "mark")
        self.commit_file("bob", "b.txt", "b\n", "b")
        self.run_cc("bob", "sync")
        (self.root / "origin" / ".cc" / "config.json").unlink()
        journal = self.run_cc("bob", "journal").splitlines()
        tag = [line for line in journal if line.endswith("tag mark")][0].split()[0]
        out = self.run_cc("bob", "undo", tag)
        self.assertIn("re-ran: sync", out)
        self.assertEqual(self.read("bob/plan.txt"), "GOAL\nsteps\nrisks\n")


class LockTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.run_cc("", "init", "r")
        self.repo = open_repo(self.root / "r")

    def test_second_holder_waits_then_fails(self):
        with locked(self.repo):
            with self.assertRaises(RepoError) as caught:
                with locked(self.repo, wait=0.1):
                    pass
        self.assertIn(str(os.getpid()), str(caught.exception))

    def test_lock_is_released(self):
        with locked(self.repo):
            pass
        with locked(self.repo, wait=0.1):
            pass

    def test_stale_lock_is_taken_over(self):
        path = self.repo.dir / "lock"
        path.write_text("999999999")
        old = time.time() - 10
        os.utime(path, (old, old))
        with locked(self.repo, wait=1):
            self.assertEqual(path.read_text(), str(os.getpid()))

    def test_waits_for_the_holder(self):
        order = []

        def hold():
            with locked(self.repo):
                order.append("held")
                time.sleep(0.2)
            order.append("released")

        thread = threading.Thread(target=hold)
        thread.start()
        while not order:
            time.sleep(0.01)
        with locked(self.repo, wait=2):
            order.append("second")
        thread.join()
        self.assertEqual(order, ["held", "released", "second"])


if __name__ == "__main__":
    unittest.main()
