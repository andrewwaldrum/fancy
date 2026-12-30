"""The core's native Value log: conversion, native edits against the
Python edits, native reads, the shared cache, and performance."""

from __future__ import annotations

import copy
import gc
import json
import random
import time
import unittest
import weakref
import pytest

from fancy_types import _core
from fancy_types.value import Value, apply_edit, encode_edit

# region: helpers


def native_after(state, edits):
    """The state a ValueLog reaches from `state` with `edits`."""
    log = _core.ValueLog(state)
    for edit in edits:
        log.write_change("a", encode_edit(edit))
    return log.copy_state()


def random_path(rng, state):
    path, here = [], state
    for _ in range(rng.randint(1, 3)):
        if isinstance(here, dict) and here and rng.random() < 0.7:
            key = rng.choice(sorted(here))
        elif isinstance(here, list) and here:
            key = rng.randrange(-len(here) - 1, len(here) + 1)
        else:
            key = rng.choice("abcxyz")
        path.append(key)
        try:
            here = here[key]
        except (KeyError, IndexError, TypeError):
            break
    return path


def random_edit(rng, state):
    path = random_path(rng, state)
    kind = rng.choice(
        ["set_in", "set_in", "delete_in", "set_item", "append", "increment"]
    )
    if kind == "set_in":
        return ["set_in", path, rng.choice([1, 2.5, "s", {"n": [1]}, [2, 3], None])]
    if kind == "delete_in":
        return ["delete_in", path]
    if kind == "set_item":
        return ["set_item", path[0], rng.randint(0, 9)]
    if kind == "increment":
        return ["increment", rng.choice([1, -2, 0.5])]
    return ["append", rng.randint(0, 9)]


# endregion

# region: conversion


class ConversionTests(unittest.TestCase):
    def test_json_values_round_trip(self):
        for value in [
            None,
            True,
            0,
            -(2**63),
            2**64 - 1,
            1.5,
            -0.0,
            "",
            "é\u2028",
            [],
            {},
            {"a": [1, {"b": None}], "": "x"},
            {1, "a", None, 2.5},
            set(),
        ]:
            log = _core.ValueLog(value)
            self.assertEqual(log.copy_state(), value)
            self.assertEqual(type(log.copy_state()), type(value))

    def test_tuples_and_frozensets_come_back_as_lists_and_sets(self):
        self.assertEqual(_core.ValueLog((1, (2,))).copy_state(), [1, [2]])
        self.assertEqual(_core.ValueLog(frozenset({1})).copy_state(), {1})

    def test_refuses_what_has_no_json(self):
        for value, error in [
            (2**64, ValueError),
            (-(2**63) - 1, ValueError),
            (float("nan"), ValueError),
            (float("inf"), ValueError),
            ({1: "a"}, TypeError),
            (object(), TypeError),
            ({(1, 2)}, TypeError),
            (b"bytes", TypeError),
        ]:
            with self.assertRaises(error, msg=repr(value)):
                _core.ValueLog(value)

    def test_depth_limit(self):
        deep = []
        for _ in range(_core.MAX_DEPTH - 1):
            deep = [deep]
        _core.ValueLog(deep)
        with self.assertRaises(ValueError):
            _core.ValueLog([deep])

    def test_sets_keep_one_and_true_apart(self):
        log = _core.ValueLog(set())
        log.write_change("a", encode_edit(["add", 1]))
        log.write_change("a", encode_edit(["add", True]))
        self.assertEqual(log.state_length(), 2)

    def test_initial_is_copied(self):
        initial = {"a": [1]}
        v = Value(initial, replica="a")
        initial["a"].append(2)
        self.assertEqual(v.value, {"a": [1]})


# endregion

# region: edits


class NativeEditTests(unittest.TestCase):
    """The core applies an edit as apply_edit does, and fails where it
    does."""

    def test_random_edits_match_python(self):
        rng = random.Random(11)
        for _ in range(300):
            pure = {"a": {"b": [1, {"c": 2}]}, "x": [0, 1, 2], "s": "text", "n": 3}
            log = _core.ValueLog(pure)
            for _ in range(20):
                edit = random_edit(rng, pure)
                try:
                    expected = apply_edit(pure, edit)
                    encode_edit(edit)
                except Exception:
                    with self.assertRaises(Exception, msg=edit):
                        native_after(pure, [edit])
                    continue
                log.write_change("a", encode_edit(edit))
                self.assertEqual(log.copy_state(), expected, edit)
                pure = expected

    def test_increments(self):
        self.assertEqual(native_after(1, [["increment", 2]]), 3)
        self.assertEqual(native_after(1, [["increment", 0.5]]), 1.5)
        self.assertEqual(native_after(2**63 - 1, [["increment", 1]]), 2**63)
        with self.assertRaises(OverflowError):
            native_after(2**64 - 1, [["increment", 1]])

    def test_errors_name_python_types(self):
        cases = [
            (1, ["append", 1], TypeError),
            ([0], ["set_item", 5, 1], IndexError),
            ({}, ["explode"], ValueError),
            ({}, ["set_item", 1, 1], TypeError),
            ({"a": 1}, ["set_in", ["a", "b"], 1], TypeError),
            ([], ["delete_in", [0]], IndexError),
        ]
        for state, edit, error in cases:
            with self.assertRaises(error, msg=edit):
                native_after(state, [edit])

    def test_a_bad_payload_fails_the_read_not_the_write(self):
        log = _core.ValueLog([])
        log.write_change("a", b"not json")
        with self.assertRaises(ValueError):
            log.copy_state()

    def test_order_key_is_used(self):
        backwards = lambda change: -change.clock
        log = _core.ValueLog([], key=backwards)
        for item in range(3):
            log.write_change("a", encode_edit(["append", item]))
        self.assertEqual(log.copy_state(), [2, 1, 0])


