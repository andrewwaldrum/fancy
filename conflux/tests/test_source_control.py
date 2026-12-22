"""Source control: git and cit answer the same questions the same way."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path, PurePosixPath

from conflux.source_control import (
    CitUtil,
    GitUtil,
    SourceControlError,
    find_source_control,
    is_under,
)
from conflux.source_control.git_util import git_argv

FILES = {"a.txt": "one\n", "src/b.py": "x = 1\n", "src/sub/c.py": "y = 2\n"}


def write_files(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)


def make_git(root: Path) -> GitUtil:
    def git(*args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c")
    return GitUtil(root)


def make_cit(root: Path) -> CitUtil:
    from conflux.vcs import commands as cmd
    from conflux.vcs.repo import init_repo

    repo = init_repo(root)
    cmd.add(repo, ["."])
    cmd.commit(repo, "c", author="t", time=1)
    return CitUtil(root)


class SameInterfaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.repos = {}
        for name, make in (("git", make_git), ("cit", make_cit)):
            if name == "git" and shutil.which("git") is None:
                continue
            root = self.base / name
            root.mkdir()
            write_files(root, FILES)
            self.repos[name] = make(root)

    def tearDown(self):
        self.tmp.cleanup()

    def each(self):
        for name, repo in self.repos.items():
            with self.subTest(name):
                yield repo

    def test_files_at_a_revision(self):
        for repo in self.each():
            files = repo.read_files("HEAD")
            texts = {str(p): data.decode() for p, data in files.items()}
            # cit tracks its own domains file; git doesn't have one.
            texts.pop("domains.jsonl", None)
            self.assertEqual(texts, FILES)

    def test_work_files_and_dirty(self):
        for repo in self.each():
            self.assertFalse(repo.is_dirty())
            (repo.root / "src/b.py").write_text("x = 3\n")
            (repo.root / "new.txt").write_text("untracked\n")
            self.assertTrue(repo.is_dirty())
            self.assertTrue(repo.is_dirty(["src"]))
            self.assertFalse(repo.is_dirty(["a.txt"]))
            self.assertIn(PurePosixPath("new.txt"), repo.list_work_files())

    def test_head_and_branch(self):
        for repo in self.each():
            self.assertTrue(repo.head_commit())
            self.assertEqual(repo.current_branch(), "main")

    def test_a_bad_revision_raises(self):
        for repo in self.each():
            with self.assertRaises(SourceControlError):
                repo.list_files("no-such-rev")

    def test_found_from_inside(self):
        for repo in self.each():
            found = find_source_control(repo.root / "src" / "sub")
            self.assertEqual((type(found), found.root), (type(repo), repo.root))


class HelperTests(unittest.TestCase):
    def test_git_argv_splits_strings_and_keeps_lists(self):
        argv = git_argv(["ls-tree -r -z", ["my rev"], "--", ["a b.py"]])
        self.assertEqual(argv, ["ls-tree", "-r", "-z", "my rev", "--", "a b.py"])

    def test_is_under(self):
        self.assertTrue(is_under("src/a.py", ["."]))
        self.assertTrue(is_under("src/a.py", ["src"]))
        self.assertTrue(is_under("src", ["src"]))
        self.assertFalse(is_under("srcs/a.py", ["src"]))

    def test_no_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SourceControlError):
                find_source_control(Path(tmp))


if __name__ == "__main__":
    unittest.main()
