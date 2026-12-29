"""A Versioned at rest: saved to a store under a ref, loaded back, merged
at the ref, settled into keyframes whose history stays at rest."""

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fancy_types import Change, Value, Versioned, _core, combine_with, repository
from fancy_types.at_rest import (
    StateCodec,
    changes_at_rest,
    history,
    load,
    save,
    settle,
    take,
    write_through,
)
from fancy_types.store import Repository, memory_refs, memory_store


def counter(initial=0):
    return Versioned(
        initial,
        encode=lambda edit: str(edit).encode(),
        decode=int,
        apply=lambda state, edit: state + edit,
    )


def tags():
    """A log over a set: a state that isn't JSON, so it needs a codec."""
    return Versioned(
        frozenset(),
        encode=str.encode,
        decode=bytes.decode,
        apply=lambda state, edit: state | {edit},
    )


SET_STATE = StateCodec(to_json=sorted, of_json=frozenset)


class Places:
    """Each test runs in memory and in a directory."""

    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def homes(self):
        return {"memory": repository(), "dir": repository(self.root / "home")}


# region: save and load


class SaveLoadTests(Places, unittest.TestCase):
    def test_a_value_comes_back(self):
        for where, home in self.homes().items():
            with self.subTest(where):
                mine = Value({}, replica="a")
                for i in range(50):
                    mine.set_in(["keys", str(i % 7)], i)
                head = save(mine, home, "heads/a")
                again = Value({}, replica="a")
                self.assertEqual(load(again, home, "heads/a"), head)
                self.assertEqual(again.value, mine.value)
                self.assertEqual(again.clock, mine.clock)
                self.assertEqual(again.hashes(), mine.hashes())

    def test_it_is_all_at_rest_after_a_restart(self):
        mine = counter()
        for _ in range(20):
            mine.write(1, replica="a")
        save(mine, repository(self.root), "head")
        again = counter()
        load(again, repository(self.root), "head")
        self.assertEqual(again.value, 20)
        again.write(1, replica="b")
        self.assertGreater(again.clock, 20, "the clock came back too")

    def test_a_state_that_isnt_json_takes_a_codec(self):
        home = repository()
        mine = tags()
        for tag in ("b", "a", "c"):
            mine.write(tag, replica="r")
        with self.assertRaises(TypeError):
            save(mine, home, "tags")
        save(mine, home, "tags", SET_STATE)
        again = tags()
        load(again, home, "tags", SET_STATE)
        self.assertEqual(again.value, frozenset("abc"))

    def test_loading_what_isnt_there_takes_nothing(self):
        home = repository()
        mine = counter()
        self.assertIsNone(load(mine, home, "nothing"))
        self.assertEqual((mine.value, len(mine.hashes())), (0, 0))
        self.assertEqual(history(home, "nothing"), [])

    def test_an_empty_log_saves(self):
        home = repository()
        head = save(counter(), home, "empty")
        found = _core.read_head(home.store, head)
        self.assertEqual(
            (found["changes"], found["clock"], found["base"]), ([], 0, None)
        )
        again = counter()
        self.assertEqual(load(again, home, "empty"), head)

    def test_saving_nothing_new_leaves_the_ref(self):
        home = repository()
        mine = counter()
        mine.write(1, replica="a")
        first = save(mine, home, "head")
        self.assertEqual(save(mine, home, "head"), first)
        self.assertEqual(history(home, "head"), [first])
        mine.write(1, replica="a")
        second = save(mine, home, "head")
        self.assertEqual(history(home, "head"), [second, first])

    def test_another_initial_state_is_refused(self):
        home = repository()
        save(counter(0), home, "head")
        with self.assertRaisesRegex(ValueError, "another initial state"):
            load(counter(5), home, "head")
        with self.assertRaisesRegex(ValueError, "another initial state"):
            save(counter(5), home, "head")

    def test_bad_names_are_refused(self):
        with self.assertRaises(ValueError):
            save(counter(), repository(), "../outside")
        with self.assertRaises(ValueError):
            load(counter(), repository(), "")

    def test_a_head_is_canonical_json_of_kind_head(self):
        home = repository()
        mine = counter()
        mine.write(1, replica="a")
        head = save(mine, home, "head")
        kind, body = home.store.get(head)
        found = json.loads(body)
        self.assertEqual(kind, "head")
        self.assertEqual(_core.hash_value("head", found), head)
        self.assertEqual(
            sorted(found), ["base", "changes", "clock", "previous", "retired", "state"]
        )
        self.assertEqual(home.store.get_value(found["state"]), 0)
        self.assertEqual(home.store.get(found["state"])[0], "log-state")


# endregion

# region: meeting at a ref


