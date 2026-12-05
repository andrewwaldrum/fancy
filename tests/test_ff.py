import json
import tempfile
import unittest
from pathlib import Path

from fancy.ff import (
    FFError,
    changes,
    child_id,
    default_config,
    domain_changes,
    mount_state,
    project_of,
    valid_name,
    decode_file,
    encode_file,
    flatten,
    format_for,
    lookup,
    nest,
    parse_rules,
    run,
    status_of,
    store_files,
    tree_paths,
    tree_store,
)
from fancy.formats import Parsed
from fancy.store import shards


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
        store = tree_store(
            {"src/lib/a.py": ["x\n"], "top.txt": ["y\n"], "img": b"\x89"}
        )
        self.assertEqual(set(shards(store)), {"src", "top.txt"})  # binary stays a leaf
        self.assertIs(store.children["src"].kind, dict)  # directory
        self.assertIs(store.children["top.txt"].kind, list)  # file: list of lines
        self.assertEqual(set(shards(store.children["src"])), {"lib"})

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
        self.assertEqual(
            old.children["lib"].id, new.children["lib"].id
        )  # skipped by id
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


class DomainPureTests(unittest.TestCase):
    def test_valid_name(self):
        for good in ("v1", "difflib-3.12", "rel/1.0", "a_b.c"):
            self.assertTrue(valid_name(good), good)
        for bad in ("", "-x", "a b", "a:b", "a~1", "a..b", "a/", "x.", "HEAD^"):
            self.assertFalse(valid_name(bad), bad)

    def test_domain_changes(self):
        config = default_config("app")
        old = project_of(config, {})
        dep = {**config, "domains": {**config["domains"], "lib": "lib-1"}}
        self.assertEqual(domain_changes(None, old), {"app": "new domain"})
        self.assertEqual(domain_changes(old, old), {})
        self.assertEqual(
            domain_changes(old, project_of(dep, {})), {"lib": "new domain"}
        )
        moved = project_of(dep, {"lib": "abc"})  # same ref, tag now resolves
        self.assertEqual(
            domain_changes(project_of(dep, {}), moved), {"lib": "modified"}
        )
        self.assertEqual(domain_changes(moved, old), {"lib": "removed"})

    def test_mount_state(self):
        expected = {"a": b"1", "b": b"2"}
        self.assertIsNone(mount_state(expected, dict(expected)))
        self.assertEqual(mount_state(expected, {"a": b"1"}), "incomplete")
        self.assertEqual(mount_state(expected, {**expected, "a": b"x"}), "modified")
        self.assertEqual(mount_state(expected, {**expected, "c": b"3"}), "modified")

    def test_child_id_reads_objects_alone(self):
        store = {"type": "store", "kind": "dict", "entries": [["a", "id1"]]}
        lines = {"type": "store", "kind": "list", "entries": ["id2", "id3"]}
        node = {
            "type": "node",
            "kind": "fancy.formats:Parsed",
            "children": [["data", "id4"]],
        }
        self.assertEqual(child_id(store, "a"), "id1")
        self.assertEqual(child_id(lines, "1"), "id3")
        self.assertEqual(child_id(node, "data"), "id4")
        self.assertIsNone(child_id(lines, "2"))
        self.assertIsNone(child_id({"type": "leaf", "value": 1}, "a"))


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
        self.assertEqual(
            self.ff("commit", "-m", "again"), "nothing to commit, working tree clean"
        )

        self.write("README.md", "hello\nworld\n")
        status = self.ff("status")
        self.assertIn("Changes not staged for commit:\n\tmodified:   README.md", status)
        self.assertIn("+world", self.ff("diff"))
        self.ff("commit", "-am", "second")
        self.assertEqual(
            [
                line.split(" ", 1)[1]
                for line in self.ff("log", "--oneline").splitlines()
            ],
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

        self.assertEqual(
            self.ff("checkout", "-b", "feature"), "Switched to branch 'feature'"
        )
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
        count = lambda: sum(
            1 for p in (self.root / ".ff/objects").rglob("*") if p.is_file()
        )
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
        self.assertEqual(
            self.ff("ls-files", "-f"),
            "json    conf.json\ntext    odd.json\ncsv     parts.csv",
        )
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

    def test_tags_name_any_object(self):
        self.write("conf.json", '{"server": {"port": 80}, "tags": ["x"]}')
        self.write("notes.txt", "a\nb\n")
        self.ff("add", ".")
        self.ff("commit", "-m", "one")
        self.ff("tag", "v1")
        self.ff("tag", "-m", "the port\nmore", "port", "v1:conf.json/data/server/port")
        self.ff("tag", "line", "HEAD:notes.txt/1")
        self.ff("tag", "src", "HEAD:")  # the root tree
        self.assertEqual(self.ff("tag"), "line\nport\nsrc\nv1")
        listing = self.ff("tag", "-v")
        self.assertRegex(listing, r"port +leaf +[0-9a-f]{7}  the port")
        self.assertRegex(listing, r"v1 +commit")
        self.assertRegex(listing, r"src +store")
        self.assertEqual(self.ff("cat-file", "-t", "port"), "tag")
        self.assertIn("tag port", self.ff("show", "port"))
        self.assertTrue(self.ff("show", "port").endswith("80"))
        self.assertEqual(self.ff("show", "line"), '"b\\n"')
        self.assertIn("Store[sharded]", self.ff("show", "src"))

        self.write("conf.json", '{"server": {"port": 8080}, "tags": ["x"]}')
        self.ff("commit", "-am", "two")
        self.ff("tag", "v2")
        self.assertIn("conf.json", self.ff("diff", "v1", "v2"))  # commits: file diff
        self.assertEqual(
            self.ff("diff", "v1:conf.json/data", "v2:conf.json/data"),
            "~ server.port: 80 -> 8080",
        )
        self.assertEqual(
            self.ff("log", "--oneline", "v1"), self.ff("log", "--oneline", "HEAD~1")
        )

        with self.assertRaisesRegex(FFError, "already exists"):
            self.ff("tag", "v1")
        self.ff("tag", "-f", "v1", "v2")
        self.assertEqual(self.ff("cat-file", "v1"), self.ff("cat-file", "v2"))
        with self.assertRaisesRegex(FFError, "not a valid tag name"):
            self.ff("tag", "a:b")
        with self.assertRaisesRegex(FFError, "does not exist"):
            self.ff("tag", "x", "HEAD:nope.txt")
        with self.assertRaisesRegex(FFError, "not a commit"):
            self.ff("checkout", "port")
        self.assertEqual(self.ff("tag", "-d", "line"), "Deleted tag 'line'")

    def make_dependency(self) -> Path:
        """Another repo, "lib", with tags lib-1 (annotated) and lib-2."""
        lib = self.root.parent / (self.root.name + "-lib")
        lib.mkdir()
        self.addCleanup(lambda: __import__("shutil").rmtree(lib))
        run(["init"], lib)
        (lib / "lib.py").write_text("v = 1\n")
        run(["add", "."], lib)
        run(["commit", "-m", "one"], lib)
        run(["tag", "-m", "first", "lib-1"], lib)
        (lib / "lib.py").write_text("v = 2\n")
        run(["commit", "-am", "two"], lib)
        run(["tag", "lib-2"], lib)
        return lib

    def config(self) -> dict:
        return json.loads(self.read(".ff/config.json"))

    def test_init_describes_the_repo_as_a_domain(self):
        config = self.config()
        name = self.root.name
        self.assertEqual(config["self"], name)
        self.assertEqual(config["domains"], {name: f"{name}-0.0.0"})
        self.assertRegex(self.ff("domain"), rf"{name} +{name}-0.0.0 +self +untagged")

    def test_dependencies_and_submodules(self):
        lib = self.make_dependency()
        self.write("main.py", "import lib\n")
        self.ff("add", ".")
        self.assertIn(
            "fetched lib-1", self.ff("domain", "add", "lib", "1", "--source", str(lib))
        )
        self.ff(
            "domain",
            "add",
            "vendored",
            "--ref",
            "lib-2",
            "--source",
            str(lib),
            "--path",
            "vendor/lib",
        )
        self.assertEqual(self.read("vendor/lib/lib.py"), "v = 2\n")
        self.assertEqual(self.config()["domains"]["lib"], "lib-1")
        self.assertEqual(self.config()["submodules"], {"vendored": "vendor/lib"})
        domains = self.ff("domain")
        self.assertRegex(domains, r"lib +lib-1 +dependency +tag [0-9a-f]{7}")
        self.assertRegex(
            domains, r"vendored +lib-2 +submodule +commit [0-9a-f]{7}  at vendor/lib"
        )

        status = self.ff("status")
        self.assertIn("new domain: lib", status)
        self.assertNotIn("vendor/", status)  # mounts aren't part of the repo
        self.ff("commit", "-m", "with deps")
        self.assertIn("nothing to commit", self.ff("status"))
        self.assertEqual(self.ff("ls-files"), "main.py")
        project = json.loads(self.ff("cat-file", "HEAD"))["project"]
        self.assertEqual(set(project["pins"]), {"lib", "vendored"})

        # upgrade the submodule: files follow, the change is committable
        self.ff("domain", "add", "vendored", "--ref", "lib-1")
        self.assertEqual(self.read("vendor/lib/lib.py"), "v = 1\n")
        self.assertIn("modified:   vendored", self.ff("status"))
        self.ff("commit", "-m", "downgrade vendored")
        self.assertIn("domain modified: vendored", self.ff("show"))

        # checkout restores each commit's domains and their files
        self.ff("checkout", "HEAD~1")
        self.assertEqual(self.config()["domains"]["vendored"], "lib-2")
        self.assertEqual(self.read("vendor/lib/lib.py"), "v = 2\n")
        self.ff("checkout", "main")
        self.assertEqual(self.read("vendor/lib/lib.py"), "v = 1\n")

        # edited submodule files are protected
        self.write("vendor/lib/lib.py", "edited\n")
        self.assertIn("modified:   vendor/lib", self.ff("status"))
        with self.assertRaisesRegex(FFError, "submodule files are modified"):
            self.ff("checkout", "HEAD~1")
        with self.assertRaisesRegex(FFError, "modified"):
            self.ff("domain", "sync")
        self.ff("domain", "sync", "--force")
        self.assertEqual(self.read("vendor/lib/lib.py"), "v = 1\n")

        # dependency history came along: the fetched tag's commit has a log
        self.assertEqual(len(self.ff("log", "--oneline", "lib-2").splitlines()), 2)

        self.ff("domain", "rm", "vendored")
        self.assertFalse((self.root / "vendor").exists())
        self.assertNotIn("vendored", self.config()["domains"])
        self.assertIn("removed:    vendored", self.ff("status"))

    def test_domain_from_archive_and_errors(self):
        lib = self.make_dependency()
        run(["archive", "lib-1", "-o", "lib.json.gz"], lib)
        self.ff(
            "domain",
            "add",
            "lib",
            "1",
            "--source",
            str(lib / "lib.json.gz"),
            "--path",
            "lib",
        )
        self.assertEqual(self.read("lib/lib.py"), "v = 1\n")
        self.assertRegex(self.ff("tag", "-v"), r"lib-1 +store")

        with self.assertRaisesRegex(FFError, "already points at"):
            self.ff(
                "domain",
                "add",
                "other",
                "--ref",
                "lib-1",
                "--source",
                str(lib),
                "--rev",
                "lib-2",
            )
        with self.assertRaisesRegex(FFError, "overlaps"):
            self.ff("domain", "add", "x", "1", "--path", "lib/inner")
        with self.assertRaisesRegex(FFError, "own domain"):
            self.ff("domain", "rm", self.root.name)
        with self.assertRaisesRegex(FFError, "give a version"):
            self.ff("domain", "add", "y")
        self.write("tracked/a.txt", "a\n")
        self.ff("add", ".")
        with self.assertRaisesRegex(FFError, "has tracked files"):
            self.ff("domain", "add", "z", "1", "--path", "tracked")

    def test_errors(self):
        with self.assertRaisesRegex(FFError, "does not have any commits"):
            self.ff("log")
        with self.assertRaisesRegex(FFError, "did not match"):
            self.ff("add", "nope.txt")
        with self.assertRaisesRegex(FFError, "not an ff repository"):
            run(["status"], Path(tempfile.gettempdir()) / "definitely-not-a-repo-xyz")


if __name__ == "__main__":
    unittest.main()
