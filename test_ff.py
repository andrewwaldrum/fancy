import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

from ff import (
    FFError, changes, decode_file, encode_file, flatten, nest, run, status_of,
    store_files, tree_store,
)
from gen_data import generate
from objects import decode_store, encode_store
from store import dict_to_store


@dataclass
class Point:
    x: int
    y: int


def round_trip(store):
    root, objects = encode_store(store)
    return decode_store(objects.__getitem__, root), objects


class ObjectTests(unittest.TestCase):
    def test_stores_round_trip_in_both_modes(self):
        data = {
            "scalars": [1, 1.0, True, None, "1", b"\x00\xff"],
            "nested": {"a": {"b": [{"c": 3}]}, "order": {"z": 1, "a": 2}},
            "point": Point(1, 2),
        }
        for mode in ("unified", "sharded"):
            with self.subTest(mode=mode):
                store = dict_to_store(data, mode=mode)
                back, _ = round_trip(store)
                self.assertEqual(back, store)
                self.assertEqual(list(back["nested"]["order"]), ["z", "a"])  # order kept

    def test_generated_data_round_trips(self):
        store = dict_to_store(generate(width=3, depth=3), mode="sharded")
        self.assertEqual(round_trip(store)[0], store)

    def test_identical_subtrees_share_objects(self):
        same = {"x": [1, 2, 3]}
        root_a, objects = encode_store(dict_to_store({"a": same, "b": same}, mode="sharded"))
        root_b, _ = encode_store(dict_to_store({"b": same, "a": same}, mode="sharded"))
        self.assertNotEqual(root_a, root_b)  # entry order is part of the content
        # store + 2 identical shards (1 object) + list node + 3 leaves
        self.assertEqual(len(objects), 1 + 1 + 1 + 3)

    def test_unsupported_leaves_are_rejected(self):
        with self.assertRaises(TypeError):
            encode_store(dict_to_store({"s": {1, 2}}))


