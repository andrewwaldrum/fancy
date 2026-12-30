"""Source control's helpers: git's arguments, paths under roots, finding none."""

import tempfile
import unittest
from pathlib import Path

from fancy_data_store.source_control import (
    SourceControlError,
    find_source_control,
    is_under,
)
from fancy_data_store.source_control.git_util import git_argv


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
