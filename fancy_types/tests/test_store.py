"""Store and Refs: every store keeps what it's given, the same way; refs
change only by compare-and-swap; stores of your own compose with the
core's, and what they give back is checked."""

import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fancy_types import Change, _core
from fancy_types.store import (
    Meta,
    cached,
    dir_refs,
    dir_store,
    kept,
    layered,
    memory_refs,
    memory_store,
    pack_store,
    placed,
    repository,
)

MISSING = _core.hash_bytes("blob", b"never put")


class DictStore:
    """A store of your own: a dict, and a count of the calls it gets."""

    def __init__(self):
        self.objects = {}
        self.calls = {"put": 0, "get": 0, "has": 0, "hashes": 0}

    def put(self, hash, kind, body):
        self.calls["put"] += 1
        self.objects.setdefault(hash, (kind, body))

    def get(self, hash):
        self.calls["get"] += 1
        return self.objects.get(hash)

    def has(self, hash):
        self.calls["has"] += 1
        return hash in self.objects

    def hashes(self):
        self.calls["hashes"] += 1
        return list(self.objects)


# region: every store


class Contract:
    """What every store does. Subclasses say how to make one."""

    can_drop = True
    """Whether it can drop what it holds: one of your own can't."""

    def make(self):
        raise NotImplementedError

    def test_retain_drops_what_keep_says_to(self):
        late = Change(5, "r", b"{}")
        early = Change(1, "r", b"{}")
        self.store.put_changes([early, late])
        blob = self.store.put(b"stays")
        seen = []

        def keep(meta):
            seen.append(meta)
            return meta.clock is None or meta.clock > 3

        if not self.can_drop:
            with self.assertRaises(RuntimeError):
                self.store.retain(keep)
            return
        self.assertEqual(self.store.retain(keep), 1)
        self.assertEqual(self.store.hashes(), {blob, late.hash()})
        self.assertIsNone(self.store.get_change(early.hash()))
        self.assertNotIn(early.hash(), self.store)
        self.assertEqual({m.kind for m in seen}, {"change", "blob"})
        self.assertEqual(self.store.retain(keep), 0)
        self.assertEqual(self.store.retain(lambda meta: False), 2)
        self.assertEqual(self.store.hashes(), set())
        self.assertEqual(self.store.retain(lambda meta: False), 0, "nothing")

    def test_what_keep_raises_reaches_you_and_drops_nothing(self):
        if not self.can_drop:
            return
        hash = self.store.put(b"x")

        def keep(meta):
            raise LookupError("not today")

        with self.assertRaisesRegex(LookupError, "not today"):
            self.store.retain(keep)
        self.assertIn(hash, self.store)

    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.store = self.make()

    def tearDown(self):
        self.temporary.cleanup()

    def test_bytes_come_back_as_they_went_in(self):
        for body in (b"hello", b"", b"\0\n\xff" * 100, bytes(range(256))):
            hash = self.store.put(body)
            self.assertEqual(hash, _core.hash_bytes("blob", body))
            self.assertEqual(self.store.get(hash), ("blob", body))

    def test_the_kind_is_kept_and_hashed(self):
        a = self.store.put(b"x", "blob")
        b = self.store.put(b"x", "note")
        self.assertNotEqual(a, b)
        self.assertEqual(self.store.get(b), ("note", b"x"))

    def test_putting_twice_is_once(self):
        first = self.store.put(b"same")
        self.assertEqual(self.store.put(b"same"), first)
        self.assertEqual(self.store.hashes(), {first})

    def test_values_are_kept_as_canonical_json(self):
        value = {"b": [1, 2.5, None], "a": "é"}
        hash = self.store.put_value(value)
        self.assertEqual(hash, _core.hash_value("value", value))
        self.assertEqual(self.store.get_value(hash), value)
        self.assertEqual(self.store.get(hash)[1], _core.canonical_json(value))

    def test_changes_are_kept_under_their_own_hash(self):
        changes = [Change(i, "r", f"edit {i}\n\0".encode()) for i in range(5)]
        squash = Change.combining("squash", b"all", changes)
        self.assertEqual(self.store.put_changes(changes + [squash]), 6)
        for change in changes + [squash]:
            self.assertEqual(self.store.get_change(change.hash()), change)
        wanted = [changes[2].hash(), MISSING, squash.hash()]
        self.assertEqual(self.store.get_changes(wanted), [changes[2], squash])
        self.assertEqual(self.store.put_change(changes[0]), changes[0].hash())

    def test_what_isnt_there_is_none(self):
        self.assertIsNone(self.store.get(MISSING))
        self.assertIsNone(self.store.get_change(MISSING))
        self.assertFalse(self.store.has(MISSING))
        self.assertNotIn(MISSING, self.store)
        self.assertEqual(self.store.get_changes([]), [])

    def test_has_and_hashes_agree(self):
        hashes = {self.store.put(bytes([i])) for i in range(50)}
        self.assertEqual(self.store.hashes(), hashes)
        self.assertTrue(all(d in self.store for d in hashes))

    def test_a_blob_isnt_a_change(self):
        hash = self.store.put(b"just bytes")
        with self.assertRaises(ValueError):
            self.store.get_change(hash)

    def test_malformed_input_is_refused(self):
        for bad in (
            "",
            "nope",
            "fb1:" + "0" * 63,
            "xx1:" + "0" * 64,
            "fb1:" + "G" * 64,
        ):
            with self.assertRaises(ValueError, msg=bad):
                self.store.get(bad)
            with self.assertRaises(ValueError, msg=bad):
                self.store.has(bad)
        for kind in ("", "a\0b"):
            with self.assertRaises(ValueError):
                self.store.put(b"x", kind)
        with self.assertRaises(TypeError):
            self.store.put("text, not bytes")
        with self.assertRaises((TypeError, ValueError)):
            self.store.put_value({"a": object()})
        with self.assertRaises(ValueError):
            self.store.put_value(float("nan"))
        with self.assertRaises(ValueError):
            self.store.get_value(self.store.put(b"{}"))  # an fb1 hash
        with self.assertRaises(TypeError):
            self.store.put_changes([b"not a change"])
        self.assertEqual(self.store.hashes(), {self.store.put(b"{}")})


