import gzip
import json
import tempfile
import unittest
from pathlib import Path

from fancy.gen_data import generate
from fancy.objects import (
    MissingObject, export_archive, has_object, import_archive, load_store, read_archive,
    reachable, save_store, verify_objects, write_archive,
)
from fancy.store import to_objects, to_store


def files_in(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if p.is_file()]


class LooseObjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.objects = self.dir / "objects"

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_and_load_round_trip(self):
        for mode in ("unified", "sharded"):
            with self.subTest(mode=mode):
                store = to_store(generate(width=3, depth=3), mode)
                oid = save_store(self.objects, store)
                self.assertEqual(oid, store.id)
                self.assertEqual(load_store(self.objects, oid), store)

    def test_git_like_layout_one_file_per_object(self):
        store = to_store({"a": ["x", "y"], "b": {"c": "x"}}, "sharded")
        save_store(self.objects, store)
        names = {p.parent.name + p.name for p in files_in(self.objects)}
        self.assertEqual(names, set(to_objects(store)))
        self.assertTrue(all(len(p.parent.name) == 2 for p in files_in(self.objects)))

    def test_saving_again_writes_only_new_objects(self):
        data = generate(width=3, depth=3)
        save_store(self.objects, to_store(data, "sharded"))
        before = len(files_in(self.objects))
        data["extra"] = {"tiny": "change"}
        save_store(self.objects, to_store(data, "sharded"))
        # new: root store, "extra" store, one leaf ("change"; keys are structure)
        self.assertEqual(len(files_in(self.objects)) - before, 3)

    def test_existing_subtrees_are_skipped(self):
        shared = {"deep": ["a", "b"]}
        first = to_store({"one": shared}, "sharded")
        save_store(self.objects, first)
        # delete a leaf under the shared subtree; a re-save must not touch it,
        # proving the subtree was pruned at its (present) root
        leaf = next(p for p in files_in(self.objects) if b'"value":"a"' in p.read_bytes())
        leaf.unlink()
        save_store(self.objects, to_store({"two": shared, "one": shared}, "sharded"))
        self.assertFalse(leaf.exists())

    def test_reachable_and_verify(self):
        store = to_store(generate(width=2, depth=2), "sharded")
        save_store(self.objects, store)
        self.assertEqual(set(reachable(self.objects, store.id)), set(to_objects(store)))
        self.assertEqual(verify_objects(self.objects, store.id), [])
        victim = files_in(self.objects)[0]
        victim.write_bytes(b'{"type":"leaf","value":"tampered"}')
        self.assertEqual(len(verify_objects(self.objects, store.id)), 1)

    def test_missing_objects(self):
        with self.assertRaises(MissingObject):
            load_store(self.objects, "ab" * 20)
        self.assertFalse(has_object(self.objects, "ab" * 20))


class ArchiveFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_single_file_round_trip_plain_and_gzip(self):
        store = to_store(generate(width=3, depth=3), "sharded")
        for name in ("tree.json", "tree.json.gz"):
            with self.subTest(name=name):
                path = self.dir / name
                write_archive(store, path)
                self.assertEqual(read_archive(path), store)
        self.assertEqual((self.dir / "tree.json.gz").read_bytes()[:2], b"\x1f\x8b")
        data = json.loads(gzip.decompress((self.dir / "tree.json.gz").read_bytes()))
        self.assertEqual(data["root"], store.id)
        self.assertEqual(set(data["objects"]), set(to_objects(store)))

    def test_loose_to_archive_to_loose(self):
        store = to_store({"lines": ["a\n", "b\n"], "dir": {"f": ["c\n"]}}, "sharded")
        source, target = self.dir / "src", self.dir / "dst"
        save_store(source, store)
        export_archive(source, store.id, self.dir / "a.json")
        self.assertEqual(import_archive(target, self.dir / "a.json"), store.id)
        self.assertEqual(load_store(target, store.id), store)

    def test_corrupt_archives_are_refused(self):
        store = to_store({"a": "b"})
        path = self.dir / "a.json"
        write_archive(store, path)
        path.write_text(path.read_text().replace('"b"', '"c"'))
        with self.assertRaisesRegex(ValueError, "corrupt"):
            read_archive(path)
        with self.assertRaisesRegex(ValueError, "corrupt"):
            import_archive(self.dir / "objects", path)


if __name__ == "__main__":
    unittest.main()