class PureTests(unittest.TestCase):
    def test_file_codec_is_lossless(self):
        for data in (b"", b"a\nb", b"a\r\nb\n", b"\x00\xff", "é x\n".encode()):
            self.assertEqual(encode_file(decode_file(data)), data)
        self.assertEqual(decode_file(b"a\nb"), ["a\n", "b"])
        self.assertEqual(decode_file(b"\xff"), b"\xff")

    def test_nest_and_flatten(self):
        files = {"b.txt": ["1"], "a/x.py": ["2"], "a/b/c": [], "a.txt": ["3"]}
        tree = nest(files)
        self.assertEqual(list(tree), ["a", "a.txt", "b.txt"])
        self.assertEqual(tree["a"], {"b": {"c": []}, "x.py": ["2"]})
        self.assertEqual(flatten(tree), files)
        self.assertEqual(store_files(tree_store(files)), files)

    def test_directories_become_shards(self):
        store = tree_store({"src/lib/a.py": ["x\n"], "top.txt": ["y\n"]})
        self.assertEqual(set(store.shards()), {"src"})
        self.assertEqual(set(store.structure["src"].shards()), {"lib"})

    def test_changes_and_status(self):
        head = {"a": ["1"], "b": ["2"]}
        index = {"a": ["1"], "b": ["2!"], "c": ["3"]}
        work = {"a": ["1!"], "c": ["3"], "d": ["4"]}
        self.assertEqual(changes(head, index), {"b": "modified", "c": "new file"})
        status = status_of(head, index, work)
        self.assertEqual(status.staged, {"b": "modified", "c": "new file"})
        self.assertEqual(status.unstaged, {"a": "modified", "b": "deleted"})
        self.assertEqual(status.untracked, ["d"])


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ff("init")

    def tearDown(self):
        self.tmp.cleanup()

    def ff(self, *argv: str) -> str:
        return run(list(argv), self.root)

    def write(self, path: str, text: str) -> None:
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text)

    def read(self, path: str) -> str:
        return (self.root / path).read_text()

    def test_add_commit_status_cycle(self):
        self.write("README.md", "hello\n")
        self.write("src/app.py", "print(1)\n")
        self.assertIn("Untracked files:\n\tREADME.md\n\tsrc/app.py", self.ff("status"))

        self.ff("add", ".")
        self.assertIn("new file:   src/app.py", self.ff("status"))
        self.assertIn("(root-commit)", self.ff("commit", "-m", "first"))
        self.assertIn("nothing to commit, working tree clean", self.ff("status"))
        self.assertEqual(self.ff("commit", "-m", "again"), "nothing to commit, working tree clean")

        self.write("README.md", "hello\nworld\n")
        status = self.ff("status")
        self.assertIn("Changes not staged for commit:\n\tmodified:   README.md", status)
        self.assertIn("+world", self.ff("diff"))
        self.ff("commit", "-am", "second")
        self.assertEqual(
            [line.split(" ", 1)[1] for line in self.ff("log", "--oneline").splitlines()],
            ["second", "first"],
        )
        self.assertEqual(self.ff("ls-files"), "README.md\nsrc/app.py")

    def test_rm_and_staged_deletions(self):
        self.write("a.txt", "a\n")
        self.write("b.txt", "b\n")
        self.ff("add", ".")
        self.ff("commit", "-m", "two files")

        self.ff("rm", "a.txt")
        self.assertFalse((self.root / "a.txt").exists())
        self.assertIn("deleted:    a.txt", self.ff("status"))

        (self.root / "b.txt").unlink()
        self.ff("add", "b.txt")  # adding a missing tracked file stages its removal
        self.assertIn("deleted:    b.txt", self.ff("status"))
        self.assertIn("-b", self.ff("diff", "--staged"))

    def test_branches_and_checkout(self):
        self.write("shared.txt", "base\n")
        self.ff("add", ".")
        self.ff("commit", "-m", "base")

        self.assertEqual(self.ff("checkout", "-b", "feature"), "Switched to branch 'feature'")
        self.write("shared.txt", "base\nfeature\n")
        self.write("dir/new.txt", "only on feature\n")
        self.ff("add", ".")
        self.ff("commit", "-m", "feature work")
        self.assertEqual(self.ff("branch"), "* feature\n  main")

        self.ff("checkout", "main")
        self.assertEqual(self.read("shared.txt"), "base\n")
        self.assertFalse((self.root / "dir").exists())  # empty dirs cleaned up
        self.assertIn("+only on feature", self.ff("diff", "main", "feature"))

        self.ff("checkout", "feature")
        self.assertEqual(self.read("dir/new.txt"), "only on feature\n")

        self.assertIn("HEAD is now at", self.ff("checkout", "HEAD~1"))
        self.assertIn("HEAD detached at", self.ff("status"))
        self.assertEqual(self.read("shared.txt"), "base\n")

    def test_checkout_refuses_to_lose_work(self):
        self.write("f.txt", "1\n")
        self.ff("add", ".")
        self.ff("commit", "-m", "one")
        self.ff("branch", "other")
        self.write("f.txt", "changed\n")
        with self.assertRaisesRegex(FFError, "local changes"):
            self.ff("checkout", "other")

    def test_unchanged_content_is_not_stored_twice(self):
        self.write("big.txt", "".join(f"line {i}\n" for i in range(100)))
        self.ff("add", ".")
        self.ff("commit", "-m", "big")
        count = lambda: sum(1 for p in (self.root / ".ff/objects").rglob("*") if p.is_file())
        before = count()
        self.write("big.txt", "".join(f"line {i}\n" for i in range(100)) + "one more\n")
        self.ff("commit", "-am", "append")
        # new: 1 leaf, 1 list node, 1 root store, 1 commit
        self.assertEqual(count() - before, 4)

    def test_ignore_and_inspection(self):
        self.write(".ffignore", "*.log\nbuild\n")
        self.write("keep.txt", "k\n")
        self.write("debug.log", "x\n")
        self.write("build/out.txt", "x\n")
        self.ff("add", ".")
        self.assertEqual(self.ff("ls-files"), ".ffignore\nkeep.txt")
        self.ff("commit", "-m", "c")
        self.assertEqual(self.ff("cat-file", "-t", "HEAD"), "commit")
        self.assertIn("Store[sharded]", self.ff("ls-tree", "HEAD"))
        self.assertIn('"type": "commit"', self.ff("cat-file", "main"))

    def test_errors(self):
        with self.assertRaisesRegex(FFError, "does not have any commits"):
            self.ff("log")
        with self.assertRaisesRegex(FFError, "did not match"):
            self.ff("add", "nope.txt")
        with self.assertRaisesRegex(FFError, "not an ff repository"):
            run(["status"], Path(tempfile.gettempdir()) / "definitely-not-a-repo-xyz")


if __name__ == "__main__":
    unittest.main()