class MemoryStoreTests(Contract, unittest.TestCase):
    def make(self):
        return memory_store()


class DirStoreTests(Contract, unittest.TestCase):
    def make(self):
        return dir_store(self.root)

    def test_objects_are_files_like_gits(self):
        hash = self.store.put(b"x")
        hex = hash.split(":")[1]
        path = self.root / "objects" / "fb1" / hex[:2] / hex[2:]
        self.assertEqual(path.read_bytes(), b"blob\0x")

    def test_its_all_there_after_a_restart(self):
        hash = self.store.put_value([1, 2])
        again = dir_store(self.root)
        self.assertEqual(again.get_value(hash), [1, 2])

    def test_a_damaged_file_is_found(self):
        hash = self.store.put(b"good")
        hex = hash.split(":")[1]
        path = self.root / "objects" / "fb1" / hex[:2] / hex[2:]
        for damage in (b"blob\0evil", b"no separator", b""):
            path.write_bytes(damage)
            with self.assertRaises(ValueError):
                self.store.get(hash)

    def test_nothing_there_is_an_empty_store(self):
        self.assertEqual(dir_store(self.root / "not" / "yet").hashes(), set())

    def test_a_file_where_the_root_should_be_is_an_os_error(self):
        blocked = self.root / "file"
        blocked.write_text("in the way")
        with self.assertRaises(OSError):
            dir_store(blocked).put(b"x")