class MergeAtTheRefTests(Places, unittest.TestCase):
    def test_two_replicas_saving_under_one_name_merge(self):
        for where, home in self.homes().items():
            with self.subTest(where):
                alice, bob = Value(0, replica="alice"), Value(0, replica="bob")
                alice += 2
                bob += 3
                save(alice, home, "shared")
                save(bob, home, "shared")
                self.assertEqual(bob.value, 5, "bob took alice's first")
                save(alice, home, "shared")
                self.assertEqual(alice.value, 5)
                fresh = Value(0, replica="carol")
                load(fresh, home, "shared")
                self.assertEqual(fresh.value, 5)

    def test_a_save_that_loses_the_race_takes_the_winner_and_retries(self):
        home = repository()
        winner = counter()
        winner.write(10, replica="w")

        class RacingRefs:
            """Lets the winner save just before the first swap."""

            def __init__(self, refs):
                self.refs, self.raced = refs, False

            def read(self, name):
                return self.refs.read(name)

            def swap(self, name, expected, new):
                if not self.raced:
                    self.raced = True
                    save(winner, home, name)
                return self.refs.swap(name, expected, new)

        loser = counter()
        loser.write(1, replica="l")
        racing = Repository(home.store, RacingRefs(home.refs), None)
        head = save(loser, racing, "head")
        self.assertEqual(home.refs.read("head"), head)
        self.assertEqual(loser.value, 11)
        self.assertEqual(len(history(home, "head")), 2)

    def test_a_held_lock_is_said(self):
        home = repository(self.root)
        save(counter(), home, "head")
        (self.root / "refs" / "head.lock").write_text("")
        mine = counter()
        mine.write(1, replica="a")
        with self.assertRaises(FileExistsError):
            save(mine, home, "head")


# endregion

# region: history


class SettleTests(Places, unittest.TestCase):
    def test_settled_history_leaves_memory_and_stays_at_rest(self):
        for where, home in self.homes().items():
            with self.subTest(where):
                mine = counter()
                for _ in range(100):
                    mine.write(1, replica="a")
                head = settle(mine, home, "head", 90)
                self.assertEqual(mine.value, 100)
                self.assertEqual(len(mine.hashes()), 10, "90 left memory")
                heads = history(home, "head")
                self.assertEqual((heads[0], len(heads)), (head, 2))
                self.assertEqual(len(changes_at_rest(home, heads[1])), 100)
                self.assertEqual(len(changes_at_rest(home, heads[0])), 10)

    def test_a_fresh_log_starts_from_the_keyframe(self):
        home = repository()
        mine = counter()
        for _ in range(30):
            mine.write(1, replica="a")
        settle(mine, home, "head", 20)
        again = counter()
        load(again, home, "head")
        self.assertEqual(
            (again.value, again.base.clock, again.base.state), (30, 20, 20)
        )
        self.assertEqual(len(again.hashes()), 10)

    def test_a_log_behind_the_keyframe_catches_up_to_it(self):
        home = repository()
        behind, ahead = counter(), counter()
        for _ in range(5):
            behind.write(1, replica="b")
        ahead.merge(behind.log.changes())
        for _ in range(5):
            ahead.write(1, replica="a")
        settle(ahead, home, "head", ahead.clock)
        load(behind, home, "head")
        self.assertEqual(behind.value, 10)
        self.assertEqual(behind.base.clock, ahead.clock)

    def test_an_older_keyframe_doesnt_move_a_newer_base(self):
        home = repository()
        old = counter()
        for _ in range(10):
            old.write(1, replica="a")
        settle(old, home, "old", 5)
        newer = counter()
        newer.merge(old.log.changes())
        newer.rebase(old.keyframe())
        base = newer.base.clock
        load(newer, home, "old")
        self.assertEqual((newer.base.clock, newer.value), (base, 10))

    def test_a_missing_change_is_said(self):
        home = repository(self.root)
        mine = counter()
        mine.write(1, replica="a")
        change = mine.log.changes()[0]
        head = save(mine, home, "head")
        self.assertEqual(home.store.retain(lambda m: m.hash != change.hash()), 1)
        with self.assertRaises(KeyError):
            load(counter(), home, "head")
        with self.assertRaises(KeyError):
            changes_at_rest(home, head)

    def test_a_damaged_head_is_said(self):
        home = repository()
        hash = home.store.put_value({"not": "a head"}, "head")
        home.refs.swap("head", None, hash)
        with self.assertRaises(ValueError):
            load(counter(), home, "head")
        with self.assertRaises(KeyError):
            take(counter(), home.store, _core.hash_bytes("blob", b"nowhere"))


# endregion

# region: write-through and squash


