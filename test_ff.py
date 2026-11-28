import tempfile
import unittest
from pathlib import Path

from ff import (
    FFError, changes, decode_file, encode_file, flatten, format_for, lookup, nest, parse_rules,
    run, status_of, store_files, tree_paths, tree_store,
)
from formats import Parsed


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

    def test_directories_and_files_become_shards(self):
        store = tree_store({"src/lib/a.py": ["x\n"], "top.txt": ["y\n"], "img": b"\x89"})
        self.assertEqual(set(store.shards()), {"src", "top.txt"})  # binary stays a leaf
        self.assertIs(store.structure["src"].kind, dict)  # directory
        self.assertIs(store.structure["top.txt"].kind, list)  # file: list of lines
        self.assertEqual(set(store.structure["src"].shards()), {"lib"})

    def test_tree_paths_and_lookup_read_by_path(self):
        tree = tree_store({"a/b/c.txt": ["x\n"], "a/d.bin": b"\x00", "e": []})
        self.assertEqual(tree_paths(tree), ["a/b/c.txt", "a/d.bin", "e"])
        self.assertEqual(lookup(tree, "a/b/c.txt"), ["x\n"])
        self.assertEqual(lookup(tree, "a/d.bin"), b"\x00")
        self.assertEqual(lookup(tree, "e"), [])
        self.assertIsNone(lookup(tree, "a/missing"))
        self.assertIsNone(lookup(tree, "e/not-a-dir"))

    def test_changes_and_status(self):
        head = tree_store({"a": ["1"], "b": ["2"]})
        index = tree_store({"a": ["1"], "b": ["2!"], "c": ["3"]})
        work = {"a": ["1!"], "c": ["3"], "d": ["4"]}
        self.assertEqual(changes(head, index), {"b": "modified", "c": "new file"})
        status = status_of(head, index, work)
        self.assertEqual(status.staged, {"b": "modified", "c": "new file"})
        self.assertEqual(status.unstaged, {"a": "modified", "b": "deleted"})
        self.assertEqual(status.untracked, ["d"])

    def test_changes_skip_equal_directories_and_handle_file_dir_swaps(self):
        big = {f"lib/f{i}.txt": [f"{i}\n"] for i in range(50)}
        old = tree_store({**big, "x": ["file\n"]})
        new = tree_store({**big, "x/inner.txt": ["now a dir\n"]})
        self.assertEqual(old.structure["lib"].id, new.structure["lib"].id)  # skipped by id
        self.assertEqual(changes(old, new), {"x": "deleted", "x/inner.txt": "new file"})

    def test_parsed_files_are_marked_apart_from_directories(self):
        conf = decode_file(b'{"a": {"b": 1}}', "json")
        tree = tree_store({"conf.json": conf, "conf/a/b": ["1"]})
        self.assertEqual(tree_paths(tree), ["conf/a/b", "conf.json"])
        self.assertEqual(lookup(tree, "conf.json"), conf)
        self.assertIsNone(lookup(tree, "conf.json/a"))  # not a directory
        self.assertEqual(store_files(tree), {"conf.json": conf, "conf/a/b": ["1"]})

    def test_format_rules(self):
        rules = parse_rules("# formats\nlegacy/*.json text\n*.data json  # comment\n")
        self.assertEqual(format_for(rules, "a.json"), "json")
        self.assertEqual(format_for(rules, "legacy/old.json"), "text")
        self.assertEqual(format_for(rules, "x/y.data"), "json")
        self.assertEqual(format_for((), "notes.txt"), "text")
        with self.assertRaisesRegex(FFError, "unknown format 'yaml'"):
            parse_rules("*.yml yaml")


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

    def test_structured_files(self):
        conf = '{\n  "server": {\n    "port": 80\n  },\n  "tags": [\n    "x"\n  ]\n}\n'
        self.write("conf.json", conf)
        self.write("odd.json", '{ "a" :1}\n')
        self.write("parts.csv", "name,qty\nbolt,3\n")
        self.ff("add", ".")
        self.assertEqual(self.ff("ls-files", "-f"), "json    conf.json\ntext    odd.json\ncsv     parts.csv")
        self.ff("commit", "-m", "one")

        self.write("conf.json", conf.replace("80", "8080"))
        self.write("parts.csv", "name,qty\nbolt,4\n")
        diff = self.ff("diff")
        self.assertIn("@@ json @@\n~ server.port: 80 -> 8080", diff)
        self.assertIn("@@ csv @@\n~ [1][1]: '3' -> '4'", diff)
        self.ff("commit", "-am", "two")
        self.ff("checkout", "HEAD~1")
        self.assertEqual(self.read("conf.json"), conf)  # byte-for-byte

    def test_ffformats_override(self):
        self.write("a.json", '{"a": 1}')
        self.write(".ffformats", "*.json text\n")
        self.ff("add", ".")
        self.assertIn("text    a.json", self.ff("ls-files", "-f"))
        self.ff("commit", "-m", "c")
        self.write(".ffformats", "")  # same bytes, different value: shows as modified
        self.assertIn("modified:   a.json", self.ff("status"))

    def test_errors(self):
        with self.assertRaisesRegex(FFError, "does not have any commits"):
            self.ff("log")
        with self.assertRaisesRegex(FFError, "did not match"):
            self.ff("add", "nope.txt")
        with self.assertRaisesRegex(FFError, "not an ff repository"):
            run(["status"], Path(tempfile.gettempdir()) / "definitely-not-a-repo-xyz")


if __name__ == "__main__":
    unittest.main()