class PackStoreTests(Contract, unittest.TestCase):
    def make(self):
        return pack_store(self.root)

    def packs(self):
        return sorted(p.name for p in (self.root / "packs").glob("*.pack"))

    def test_many_objects_are_one_file(self):
        self.store.put_changes([Change(i, "r", b"{}") for i in range(500)])
        self.assertEqual(self.packs(), ["1.pack"])
        self.assertEqual(
            sorted(p.name for p in (self.root / "packs").iterdir()),
            ["1.pack", "lock"],
        )

    def test_its_all_there_after_a_restart(self):
        hash = self.store.put_value([1, 2])
        again = pack_store(self.root)
        self.assertEqual(again.get_value(hash), [1, 2])

    def test_two_stores_on_one_directory_share_it(self):
        other = pack_store(self.root)
        mine = self.store.put(b"mine")
        theirs = other.put(b"theirs")
        self.assertEqual(self.store.get(theirs), ("blob", b"theirs"))
        self.assertIn(mine, other)
        self.assertEqual(self.packs(), ["1.pack"])

    def test_retain_writes_a_new_pack_and_removes_the_old(self):
        gone, stays = self.store.put(b"gone"), self.store.put(b"stays")
        self.assertEqual(self.store.retain(lambda m: m.hash == stays), 1)
        self.assertEqual(self.packs(), ["2.pack"])
        self.assertEqual(pack_store(self.root).hashes(), {stays})
        self.assertNotIn(gone, pack_store(self.root))
        self.store.retain(lambda m: True)
        self.assertEqual(self.packs(), ["2.pack"], "nothing dropped: not rewritten")

    def test_a_crash_mid_write_loses_only_that_write(self):
        hash = self.store.put(b"whole")
        with (self.root / "packs" / "1.pack").open("ab") as pack:
            pack.write(b"\x64\0\0\0\x01partial")
        again = pack_store(self.root)
        self.assertEqual(again.hashes(), {hash})
        after = again.put(b"after")
        self.assertEqual(self.packs(), ["1.pack", "2.pack"])
        self.assertEqual(pack_store(self.root).hashes(), {hash, after})

    def test_a_damaged_pack_is_found(self):
        hash = self.store.put(b"good")
        path = self.root / "packs" / "1.pack"
        path.write_bytes(path.read_bytes()[:-4] + b"evil")
        with self.assertRaises(ValueError):
            pack_store(self.root).get(hash)
        path.write_bytes(b"not a pack")
        with self.assertRaisesRegex(OSError, "not a pack"):
            pack_store(self.root).hashes()

    def test_nothing_there_is_an_empty_store(self):
        self.assertEqual(pack_store(self.root / "not" / "yet").hashes(), set())

    def test_a_file_where_the_root_should_be_is_an_os_error(self):
        blocked = self.root / "file"
        blocked.write_text("in the way")
        with self.assertRaises(OSError):
            pack_store(blocked).put(b"x")

    def test_threads_put_at_once(self):
        stores = [self.store, pack_store(self.root)]

        def put_some(index):
            store = stores[index % 2]
            store.put_changes([Change(i, f"r{index % 3}", b"{}") for i in range(300)])

        threads = [threading.Thread(target=put_some, args=(i,)) for i in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(pack_store(self.root).hashes()), 900)


class PythonStoreTests(Contract, unittest.TestCase):
    """A store of your own, passed through a composition so the core
    calls it."""

    can_drop = False

    def make(self):
        self.mine = DictStore()
        return layered(memory_store(), self.mine)


class CachedTests(Contract, unittest.TestCase):
    can_drop = False

    def make(self):
        self.mine = DictStore()
        return cached(self.mine, 1000)

    def test_a_cached_read_skips_the_store(self):
        hash = self.store.put(b"hot")
        before = self.mine.calls["get"]
        for _ in range(10):
            self.assertEqual(self.store.get(hash), ("blob", b"hot"))
        self.assertEqual(self.mine.calls["get"], before)

    def test_a_budget_of_nothing_caches_nothing(self):
        mine = DictStore()
        store = cached(mine, 0)
        hash = store.put(b"x")
        store.get(hash)
        store.get(hash)
        self.assertEqual(mine.calls["get"], 2)

    def test_the_least_recent_leave_first(self):
        mine = DictStore()
        store = cached(mine, 3 * 25)  # three objects of 25 bytes
        a, b, c, d = (store.put(bytes([i]) * 20) for i in range(4))
        store.get(b)  # b, c, d are held; a left when d came
        before = mine.calls["get"]
        for hash in (b, c, d):
            store.get(hash)
        self.assertEqual(mine.calls["get"], before)
        store.get(a)
        self.assertEqual(mine.calls["get"], before + 1)


