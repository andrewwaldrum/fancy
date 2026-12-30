"""The Rust core's log under Versioned: the cached state, checkpoints, sort
keys from Python, and what it does with failures."""

import gc
import json
import time
import unittest
import weakref
import pytest

from fancy_types import Value, Versioned, _core
from fancy_types.change import Change, ordered


def counting_log(order=None, apply=None):
    """A Versioned over an int that counts its applies."""
    calls = {"apply": 0}

    def add(state, edit):
        calls["apply"] += 1
        return state + edit if apply is None else apply(state, edit)

    extra = {} if order is None else {"order": order}
    log = Versioned(0, encode=lambda e: str(e).encode(), decode=int, apply=add, **extra)
    return log, calls


class CachedStateTests(unittest.TestCase):
    def test_each_write_is_applied_once(self):
        log, calls = counting_log()
        for _ in range(500):
            log.write_edit(1, replica="a")
            self.assertGreater(log.value, 0)
        self.assertEqual((log.value, calls["apply"]), (500, 500))

    def test_reads_without_writes_apply_nothing(self):
        log, calls = counting_log()
        log.write_edit(1, replica="a")
        log.value
        before = calls["apply"]
        for _ in range(10):
            log.value
        self.assertEqual(calls["apply"], before)

    def test_a_late_change_replays_from_a_checkpoint(self):
        log, calls = counting_log()
        for _ in range(1000):
            log.write_edit(1, replica="b")
        self.assertEqual(log.value, 1000)
        before = calls["apply"]
        log.merge_changes([Change(995, "a", b"7")])  # sorts before b's change at 995
        self.assertEqual(log.value, 1007)
        replayed = calls["apply"] - before
        self.assertLessEqual(replayed, 64 + 6)

    def test_apply_may_change_the_state_it_is_given(self):
        def append_in_place(state, edit):
            state.append(edit)
            return state

        log = Versioned(
            [], encode=str.encode, decode=bytes.decode, apply=append_in_place
        )
        for word in ["a", "b", "c"]:
            log.write_edit(word, replica="r")
        self.assertEqual(log.value, ["a", "b", "c"])
        log.merge_changes(
            [Change(1, "a", b"z")]
        )  # sorts first: a replay from the start
        self.assertEqual(log.value, ["z", "a", "b", "c"])
        self.assertEqual(log.make_keyframe(1).state, ["z", "a"])  # both at clock 1
        self.assertEqual(log.value, ["z", "a", "b", "c"])

    def test_reading_never_aliases_the_cache(self):
        items = Value([[1]], replica="a")
        items.value[0].append(2)
        items[0].append(3)
        self.assertEqual(items.value, [[1]])

    def test_a_failing_apply_fails_the_read_not_the_write(self):
        def picky(state, edit):
            if edit == 13:
                raise ValueError("unlucky")
            return state + edit

        log, _ = counting_log(apply=picky)
        log.write_edit(1, replica="a")
        hash = log.write_edit(13, replica="a")
        with self.assertRaises(ValueError):
            log.value
        with self.assertRaises(ValueError):
            log.value
        log.log.retire_change(hash, 2)
        self.assertEqual(log.value, 1)


class SortKeyTests(unittest.TestCase):
    def test_a_python_order_sorts_as_ordered_does(self):
        order = lambda change: (-change.clock, change.replica)  # noqa: E731
        log, _ = counting_log(order=order)
        changes = [Change(c, r, b"1") for c in range(1, 20) for r in "abc"]
        log.merge_changes(changes)
        expected = ordered({c.hash(): c for c in changes}, order)
        self.assertEqual(log.changes(), expected)

    def test_keys_that_cant_compare_raise(self):
        log, _ = counting_log(order=lambda c: c.clock if c.replica == "a" else "x")
        log.merge_changes([Change(1, "a", b"1")])
        with self.assertRaises(TypeError):
            log.merge_changes([Change(2, "b", b"1")])

    def test_a_failing_key_raises_and_keeps_nothing(self):
        def key(change):
            if change.replica == "bad":
                raise KeyError("no order for bad")
            return change.clock

        log, _ = counting_log(order=key)
        with self.assertRaises(KeyError):
            log.merge_changes([Change(1, "bad", b"1")])
        self.assertEqual(log.hashes(), set())


