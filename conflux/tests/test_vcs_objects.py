"""conflux's objects on a fancy_types directory store: same layout, each
object checked against its id as it's read."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fancy_types.change import Change

from conflux.vcs.objects import (
    Commit,
    CorruptObject,
    MissingObject,
    has_object,
    iter_objects,
    load_blob,
    load_change,
    load_commit,
    find_prefix,
    read_object,
    read_raw,
    save_blob,
    save_change,
    save_commit,
    write_raw,
)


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
        self.assertEqual(load_change(self.objects, change.digest()), change)
        self.assertEqual(load_commit(self.objects, oid), commit)
        self.assertEqual(
            list(iter_objects(self.objects)), sorted([blob, change.digest(), oid])
        )

    def test_a_change_is_kept_as_the_cores_body(self):
        change = Change(1, "a", b"x", (save_blob(self.objects, b""),))
        save_change(self.objects, change)
        self.assertEqual(
            read_object(self.objects, change.digest()), ("change", change.body())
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