class LayeredTests(Contract, unittest.TestCase):
    def make(self):
        self.fast, self.slow = memory_store(), dir_store(self.root)
        return layered(self.fast, self.slow)

    def test_a_read_from_slow_fills_fast(self):
        hash = self.slow.put(b"deep")
        self.assertNotIn(hash, self.fast)
        self.assertEqual(self.store.get(hash), ("blob", b"deep"))
        self.assertIn(hash, self.fast)

    def test_a_put_goes_to_both(self):
        hash = self.store.put(b"both")
        self.assertIn(hash, self.fast)
        self.assertIn(hash, self.slow)


class PlacedTests(Contract, unittest.TestCase):
    def make(self):
        self.small, self.large = memory_store(), memory_store()
        return placed(lambda meta: int(meta.size > 16), [self.small, self.large])

    def test_each_goes_where_chosen(self):
        tiny = self.store.put(b"tiny")
        big = self.store.put(b"x" * 100)
        self.assertEqual((tiny in self.small, tiny in self.large), (True, False))
        self.assertEqual((big in self.small, big in self.large), (False, True))

    def test_choose_sees_a_changes_clock_and_replica(self):
        seen = []
        store = placed(lambda meta: seen.append(meta) or 0, [memory_store()])
        change = Change(12, "player-1", b"{}")
        store.put_change(change)
        store.put(b"x")
        self.assertIsInstance(seen[0], Meta)
        self.assertEqual(
            (seen[0].kind, seen[0].clock, seen[0].replica, seen[0].hash),
            ("change", 12, "player-1", change.hash()),
        )
        self.assertEqual(
            (seen[1].kind, seen[1].clock, seen[1].replica, seen[1].size),
            ("blob", None, None, 6),
        )
        self.assertIn("player-1", repr(seen[0]))

    def test_a_bad_choice_is_refused(self):
        with self.assertRaises(RuntimeError):
            placed(lambda meta: 5, [memory_store()]).put(b"x")
        with self.assertRaises(TypeError):
            placed(lambda meta: "first", [memory_store()]).put(b"x")
        with self.assertRaises(OverflowError):
            placed(lambda meta: -1, [memory_store()]).put(b"x")

    def test_what_choose_raises_reaches_you(self):
        def choose(meta):
            raise KeyError("no room")

        with self.assertRaises(KeyError):
            placed(choose, [memory_store()]).put(b"x")

    def test_no_stores_holds_nothing(self):
        store = placed(lambda meta: 0, [])
        self.assertEqual(store.hashes(), set())
        self.assertIsNone(store.get(MISSING))


class KeptTests(Contract, unittest.TestCase):
    can_drop = False

    def make(self):
        self.mine = DictStore()
        return kept(lambda meta: meta.kind == "change", self.mine)

    def test_kept_objects_are_read_from_memory(self):
        change = Change(1, "a", b"1")
        self.store.put_change(change)
        blob = self.store.put(b"cold")
        before = self.mine.calls["get"]
        self.store.get_change(change.hash())
        self.assertEqual(self.mine.calls["get"], before)
        self.store.get(blob)
        self.store.get(blob)
        self.assertEqual(self.mine.calls["get"], before + 2)


# endregion

# region: stores of your own


class LyingStore(DictStore):
    """Gives back something other than what it was given."""

    def get(self, hash):
        found = super().get(hash)
        return None if found is None else (found[0], found[1] + b"!")