class UndoTests(unittest.TestCase):
    def test_an_undo_of_something_that_isnt_a_hash_cancels_nothing(self):
        log = Versioned(
            0,
            encode=lambda e: json.dumps(e).encode(),
            decode=json.loads,
            apply=lambda s, e: s + e,
            undoes=lambda e: e[1] if isinstance(e, list) else None,
        )
        log.write_edit(5, replica="a")
        log.write_edit(["undo", "nonsense"], replica="a")
        self.assertEqual((log.value, len(log.applied_changes())), (5, 1))


class LifetimeTests(unittest.TestCase):
    def test_a_dropped_versioned_is_collected(self):
        log, _ = counting_log()
        log.write_edit(1, replica="a")
        gone = weakref.ref(log)
        del log
        gc.collect()
        self.assertIsNone(gone())


class ChangeClassTests(unittest.TestCase):
    def test_equal_by_hash_and_hashable(self):
        a, b = Change(1, "a", b"x"), Change(1, "a", b"x")
        self.assertEqual(a, b)
        self.assertEqual(len({a, b}), 1)
        self.assertNotEqual(a, Change(1, "a", b"y"))
        self.assertNotEqual(a, "not a change")

    def test_repr_pickle_and_copy(self):
        import copy
        import pickle

        change = Change(3, "zoë", b"\x00x", ())
        self.assertEqual(
            repr(change), "Change(clock=3, replica='zoë', payload=b'\\x00x', covers=())"
        )
        self.assertEqual(pickle.loads(pickle.dumps(change)), change)
        self.assertIs(copy.deepcopy(change), change)

    def test_clock_must_fit_u64(self):
        with self.assertRaises(OverflowError):
            Change(-1, "a", b"")
        with self.assertRaises(OverflowError):
            Change(2**64, "a", b"")
        self.assertEqual(Change(2**64 - 1, "a", b"").clock, 2**64 - 1)

    def test_fields_are_read_only(self):
        with self.assertRaises(AttributeError):
            Change(1, "a", b"x").clock = 2


class PullTests(unittest.TestCase):
    """What a pull takes, compared natively between two core logs."""

    def counter(self):
        return _core.Log(0, lambda state, change: state + 1, lambda state: state)

    def test_lacking_from_skips_held_and_retired(self):
        a, b = self.counter(), self.counter()
        shared = b.write_change("b", b"1")
        a.merge_changes([shared])
        gone = b.write_change("b", b"2")
        kept = b.write_change("b", b"3")
        a.retire_change(gone.hash(), gone.clock)
        self.assertEqual(a.lacking_changes_from(b), [kept])
        self.assertEqual(a.lacking_changes_from(a), [])
        self.assertEqual(self.counter().lacking_changes_from(self.counter()), [])

    def test_lacking_from_crosses_log_kinds(self):
        values = _core.ValueLog({})
        change = values.write_change("v", b'["set_in",["a"],1]')
        self.assertEqual(self.counter().lacking_changes_from(values), [change])
        with self.assertRaises(TypeError):
            values.lacking_changes_from([change])

    def test_see_changes(self):
        log = self.counter()
        log.see_changes([])
        self.assertEqual(log.clock, 0)
        log.see_changes([Change(7, "x", b""), Change(3, "y", b"")])
        self.assertEqual(log.clock, 7)
        self.assertGreater(log.write_change("a", b"").clock, 7)


