"""Value: a Versioned that reads and edits like the int, dict, list or set
it holds."""

import random
import unittest
import pytest

from fancy_types import Value
from fancy_types.value import apply_edit
from helpers import pull, replicas, sync, sync_all


class ApplyEditTests(unittest.TestCase):
    def test_increment(self):
        self.assertEqual(apply_edit(1, ["increment", 2]), 3)

    def test_set_item(self):
        self.assertEqual(apply_edit({}, ["set_item", "k", 1]), {"k": 1})
        self.assertEqual(apply_edit([0, 0], ["set_item", 1, 5]), [0, 5])

    def test_append(self):
        self.assertEqual(apply_edit([1], ["append", 2]), [1, 2])

    def test_add(self):
        self.assertEqual(apply_edit({1}, ["add", 2]), {1, 2})

    def test_does_not_modify_its_input(self):
        for state, edit in [
            ({"a": 1}, ["set_item", "b", 2]),
            ([1], ["set_item", 0, 9]),
            ([1], ["append", 2]),
            ({1}, ["add", 2]),
        ]:
            before = state.copy()
            apply_edit(state, edit)
            self.assertEqual(state, before, edit)

    def test_unknown_edit(self):
        with self.assertRaises(ValueError):
            apply_edit({}, ["explode"])


class RandomEditTests(unittest.TestCase):
    """apply_edit never changes what it's given, and a Value written the
    same edits holds what apply_edit makes: the core's rules, one copy."""

    def random_path(self, rng, state):
        path, here = [], state
        for _ in range(rng.randint(1, 3)):
            if isinstance(here, dict) and here and rng.random() < 0.7:
                key = rng.choice(sorted(here))
            elif isinstance(here, list) and here:
                key = rng.randrange(-1, len(here) + 1)
            else:
                key = rng.choice("abcxyz")
            path.append(key)
            try:
                here = here[key]
            except (KeyError, IndexError, TypeError):
                break
        return path

    def random_edit(self, rng, state):
        path = self.random_path(rng, state)
        kind = rng.choice(["set_in", "set_in", "delete_in", "set_item", "append"])
        if kind == "set_in":
            return ["set_in", path, rng.choice([1, "s", {"n": [1]}, [2, 3], None])]
        if kind == "delete_in":
            return ["delete_in", path]
        if kind == "set_item":
            return ["set_item", path[0], rng.randint(0, 9)]
        return ["append", rng.randint(0, 9)]

    def test_random_edits_match_a_value(self):
        import copy

        rng = random.Random(7)
        refused = 0
        for _ in range(200):
            state = {"a": {"b": [1, {"c": 2}]}, "x": [0, 1, 2], "s": "text"}
            value = Value(state, replica="a")
            for _ in range(20):
                edit = self.random_edit(rng, state)
                before = copy.deepcopy(state)
                try:
                    after = apply_edit(state, edit)
                except (ValueError, TypeError, KeyError, IndexError):
                    refused += 1
                    continue
                finally:
                    self.assertEqual(state, before, edit)
                value.write_edit(edit, replica="a")
                state = after
            self.assertEqual(value.value, state)
        self.assertGreater(refused, 0, "some random edits don't fit")


class ReadTests(unittest.TestCase):
    def test_reads_do_not_write(self):
        a = Value(1, replica="a")
        self.assertEqual(a + 1, 2)
        self.assertEqual(1 + a, 2)
        self.assertEqual(a.hashes(), set())

    def test_container_reads(self):
        d = Value({"a": 1}, replica="a")
        self.assertEqual(d["a"], 1)
        self.assertIn("a", d)
        self.assertNotIn("b", d)
        self.assertEqual(len(d), 1)
        self.assertEqual(list(d), ["a"])

    def test_bool(self):
        self.assertFalse(Value([], replica="a"))
        self.assertTrue(Value([0], replica="a"))
        self.assertFalse(Value(0, replica="a"))

    def test_repr_shows_the_value(self):
        self.assertEqual(repr(Value({"a": 1}, replica="a")), "{'a': 1}")

    def test_initial_is_copied(self):
        initial = {"k": [1]}
        d = Value(initial, replica="a")
        initial["k"].append(2)
        self.assertEqual(d.value, {"k": [1]})

    def test_value_is_a_copy(self):
        d = Value({"k": [1]}, replica="a")
        d.value["k"].append(2)
        d["j"] = 0
        d.value["j"] = 99
        self.assertEqual(d.value, {"k": [1], "j": 0})

    def test_equals_its_value(self):
        self.assertEqual(Value(3, replica="a"), 3)
        self.assertEqual(Value({"a": 1}, replica="a"), {"a": 1})
        self.assertNotEqual(Value(3, replica="a"), 4)

    def test_equals_values_on_other_replicas(self):
        a, b = replicas([], "a", "b")
        self.assertEqual(a, b)
        a.append(1)
        self.assertNotEqual(a, b)
        sync(a, b)
        self.assertEqual(a, b)

    def test_unhashable(self):
        with self.assertRaises(TypeError):
            hash(Value(3, replica="a"))


