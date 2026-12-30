"""conflux's refs on fancy_types directory refs: names that point at objects."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fancy_data_store.objects import save_blob


class RefTests(unittest.TestCase):
    """conflux's refs on fancy_types directory refs: `<repo>/refs/<name>`."""

    def setUp(self):
        from conflux.vcs.repo import init_repo

        self.temporary = TemporaryDirectory()
        self.repo = init_repo(Path(self.temporary.name) / "r")
        self.blob = save_blob(self.repo.objects, b"x")

    def tearDown(self):
        self.temporary.cleanup()

    def test_write_read_list_delete(self):
        from conflux.vcs.repo import delete_ref, list_refs, read_ref, write_ref

        write_ref(self.repo, "refs/heads/topic/a", self.blob)
        write_ref(self.repo, "refs/heads/main", self.blob)
        self.assertEqual(read_ref(self.repo, "refs/heads/main"), self.blob)
        self.assertEqual(list(list_refs(self.repo, "refs/heads")), ["main", "topic/a"])
        self.assertEqual(
            (self.repo.dir / "refs/heads/main").read_text(), self.blob + "\n"
        )
        delete_ref(self.repo, "refs/heads/topic/a")
        self.assertFalse(
            (self.repo.dir / "refs/heads/topic").exists(), "empty folders go"
        )
        with self.assertRaises(FileNotFoundError):
            delete_ref(self.repo, "refs/heads/topic/a")

    def test_a_name_no_ref_can_have_isnt_there(self):
        from conflux.vcs.repo import read_ref

        for name in ("refs/heads/HEAD~1", "refs/heads/a b", "refs/heads/.x"):
            self.assertIsNone(read_ref(self.repo, name))

    def test_a_damaged_ref_is_said(self):
        from conflux.vcs.repo import read_ref, write_ref

        write_ref(self.repo, "refs/heads/main", self.blob)
        (self.repo.dir / "refs/heads/main").write_text("garbage")
        with self.assertRaises(ValueError):
            read_ref(self.repo, "refs/heads/main")

    def test_names_starting_with_a_dot_are_refused(self):
        from conflux.vcs.repo import RepoError, check_name

        for bad in (".hidden", "a/.b", "a..b", "x.lock", "HEAD", "/a"):
            with self.assertRaises(RepoError, msg=bad):
                check_name(bad)
        self.assertEqual(check_name("topic/a.b-c_d"), "topic/a.b-c_d")


if __name__ == "__main__":
    unittest.main()
