"""The scripts in scripts/: bash that parses, and cc_snapshot's countdown."""

import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import cc_snapshot as cs  # noqa: E402


class BashTests(unittest.TestCase):
    def test_each_script_parses(self):
        for script in sorted(SCRIPTS.iterdir()):
            if script.suffix or script.name.startswith(".") or script.is_dir():
                continue
            with self.subTest(script.name):
                done = subprocess.run(["bash", "-n", str(script)], capture_output=True)
                self.assertEqual(done.returncode, 0, done.stderr.decode())

    def test_usage_errors(self):
        for name in ("pedigree_diff", "pedigree_tree", "pedigree_good"):
            with self.subTest(name):
                done = subprocess.run([str(SCRIPTS / name)], capture_output=True)
                self.assertEqual(done.returncode, 1)
                self.assertIn(f"{name}: usage", done.stderr.decode())


class SnapshotCountdownTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.source = Path(self.tmp.name).resolve() / "source"
        self.dest = self.source / "copy"
        (self.dest / "old").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_counts_down_then_deletes(self):
        out, naps = io.StringIO(), []
        cs.delete_old_snapshot(self.dest, self.source, out=out, sleep=naps.append)
        self.assertFalse(self.dest.exists())
        self.assertEqual(naps, [1] * cs.COUNTDOWN)
        self.assertIn("Ctrl-C keeps it", out.getvalue())

    def test_interrupted_keeps_it(self):
        def interrupt(_):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            cs.delete_old_snapshot(
                self.dest, self.source, out=io.StringIO(), sleep=interrupt
            )
        self.assertTrue(self.dest.exists())

    def test_refuses_the_source_and_what_holds_it(self):
        # check_safe_to_delete only judges; it never deletes anything.
        for dest in (self.source, self.source.parent, Path.home(), Path("/")):
            with self.subTest(dest), self.assertRaises(cs.RepoError):
                cs.check_safe_to_delete(dest, self.source)
        cs.check_safe_to_delete(self.dest, self.source)  # an old snapshot is fine