class IntTests(unittest.TestCase):
    def test_increment_records_a_change(self):
        a = Value(1, replica="a")
        a += 2
        self.assertEqual(a.value, 3)
        self.assertEqual(len(a.hashes()), 1)

    def test_iadd_keeps_the_same_object(self):
        a = Value(1, replica="a")
        before = a
        a += 1
        self.assertIs(a, before)

    def test_example_increments(self):
        alice, bob = replicas(1, "alice", "bob")
        alice += 1
        bob += 1
        pull(alice, bob)
        self.assertEqual(alice.value, 3)
        self.assertEqual(bob.value, 2)

    def test_concurrent_increments_add_up(self):
        values = replicas(10, "a", "b", "c")
        for amount, value in zip([1, 2, -4], values):
            value += amount
        sync_all(values)
        self.assertEqual([v.value for v in values], [9, 9, 9])

    def test_rejects_non_integers(self):
        for initial, amount in [(1, 1.5), (1.5, 1), (True, 1), ("s", 1), (1, "1")]:
            v = Value(initial, replica="a")
            with self.assertRaises(TypeError, msg=(initial, amount)):
                v += amount
            self.assertEqual(v.hashes(), set())

    def test_lists_do_not_increment(self):
        v = Value([], replica="a")
        with self.assertRaises(TypeError):
            v += [1]


class DictTests(unittest.TestCase):
    def test_set_item(self):
        settings = Value({"color": "gray"}, replica="alice")
        settings["color"] = "red"
        self.assertEqual(settings["color"], "red")

    def test_different_keys_merge(self):
        a, b = replicas({}, "a", "b")
        a["x"] = 1
        b["y"] = 2
        sync(a, b)
        self.assertEqual(a.value, {"x": 1, "y": 2})
        self.assertEqual(a.value, b.value)

    def test_same_key_converges(self):
        a, b = replicas({"k": 0}, "a", "b")
        a["k"] = "from a"
        b["k"] = "from b"
        sync(a, b)
        self.assertEqual(a.value, b.value)
        self.assertEqual(a["k"], "from b")  # equal clocks: "b" sorts last

    def test_nested_values(self):
        d = Value({}, replica="a")
        d["k"] = {"list": [1, 2], "none": None}
        self.assertEqual(d["k"], {"list": [1, 2], "none": None})

    def test_tuples_come_back_as_lists(self):
        d = Value({}, replica="a")
        d["k"] = (1, 2)
        self.assertEqual(d["k"], [1, 2])

    def test_keys_must_be_strings(self):
        d = Value({}, replica="a")
        with self.assertRaises(TypeError):
            d[1] = "x"
        self.assertEqual(d.hashes(), set())

    def test_unserializable_values_are_rejected_without_writing(self):
        d = Value({}, replica="a")
        with self.assertRaises(TypeError):
            d["k"] = {1, 2}
        self.assertEqual(d.hashes(), set())

    def test_item_assignment_needs_a_container(self):
        for initial in (1, "s", {1}):
            v = Value(initial, replica="a")
            with self.assertRaises(TypeError, msg=initial):
                v["k"] = 1


class ListTests(unittest.TestCase):
    def test_append(self):
        items = Value([], replica="alice")
        items.append("pear")
        self.assertEqual(list(items), ["pear"])

    def test_set_item(self):
        items = Value(["a", "b"], replica="a")
        items[0] = "A"
        items[-1] = "B"
        self.assertEqual(items.value, ["A", "B"])

    def test_negative_index_is_recorded_as_position(self):
        a, b = replicas(["x", "y"], "a", "b")
        a[-1] = "Y"  # "y", even after b appends
        b.append("z")
        sync(a, b)
        self.assertEqual(a.value, ["x", "Y", "z"])
        self.assertEqual(a.value, b.value)

    def test_index_out_of_range(self):
        items = Value(["a"], replica="a")
        for index in (1, -2):
            with self.assertRaises(IndexError):
                items[index] = "x"
        self.assertEqual(items.hashes(), set())

    def test_index_must_be_an_integer(self):
        items = Value(["a"], replica="a")
        with self.assertRaises(TypeError):
            items["0"] = "x"

    def test_concurrent_appends_keep_both_in_the_same_order(self):
        a, b = replicas([], "a", "b")
        a.append("from a")
        b.append("from b")
        sync(a, b)
        self.assertEqual(a.value, ["from a", "from b"])
        self.assertEqual(a.value, b.value)

    def test_append_needs_a_list(self):
        for initial in (1, {}, set()):
            with self.assertRaises(TypeError, msg=initial):
                Value(initial, replica="a").append(1)