class YourStoreTests(unittest.TestCase):
    def test_what_it_gives_back_is_checked(self):
        store = cached(LyingStore(), 0)
        name = store.put(b"true")
        with self.assertRaises(ValueError):
            store.get(name)
        with self.assertRaises(ValueError):
            store.get_change(store.put_change(Change(1, "a", b"x")))

    def test_what_it_raises_reaches_you_unchanged(self):
        class Failing(DictStore):
            def get(self, hash):
                raise ConnectionError("database away")

        store = cached(Failing(), 0)
        name = store.put(b"x")
        with self.assertRaisesRegex(ConnectionError, "database away"):
            store.get(name)

    def test_bad_answers_are_refused(self):
        class Wrong(DictStore):
            def get(self, hash):
                return "not a pair"

            def hashes(self):
                return ["not a hash"]

        store = cached(Wrong(), 0)
        name = store.put(b"x")
        with self.assertRaises(TypeError):
            store.get(name)
        with self.assertRaises(ValueError):
            store.hashes()

    def test_a_store_needs_all_four_methods(self):
        class Half:
            def put(self, hash, kind, body):
                pass

            def get(self, hash):
                return None

        with self.assertRaisesRegex(TypeError, "has no has"):
            cached(Half(), 10)
        with self.assertRaises(TypeError):
            layered(memory_store(), 5)

    def test_compositions_nest(self):
        slow = DictStore()
        store = cached(
            layered(memory_store(), placed(lambda m: 0, [kept(lambda m: True, slow)])),
            1 << 20,
        )
        hash = store.put_value({"deep": True})
        self.assertEqual(store.get_value(hash), {"deep": True})
        self.assertIn(hash, slow.objects)
        self.assertIn("cached(layered(memory_store()", repr(store))


# endregion

# region: refs


