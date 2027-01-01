"""The scripts in scripts/: bash that parses, and ff_repo_from_repo's copies."""

import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import pytest

from fancy_types.workspace import WORKSPACE_VARIABLE
from ff.repo import DIR

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import ff_repo_from_repo as frr  # noqa: E402


class BashTests(unittest.TestCase):
    def test_each_script_parses(self):
        for script in sorted(SCRIPTS.iterdir()):
            if script.suffix or script.name.startswith(".") or script.is_dir():
                continue
            with self.subTest(script.name):
                done = subprocess.run(["bash", "-n", str(script)], capture_output=True)
                self.assertEqual(done.returncode, 0, done.stderr.decode())


def git(where: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True)


class RepoCopyTests(unittest.TestCase):
    """A git repository copied into the workspace, keyed by its recipe."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.source = Path(self.tmp.name).resolve() / "source"
        self.source.mkdir()
        git(self.source, "init", "-q")
        (self.source / "a.txt").write_text("a\n")
        (self.source / "sub").mkdir()
        (self.source / "sub" / "b.txt").write_text("b\n")
        env = mock.patch.dict(os.environ, {WORKSPACE_VARIABLE: ""})
        env.start()
        self.addCleanup(env.stop)
        self.workspace = self.source / "workspace"

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = frr.main(["--source", str(self.source), *argv])
        return code, out.getvalue().strip(), err.getvalue()

    def test_copies_into_the_workspace_at_the_base(self):
        code, out, err = self.run_main()
        self.assertEqual(code, 0, err)
        dest = Path(out)
        self.assertEqual(dest.parent, self.workspace)
        self.assertTrue(dest.name.startswith("ff_copy_"))
        self.assertEqual((dest / "sub" / "b.txt").read_text(), "b\n")
        self.assertTrue((dest / DIR).is_dir())
        self.assertIn("made: 2 files", err)

    def test_the_same_files_find_the_same_copy(self):
        _, first, _ = self.run_main()
        marker = Path(first) / "left by hand"
        marker.write_text("kept")
        code, second, err = self.run_main()
        self.assertEqual((code, second), (0, first))
        self.assertIn("have: 2 files", err)
        self.assertTrue(marker.exists())  # reused, not remade

    def test_another_content_another_copy(self):
        _, first, _ = self.run_main()
        (self.source / "a.txt").write_text("changed\n")
        _, second, _ = self.run_main()
        self.assertNotEqual(first, second)
        self.assertTrue(Path(first).exists())  # the old one is never deleted

    def test_another_message_another_copy(self):
        _, first, _ = self.run_main()
        _, second, _ = self.run_main("-m", "another")
        self.assertNotEqual(first, second)

    def test_the_source_place_is_not_in_the_recipe(self):
        files = [Path("a.txt"), Path("sub/b.txt")]
        other = Path(self.tmp.name) / "elsewhere"
        (other / "sub").mkdir(parents=True)
        (other / "a.txt").write_text("a\n")
        (other / "sub" / "b.txt").write_text("b\n")
        self.assertEqual(
            frr.recipe_of(self.source, files, "m"), frr.recipe_of(other, files, "m")
        )

    def test_the_workspace_and_ff_folders_are_not_copied(self):
        _, first, _ = self.run_main()
        (self.source / DIR).mkdir()
        (self.source / DIR / "x").write_text("x")
        # The workspace isn't ignored by git here: it's left out anyway.
        _, second, _ = self.run_main()
        self.assertEqual(first, second)
        self.assertFalse((Path(second) / "workspace").exists())

    def test_the_variable_moves_the_workspace(self):
        elsewhere = Path(self.tmp.name) / "ws"
        with mock.patch.dict(os.environ, {WORKSPACE_VARIABLE: str(elsewhere)}):
            _, out, _ = self.run_main()
        self.assertEqual(Path(out).parent, elsewhere)

    def test_an_empty_repository_makes_an_empty_copy(self):
        for f in ("a.txt", "sub/b.txt"):
            (self.source / f).unlink()
        code, out, err = self.run_main()
        self.assertEqual(code, 0, err)
        self.assertIn("made: 0 files", err)
        self.assertTrue((Path(out) / DIR).is_dir())

    def test_outside_git_it_refuses(self):
        plain = Path(self.tmp.name) / "plain"
        plain.mkdir()
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = frr.main(["--source", str(plain)])
        if code == 0:
            self.skipTest("the temporary folder is inside a git repository")
        self.assertEqual(code, 1)
        self.assertIn("not inside a git repository", err.getvalue())

    def test_a_failed_copy_leaves_nothing_under_the_key(self):
        copy = frr.plan_copy(self.source, "m")
        with mock.patch.object(frr, "copy_files", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                frr.create_repo_copy(copy, "me")
        self.assertFalse(copy.dest.exists())
        self.assertEqual(list(self.workspace.iterdir()), [])

    def test_creating_over_a_copy_refuses(self):
        copy = frr.plan_copy(self.source, "m")
        frr.create_repo_copy(copy, "me")
        with self.assertRaises(frr.RepoError):
            frr.create_repo_copy(copy, "me")

    def test_the_copy_works_as_an_ff_repository_after_the_move(self):
        _, out, _ = self.run_main()
        done = subprocess.run(
            [sys.executable, "-m", "ff", "log", "--oneline"],
            cwd=out,
            capture_output=True,
            text=True,
            env={**os.environ, "FF_CONFIG": str(Path(self.tmp.name) / "cfg")},
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("import from git", done.stdout)


@pytest.mark.performance
class RepoCopyTimingTests(unittest.TestCase):
    def test_planning_a_hundred_files_is_quick(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp).resolve()
            git(source, "init", "-q")
            for i in range(100):
                (source / f"f{i}.txt").write_text(f"{i}\n" * 100)
            with mock.patch.dict(os.environ, {WORKSPACE_VARIABLE: ""}):
                start = time.perf_counter()
                frr.plan_copy(source, "m")
                self.assertLess(time.perf_counter() - start, 2.0)