# endregion

# region: reads


class NativeReadTests(unittest.TestCase):
    def test_reads_match_python(self):
        for state in [
            {"a": [1, 2], "b": "x"},
            [1, [2], "s"],
            "héllo",
            0,
            7,
            0.0,
            None,
            True,
            set(),
            {3},
        ]:
            v = Value(state, replica="a")
            self.assertEqual(bool(v), bool(state), state)
            self.assertEqual(repr(v), repr(state))
            self.assertEqual(v.log.state_type_name(), type(state).__name__)
            try:
                expected = len(state)
            except TypeError:
                with self.assertRaises(TypeError):
                    len(v)
            else:
                self.assertEqual(len(v), expected)

    def test_items_match_python(self):
        state = {"a": [1, {"b": 2}], "s": "héllo"}
        v = Value(state, replica="a")
        self.assertEqual(v["a"], [1, {"b": 2}])
        with self.assertRaises(KeyError):
            v["missing"]
        with self.assertRaises(KeyError):
            v[1]
        items = Value([10, 20, 30], replica="a")
        self.assertEqual((items[0], items[-1], items[True]), (10, 30, 20))
        self.assertEqual(items[1:], [20, 30])
        with self.assertRaises(IndexError):
            items[3]
        with self.assertRaises(IndexError):
            items[-4]
        with self.assertRaises(TypeError):
            items["a"]
        text = Value("héllo", replica="a")
        self.assertEqual((text[1], text[-1]), ("é", "o"))
        with self.assertRaises(TypeError):
            Value(1, replica="a")[0]
        with self.assertRaises(TypeError):
            Value({1}, replica="a")[0]

    def test_items_are_copies(self):
        v = Value({"a": [1]}, replica="a")
        v["a"].append(2)
        self.assertEqual(v.value, {"a": [1]})

    def test_contains_matches_python(self):
        self.assertIn("a", Value({"a": 1}, replica="r"))
        self.assertNotIn("b", Value({"a": 1}, replica="r"))
        self.assertNotIn(1, Value({"a": 1}, replica="r"))
        self.assertIn(1.0, Value([1], replica="r"))
        self.assertIn(True, Value({1}, replica="r"))
        self.assertIn("ll", Value("hello", replica="r"))

    def test_equality(self):
        a, b = Value({"x": 1}, replica="a"), Value({"x": 1.0}, replica="b")
        self.assertEqual(a, b)
        self.assertFalse(a.same_value(b))
        self.assertTrue(a.same_value(a))
        self.assertEqual(a, {"x": 1})
        self.assertNotEqual(a, Value({"x": 2}, replica="c"))

    def test_current_is_shared_until_a_write(self):
        v = Value({"a": 1}, replica="a")
        first = v.log.current_state()
        self.assertIs(v.log.current_state(), first)
        v["b"] = 2
        self.assertIsNot(v.log.current_state(), first)
        self.assertEqual(first, {"a": 1})
        self.assertEqual(v.log.current_state(), {"a": 1, "b": 2})

    def test_value_is_a_new_copy(self):
        v = Value({"a": [1]}, replica="a")
        v.value["a"].append(2)
        self.assertEqual(v.value, {"a": [1]})

    def test_keyframes_survive_later_writes(self):
        v = Value({"a": [1]}, replica="a")
        v.set_in(["a"], [2])
        frame = v.make_keyframe()
        v.set_in(["a"], [3])
        self.assertEqual(frame.state, {"a": [2]})
        w = Value({}, replica="b")
        w.rebase_onto(frame)
        self.assertEqual(w.value, {"a": [2]})


# endregion

# region: garbage collection


class CollectionTests(unittest.TestCase):
    def test_an_order_holding_its_value_is_collected(self):
        class Holder:
            pass

        holder = Holder()
        v = Value([], replica="a", order=lambda change: (change.clock, holder))
        holder.v = v
        ref = weakref.ref(v)
        del v, holder
        gc.collect()
        self.assertIsNone(ref())


# endregion

# region: performance


@pytest.mark.performance
class PerformanceTests(unittest.TestCase):
    def test_appends_are_linear(self):
        def time_appends(n):
            v = Value([], replica="a")
            started = time.perf_counter()
            for i in range(n):
                v.append(i)
            len(v)
            return time.perf_counter() - started

        small, large = time_appends(2_000), time_appends(20_000)
        print(f"\n20k native appends: {large * 1e3:.1f} ms")
        self.assertLess(large, small * 10 * 3)

    def test_a_late_change_replays_without_copying(self):
        big = {f"k{i}": i for i in range(50_000)}
        alice, bob = Value(big, replica="alice"), Value(big, replica="bob")
        for i in range(200):
            alice.set_in([f"k{i}"], -i)
        bob.set_in(["late"], 1)
        started = time.perf_counter()
        alice.merge_changes(bob.changes())
        len(alice)
        elapsed = time.perf_counter() - started
        print(f"\nlate merge into 50k-key value: {elapsed * 1e3:.2f} ms")
        self.assertLess(elapsed, 0.05)

    def test_snapshots_cost_nothing(self):
        v = Value({f"k{i}": [i] for i in range(50_000)}, replica="a")
        started = time.perf_counter()
        for i in range(1000):
            v.set_in([f"k{i}"], i)
        elapsed = time.perf_counter() - started
        print(f"\n1000 writes to a 50k-key value: {elapsed * 1e3:.1f} ms")
        self.assertLess(elapsed, 0.2)


# endregion


if __name__ == "__main__":
    unittest.main()