class WriteThroughTests(unittest.TestCase):
    def test_each_change_taken_is_put(self):
        store = memory_store()
        mine = counter()
        mine.write(1, replica="a")
        write_through(mine, store)
        self.assertEqual(len(store.hashes()), 1, "what it held is put at once")
        written = mine.write(2, replica="a")
        self.assertIn(written, store)
        other = counter()
        other.write(5, replica="b")
        mine.merge(other.log.changes())
        self.assertEqual(len(store.hashes()), 3)
        write_through(mine, None)
        mine.write(3, replica="a")
        self.assertEqual(len(store.hashes()), 3, "None stops")

    def test_a_squash_puts_what_replaces_the_run(self):
        store = memory_store()
        mine = counter()
        write_through(mine, store)
        for _ in range(10):
            mine.write(1, replica="a")
        (combined,) = mine.squash(
            method=combine_with(lambda before, after: after - before)
        )
        self.assertEqual(store.get_change(combined).payload, b"10")

    def test_a_store_of_your_own_gets_them(self):
        class Mine:
            def __init__(self):
                self.objects = {}

            def put(self, hash, kind, body):
                self.objects[hash] = (kind, body)

            def get(self, hash):
                return self.objects.get(hash)

            def has(self, hash):
                return hash in self.objects

            def hashes(self):
                return list(self.objects)

        store = Mine()
        mine = counter()
        write_through(mine, store)
        hash = mine.write(1, replica="a")
        self.assertEqual(store.objects[hash][0], "change")

    def test_a_failing_store_fails_the_write_and_says_so(self):
        class Full:
            def put(self, hash, kind, body):
                raise OSError("disk full")

            get = has = lambda self, hash: None
            hashes = lambda self: []

        mine = counter()
        write_through(mine, Full())
        with self.assertRaisesRegex(OSError, "disk full"):
            mine.write(1, replica="a")
        self.assertEqual(mine.value, 1, "the change is held; only the put failed")

    def test_retired_changes_stay_retired_after_a_load(self):
        home = repository()
        mine = counter()
        for _ in range(10):
            mine.write(1, replica="a")
        originals = mine.log.changes()
        mine.squash(method=combine_with(lambda before, after: after - before))
        save(mine, home, "head")
        again = counter()
        load(again, home, "head")
        again.merge(originals)
        self.assertEqual((again.value, len(again.hashes())), (10, 1))


# endregion

# region: performance


class YourOwnTests(unittest.TestCase):
    """Refs and codecs of your own: what they raise reaches you as raised."""

    def saved(self, refs, codec=None, mine=None):
        mine = mine or counter()
        mine.write(1, replica="a")
        return save(mine, Repository(memory_store(), refs, None), "h", codec)

    def test_what_your_refs_raise_reaches_you(self):
        class NoSwaps:
            def read(self, name):
                return None

            def swap(self, name, expected, new):
                raise RuntimeError("no swaps today")

        with self.assertRaisesRegex(RuntimeError, "no swaps today"):
            self.saved(NoSwaps())

    def test_refs_that_dont_give_a_hash_are_refused(self):
        class Odd:
            def __init__(self, read):
                self.read = lambda name: read

            def swap(self, name, expected, new):
                return True

        for read in ["not a hash", 7]:
            with self.assertRaises((ValueError, TypeError), msg=read):
                self.saved(Odd(read))

    def test_refs_without_a_method_are_refused(self):
        class ReadOnly:
            def read(self, name):
                return None

        with self.assertRaises(AttributeError):
            self.saved(ReadOnly())

    def test_what_your_codec_raises_reaches_you(self):
        def refuse(state):
            raise LookupError("no json for you")

        with self.assertRaisesRegex(LookupError, "no json for you"):
            self.saved(memory_refs(), StateCodec(refuse, refuse))

    def test_a_codec_that_gives_what_isnt_json_is_refused(self):
        with self.assertRaises(TypeError):
            self.saved(memory_refs(), StateCodec(lambda s: {1, 2}, frozenset))

    def test_a_value_takes_a_codec_too(self):
        home = repository()
        doubled = StateCodec(lambda s: {"half": s}, lambda j: j["half"])
        mine = Value(3, replica="a")
        mine += 1
        save(mine, home, "v", doubled)
        again = Value(3, replica="a")
        load(again, home, "v", doubled)
        self.assertEqual(again.value, 4)
        with self.assertRaisesRegex(ValueError, "another initial state"):
            load(Value(3, replica="a"), home, "v")  # kept as {"half": 3}


class PerformanceTests(unittest.TestCase):
    """Slower isn't failing, but should be known: these print their times."""

    def test_saving_and_loading(self):
        for size, where in ((100_000, "memory"), (10_000, "dir")):
            with TemporaryDirectory() as root:
                home = repository() if where == "memory" else repository(root)
                mine = Value(0, replica="a")
                for _ in range(size):
                    mine += 1
                start = time.perf_counter()
                save(mine, home, "head")
                saved = time.perf_counter() - start
                start = time.perf_counter()
                save(mine, home, "head")
                resaved = time.perf_counter() - start
                start = time.perf_counter()
                again = Value(0, replica="a")
                load(again, home, "head")
                self.assertEqual(again.value, size)
                loaded = time.perf_counter() - start
                print(
                    f"\n{where}, {size:,} changes: save {saved * 1e3:.0f} ms,"
                    f" again with nothing new {resaved * 1e3:.0f} ms,"
                    f" load {loaded * 1e3:.0f} ms",
                    end="",
                )
                self.assertLess(saved + loaded, 60.0)


# endregion