class SquashPartsTests(unittest.TestCase):
    """The pieces a squash takes from the core: the run's active changes,
    one change covering a run, and the swap of a run for its replacements."""

    def test_combine_run_takes_the_latest_clock_and_every_cover(self):
        a, b = Change(3, "a", b"1"), Change(9, "b", b"2")
        first = Change.combine_run("squash", b"3", [a, b])
        self.assertEqual((first.clock, first.replica), (9, "squash"))
        self.assertEqual(set(first.covers), {a.hash(), b.hash()})
        c = Change(4, "a", b"4")
        second = Change.combine_run("squash", b"7", [c, first])
        self.assertEqual(
            set(second.covers), {a.hash(), b.hash(), c.hash(), first.hash()}
        )
        self.assertEqual(second, Change.combine_run("squash", b"7", [first, c]))

    def test_combine_run_nothing_is_none(self):
        self.assertIsNone(Change.combine_run("squash", b"", []))
        self.assertIsNone(Change.combine_run("squash", b"", iter(())))

    def test_combine_run_refuses_what_isnt_a_change(self):
        with self.assertRaises(TypeError):
            Change.combine_run("squash", b"", [Change(1, "a", b"1"), "nope"])
        with self.assertRaises(TypeError):
            Change.combine_run("squash", b"", 5)

    def test_active_through_leaves_out_undos_and_later_changes(self):
        log = Versioned(
            0,
            encode=lambda e: json.dumps(e).encode(),
            decode=json.loads,
            apply=lambda s, e: s + e,
            undoes=lambda e: e if isinstance(e, str) else None,
        )
        a = log.write_edit(1, replica="r")
        b = log.write_edit(2, replica="r")
        log.write_edit(b, replica="r")
        log.write_edit(4, replica="r")
        self.assertEqual([c.hash() for c in log.log.applied_changes_through(3)], [a])
        self.assertEqual(len(log.log.applied_changes_through(None)), 2)
        self.assertEqual(log.log.applied_changes_through(0), [])

    def test_replace_keeps_replacements_and_retires_the_rest(self):
        log, _ = counting_log()
        for _ in range(10):
            log.write_edit(1, replica="r")
        run = log.log.changes()
        kept = run[4]
        combined = Change.combine_run("squash", b"9", [c for c in run if c != kept])
        log.log.replace_run(run, [combined, kept])
        self.assertEqual(log.value, 10)
        self.assertEqual(len(log.log), 2)
        log.merge_changes(run)
        self.assertEqual((log.value, len(log.log)), (10, 2))

    def test_replace_with_nothing_changes_nothing(self):
        log, _ = counting_log()
        log.write_edit(1, replica="r")
        log.log.replace_run([], [])
        self.assertEqual((log.value, len(log.log)), (1, 1))

    def test_replace_refuses_what_isnt_a_change(self):
        log, _ = counting_log()
        log.write_edit(1, replica="r")
        with self.assertRaises(TypeError):
            log.log.replace_run([1], [])
        self.assertEqual(log.value, 1)


@pytest.mark.performance
class PerformanceTests(unittest.TestCase):
    """Not pass/fail on speed: prints the numbers, and fails only far from
    what the core should manage."""

    def test_ten_thousand_appends(self):
        items = Value([], replica="a")
        start = time.perf_counter()
        for i in range(10_000):
            items.append(i)
        seconds = time.perf_counter() - start
        print(f"\n10,000 Value.append: {seconds * 1e3:.0f} ms")
        self.assertEqual(len(items), 10_000)
        self.assertLess(seconds, 10)

    def test_merging_late_changes_into_a_long_log(self):
        log, _ = counting_log()
        for _ in range(20_000):
            log.write_edit(1, replica="b")
        log.value
        start = time.perf_counter()
        for clock in range(19_000, 20_000, 10):
            log.merge_changes([Change(clock, "a", b"1")])
            log.value
        seconds = time.perf_counter() - start
        print(f"\n100 late merges into 20,000 changes: {seconds * 1e3:.0f} ms")
        self.assertEqual(log.value, 20_100)
        self.assertLess(seconds, 5)


if __name__ == "__main__":
    unittest.main()