class RefsContract:
    def make(self):
        raise NotImplementedError

    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.refs = self.make()
        self.a = _core.hash_bytes("blob", b"a")
        self.b = _core.hash_bytes("blob", b"b")

    def tearDown(self):
        self.temporary.cleanup()

    def test_a_swap_happens_only_from_what_was_expected(self):
        head = "heads/player-1"
        self.assertIsNone(self.refs.read(head))
        self.assertFalse(self.refs.swap(head, self.a, self.b))
        self.assertTrue(self.refs.swap(head, None, self.a))
        self.assertFalse(self.refs.swap(head, None, self.b))
        self.assertEqual(self.refs.read(head), self.a)
        self.assertTrue(self.refs.swap(head, self.a, self.b))
        self.assertEqual(self.refs.read(head), self.b)
        self.assertTrue(self.refs.swap(head, self.b, self.b))

    def test_a_swap_to_none_removes(self):
        self.refs.swap("keyframe", None, self.a)
        self.assertFalse(self.refs.swap("keyframe", self.b, None))
        self.assertTrue(self.refs.swap("keyframe", self.a, None))
        self.assertIsNone(self.refs.read("keyframe"))
        self.assertEqual(self.refs.names(), [])
        self.assertTrue(self.refs.swap("never", None, None))

    def test_names_are_sorted(self):
        for name in ("z", "heads/b", "heads/a", "a.b-c_d"):
            self.refs.swap(name, None, self.a)
        self.assertEqual(self.refs.names(), ["a.b-c_d", "heads/a", "heads/b", "z"])

    def test_bad_names_and_hashes_are_refused(self):
        for bad in ("", "/x", "x/", "a//b", ".x", "a/../b", "x.lock", "a b", "é"):
            with self.assertRaises(ValueError, msg=bad):
                self.refs.read(bad)
            with self.assertRaises(ValueError, msg=bad):
                self.refs.swap(bad, None, self.a)
        with self.assertRaises(ValueError):
            self.refs.swap("head", None, "not a hash")
        self.assertEqual(self.refs.names(), [])

    def test_racing_swaps_make_one_winner(self):
        wins = []
        start = threading.Barrier(8)

        def race(i):
            start.wait()
            try:
                if self.refs.swap("head", None, _core.hash_bytes("blob", bytes([i]))):
                    wins.append(i)
            except FileExistsError:
                pass  # another held the lock: as good as losing

        threads = [threading.Thread(target=race, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(wins), 1)
        self.assertEqual(self.refs.read("head"), _core.hash_bytes("blob", bytes(wins)))


class MemoryRefsTests(RefsContract, unittest.TestCase):
    def make(self):
        return memory_refs()


class DirRefsTests(RefsContract, unittest.TestCase):
    def make(self):
        return dir_refs(self.root)

    def test_a_ref_is_a_file_holding_a_hash(self):
        self.refs.swap("heads/you", None, self.a)
        self.assertEqual(
            (self.root / "refs" / "heads" / "you").read_text(), self.a + "\n"
        )
        self.assertEqual(dir_refs(self.root).read("heads/you"), self.a)

    def test_a_held_lock_stops_a_swap_and_says_so(self):
        (self.root / "refs").mkdir()
        (self.root / "refs" / "head.lock").write_text("")
        with self.assertRaisesRegex(FileExistsError, "head.lock"):
            self.refs.swap("head", None, self.a)
        self.assertEqual(self.refs.names(), [])
        (self.root / "refs" / "head.lock").unlink()
        self.assertTrue(self.refs.swap("head", None, self.a))

    def test_a_damaged_ref_is_refused(self):
        self.refs.swap("head", None, self.a)
        (self.root / "refs" / "head").write_text("garbage")
        with self.assertRaises(ValueError):
            self.refs.read("head")


class RepositoryTests(unittest.TestCase):
    def test_in_memory_by_default(self):
        home = repository()
        self.assertIsNone(home.root)
        hash = home.store.put(b"x")
        self.assertTrue(home.refs.swap("head", None, hash))

    def test_in_a_directory_when_given_one(self):
        with TemporaryDirectory() as root:
            home = repository(root)
            hash = home.store.put_value({"state": 1})
            home.refs.swap("head", None, hash)
            again = repository(Path(root))
            self.assertEqual(
                again.store.get_value(again.refs.read("head")), {"state": 1}
            )
            self.assertTrue((Path(root) / "packs" / "1.pack").exists(), "packed")

    def test_the_layout_on_disk_is_passed_in(self):
        with TemporaryDirectory() as root:
            home = repository(root, dir_store)
            hash = home.store.put_value({"state": 1})
            home.refs.swap("head", None, hash)
            again = repository(root, dir_store)
            self.assertEqual(
                again.store.get_value(again.refs.read("head")), {"state": 1}
            )
            self.assertFalse((Path(root) / "packs").exists(), "not packed")
            loose = Path(root) / "objects" / "fj1" / hash[4:6] / hash[6:]
            self.assertTrue(loose.is_file(), "one file per object")

    def test_your_own_layout(self):
        made = []

        def counted(root):
            made.append(root)
            return memory_store()

        with TemporaryDirectory() as root:
            home = repository(root, counted)
            home.store.put(b"x")
            self.assertEqual(made, [Path(root)])
            self.assertEqual(len(home.store.hashes()), 1)


# endregion

# region: performance


class PerformanceTests(unittest.TestCase):
    """Slower isn't failing, but should be known: these print their times."""

    def test_putting_and_getting_changes(self):
        changes = [Change(i, "r", b'{"increment":1}') for i in range(10_000)]
        with TemporaryDirectory() as root:
            for name, store in (
                ("memory", memory_store()),
                ("dir", dir_store(root)),
                ("pack", pack_store(Path(root) / "p")),
                ("cached pack", cached(pack_store(Path(root) / "cp"), 1 << 24)),
                ("cached dir", cached(dir_store(Path(root) / "c"), 1 << 24)),
                ("your dict", cached(DictStore(), 0)),
            ):
                start = time.perf_counter()
                store.put_changes(changes)
                put = time.perf_counter() - start
                hashes = [c.hash() for c in changes]
                start = time.perf_counter()
                got = store.get_changes(hashes)
                read = time.perf_counter() - start
                self.assertEqual(len(got), len(changes))
                print(
                    f"\n{name} store, 10k changes: put {put * 1e3:.0f} ms, get {read * 1e3:.0f} ms",
                    end="",
                )
                self.assertLess(put + read, 30.0)


# endregion
