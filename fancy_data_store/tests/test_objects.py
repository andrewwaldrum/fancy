"""The data store's objects on a fancy_types directory store: same layout, each
object checked against its id as it's read."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fancy_data_store.objects import (
    Commit,
    CorruptObject,
    MissingObject,
    find_prefix,
    has_object,
    iter_objects,
    load_blob,
    load_change,
    load_commit,
    read_object,
    read_raw,
    save_blob,
    save_change,
    save_commit,
    write_raw,
)
from fancy_types.change import Change


class ObjectTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.objects = Path(self.temporary.name) / "objects"

    def tearDown(self):
        self.temporary.cleanup()

    def test_each_kind_comes_back(self):
        blob = save_blob(self.objects, b"one\ntwo\n")
        change = Change(3, "alice", b'{"insert": 1}')
        commit = Commit(
            instance=blob, changes=(save_change(self.objects, change),), message="m"
        )
        oid = save_commit(self.objects, commit)
        self.assertEqual(load_blob(self.objects, blob), b"one\ntwo\n")
        self.assertEqual(load_change(self.objects, change.hash()), change)
        self.assertEqual(load_commit(self.objects, oid), commit)
        self.assertEqual(
            list(iter_objects(self.objects)), sorted([blob, change.hash(), oid])
        )

    def test_a_change_is_kept_as_the_cores_body(self):
        change = Change(1, "a", b"x", (save_blob(self.objects, b""),))
        save_change(self.objects, change)
        self.assertEqual(
            read_object(self.objects, change.hash()), ("change", change.body())
        )

    def test_raw_objects_copy_between_stores(self):
        blob = save_blob(self.objects, b"copied")
        other = Path(self.temporary.name) / "other" / "objects"
        write_raw(other, blob, read_raw(self.objects, blob))
        self.assertEqual(load_blob(other, blob), b"copied")

    def test_raw_bytes_that_arent_the_object_are_refused(self):
        blob = save_blob(self.objects, b"true")
        other = Path(self.temporary.name) / "other" / "objects"
        with self.assertRaises(CorruptObject):
            write_raw(other, blob, b"blob\0false")
        with self.assertRaises(CorruptObject):
            write_raw(other, blob, b"no separator")
        with self.assertRaises(CorruptObject):
            write_raw(other, blob, b"\0empty kind")
        self.assertFalse(has_object(other, blob))

    def test_a_damaged_object_is_found(self):
        blob = save_blob(self.objects, b"good")
        pack = self.objects / "packs" / "1.pack"
        pack.write_bytes(pack.read_bytes()[:-4] + b"evil")
        with self.assertRaises(CorruptObject):
            load_blob(self.objects, blob)

    def test_objects_are_packed(self):
        for i in range(200):
            save_blob(self.objects, str(i).encode())
        self.assertEqual(
            sorted(p.name for p in (self.objects / "packs").iterdir()),
            ["1.pack", "lock"],
        )

    def test_a_prefix_finds_its_ids(self):
        blob = save_blob(self.objects, b"x")
        digits = blob.split(":")[1]
        self.assertEqual(find_prefix(self.objects, digits[:6]), [blob])
        self.assertEqual(find_prefix(self.objects, "fb1:" + digits[:6]), [blob])
        self.assertEqual(find_prefix(self.objects, "fj1:" + digits[:6]), [])
        self.assertEqual(find_prefix(self.objects, digits[:3]), [], "too short")
        self.assertEqual(find_prefix(self.objects, "zzzz"), [])

    def test_what_isnt_there_is_missing(self):
        for oid in ("fb1:" + "0" * 64, "nonsense", ""):
            with self.assertRaises(MissingObject):
                read_object(self.objects, oid)
            self.assertFalse(has_object(self.objects, oid))
        self.assertEqual(list(iter_objects(self.objects)), [])

    def test_a_blob_isnt_a_change(self):
        blob = save_blob(self.objects, b"bytes")
        with self.assertRaises(CorruptObject):
            load_change(self.objects, blob)


if __name__ == "__main__":
    unittest.main()