class SetTests(unittest.TestCase):
    def test_add(self):
        s = Value({"x"}, replica="a")
        s.add("y")
        self.assertEqual(s.value, {"x", "y"})

    def test_concurrent_adds_union(self):
        a, b = replicas(set(), "a", "b")
        a.add(1)
        b.add(2)
        b.add(1)
        sync(a, b)
        self.assertEqual(a.value, {1, 2})
        self.assertEqual(a.value, b.value)

    def test_members_must_be_scalars(self):
        s = Value(set(), replica="a")
        for item in ([1], (1,), frozenset()):
            with self.assertRaises(TypeError, msg=item):
                s.add(item)
        self.assertEqual(s.hashes(), set())

    def test_add_needs_a_set(self):
        for initial in (1, {}, []):
            with self.assertRaises(TypeError, msg=initial):
                Value(initial, replica="a").add(1)


class WriteTests(unittest.TestCase):
    """Every edit is checked against the value before it's written."""

    def test_a_bad_edit_raises_and_writes_nothing(self):
        cases = [
            ([0], ["set_item", 1, 0], IndexError),
            ([0], ["set_in", [3, "x"], 0], IndexError),
            ({"a": 1}, ["set_in", ["a", "b"], 0], TypeError),
            ({}, ["delete_in", [0]], TypeError),
            ([], ["delete_in", [0]], IndexError),
            (1, ["append", 2], TypeError),
            ({}, ["set_item", "k", {1}], TypeError),
            (set(), ["add", [1]], TypeError),
            ({}, ["explode"], ValueError),
            ({}, ["set_in", "a", 1], TypeError),
            (2**64 - 1, ["increment", 1], OverflowError),
        ]
        for initial, edit, error in cases:
            v = Value(initial, replica="a")
            with self.assertRaises(error, msg=edit):
                v.write_edit(edit, replica="a")
            self.assertEqual(v.hashes(), set(), edit)
            self.assertEqual(v.clock, 0, edit)
            self.assertEqual(v.value, initial, edit)

    def test_a_bad_edit_leaves_earlier_ones(self):
        v = Value([], replica="a")
        for i in range(300):
            v.append(i)
        with self.assertRaises(IndexError):
            v[300] = "x"
        v[-1] = "last"
        self.assertEqual(len(v.hashes()), 301)
        self.assertEqual(v.clock, 301)
        self.assertEqual(v[299], "last")

    def test_negative_indices_name_the_same_item_after_a_merge(self):
        for write in [
            lambda v: v.__setitem__(-1, "x"),
            lambda v: v.__delitem__(-1),
            lambda v: v.set_in([-1], "x"),
        ]:
            # b's append sorts first (replica "a" < "b"), so a -1 written as
            # it is would mean "r" once merged, not the "q" it meant here.
            a, b = replicas(["p", "q"], "b", "a")
            write(a)
            b.append("r")
            sync(a, b)
            self.assertEqual(a.value, b.value)
            self.assertIn("r", a.value)

    def test_a_negative_index_is_written_as_a_position(self):
        v = Value({"a": [[1], [2, 3]]}, replica="a")
        v.set_in(["a", -1, -2], 9)
        del v["a"]
        (change,) = [c for c in v.changes() if b"set_in" in c.payload]
        self.assertEqual(change.payload, b'["set_in",["a",1,0],9]')

    @pytest.mark.performance
    def test_writes_are_checked_quickly(self):
        import time

        v = Value({}, replica="a")
        started = time.perf_counter()
        for i in range(20_000):
            v[str(i % 1000)] = i
        took = time.perf_counter() - started
        self.assertLess(took, 2.0, f"20k checked writes took {took:.2f}s")


class ConvergenceTests(unittest.TestCase):
    def test_replicas_need_distinct_names(self):
        # Two handles sharing a replica name write identical changes, which
        # merge as one: the second increment is lost.
        a, b = replicas(0, "same", "same")
        a += 1
        b += 1
        sync(a, b)
        self.assertEqual(a.value, 1)

    def test_random_edits_converge(self):
        rng = random.Random(7)
        for initial in (0, {}, ["start"], set()):
            values = replicas(initial, "a", "b", "c")
            for _ in range(60):
                edit_randomly(rng, rng.choice(values))
                if rng.random() < 0.2:
                    sync(*rng.sample(values, 2))
            sync_all(values)
            self.assertEqual(len({repr(v.value) for v in values}), 1, initial)
            self.assertEqual(len({frozenset(v.hashes()) for v in values}), 1)


def edit_randomly(rng, value):
    current = value.value
    if isinstance(current, int):
        value += rng.randint(-3, 3)
    elif isinstance(current, dict):
        value[rng.choice("abc")] = rng.randint(0, 9)
    elif isinstance(current, list):
        if rng.random() < 0.5:
            value[rng.randrange(len(current))] = rng.randint(0, 9)
        else:
            value.append(rng.randint(0, 9))
    else:
        value.add(rng.randint(0, 5))


if __name__ == "__main__":
    unittest.main()
