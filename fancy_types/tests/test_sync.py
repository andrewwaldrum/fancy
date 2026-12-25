"""Syncing replicas: every change, or only the changes the state needs."""

import json
import random
import unittest

from fancy_types import Value, Versioned
from fancy_types.change import Change, ordered, replay, required
from helpers import merge_dict, replicas


def by_hash(*changes):
    return {c.digest(): c for c in changes}


def payloads(changes):
    return [json.loads(c.payload) for c in changes]


def merge_step(state, change):
    return {**state, **json.loads(change.payload)}


def edit(clock, replica, edit):
    return Change(clock, replica, json.dumps(edit, sort_keys=True).encode())


class OrderedTests(unittest.TestCase):
    def test_clock_then_replica_then_hash(self):
        a1, b1, a2 = edit(1, "a", {}), edit(1, "b", {}), edit(2, "a", {})
        self.assertEqual(ordered(by_hash(a2, b1, a1)), [a1, b1, a2])

    def test_replay_copies_initial(self):
        initial = {"k": [1]}
        state = replay(initial, [], merge_step)
        state["k"].append(2)
        self.assertEqual(initial, {"k": [1]})


class RequiredTests(unittest.TestCase):
    def test_overwritten_changes_are_dropped(self):
        old = edit(1, "a", {"color": "red"})
        new = edit(2, "a", {"color": "blue"})
        kept = required({"color": "gray"}, {}, by_hash(old, new), merge_step)
        self.assertEqual(kept, [new])

    def test_no_op_changes_are_dropped(self):
        same = edit(1, "a", {"color": "gray"})
        self.assertEqual(required({"color": "gray"}, {}, by_hash(same), merge_step), [])

    def test_independent_changes_are_kept_in_order(self):
        color = edit(1, "a", {"color": "red"})
        size = edit(2, "b", {"size": 2})
        kept = required({}, {}, by_hash(size, color), merge_step)
        self.assertEqual(kept, [color, size])

    def test_held_changes_count(self):
        # What the receiver already holds can make an offered change moot.
        theirs = edit(1, "a", {"color": "red"})
        mine = edit(2, "b", {"color": "blue"})
        self.assertEqual(required({}, by_hash(mine), by_hash(theirs), merge_step), [])
        # ...or necessary: a later offered change overrides a held one.
        late = edit(3, "a", {"color": "green"})
        kept = required({}, by_hash(mine), by_hash(theirs, late), merge_step)
        self.assertEqual(kept, [late])

    def test_every_increment_is_needed(self):
        v = Value(0, replica="a")
        for _ in range(3):
            v += 1
        self.assertEqual(len(v.minimal_changes()), 3)

    def test_zero_increments_are_not(self):
        v = Value(0, replica="a")
        v += 0
        v += 2
        self.assertEqual(payloads(v.minimal_changes()), [["increment", 2]])

    def test_duplicate_set_adds_are_not(self):
        v = Value(set(), replica="a")
        v.add("x")
        v.add("x")
        self.assertEqual(payloads(v.minimal_changes()), [["add", "x"]])

    def test_changes_later_ones_depend_on_are_kept(self):
        # Dropping the append makes the set_item fail, so the append stays.
        v = Value([], replica="a")
        v.append("draft")
        v[0] = "final"
        self.assertEqual(
            payloads(v.minimal_changes()),
            [["append", "draft"], ["set_item", 0, "final"]],
        )

    def test_minimal_changes_replay_to_the_value(self):
        v = Value({}, replica="a")
        for i in range(20):
            v["abc"[i % 3]] = i
        minimal = v.minimal_changes()
        self.assertEqual(len(minimal), 3)
        copy = Value({}, replica="copy")
        copy.merge(minimal)
        self.assertEqual(copy, v)

    def test_required_changes_ignores_held_ones(self):
        a, b = replicas({}, "a", "b")
        a["k"] = 1
        b.merge(a.get_changes(a.hashes()))
        self.assertEqual(b.required_changes(a.get_changes(a.hashes())), [])


class SyncAllTests(unittest.TestCase):
    def test_both_get_everything(self):
        a, b = merge_dict(), merge_dict()
        a.write({"color": "red"}, replica="a")
        b.write({"color": "blue"}, replica="b")
        b.write({"size": 2}, replica="b")
        a.sync(b)
        self.assertEqual(a.hashes(), b.hashes())
        self.assertEqual(a.value, {"color": "blue", "size": 2})
        self.assertEqual(a.value, b.value)

    def test_one_sided(self):
        for direction in ("forward", "back"):
            a, b = replicas(0, "a", "b")
            b += 5
            (a.sync(b) if direction == "forward" else b.sync(a))
            self.assertEqual((a.value, b.value), (5, 5), direction)

    def test_in_sync_is_a_no_op(self):
        a, b = replicas(0, "a", "b")
        a.sync(b)
        a += 1
        a.sync(b)
        before = (a.hashes(), b.hashes())
        a.sync(b)
        self.assertEqual((a.hashes(), b.hashes()), before)

    def test_bad_mode(self):
        a, b = replicas(0, "a", "b")
        with self.assertRaises(ValueError):
            a.sync(b, mode="some")

    def test_stops_when_states_never_compare_equal(self):
        # nan != nan: the states can't confirm they match, so sync must stop
        # once neither side has anything left to give.
        def counter():
            return Versioned(
                float("nan"),
                encode=lambda e: json.dumps(e).encode(),
                decode=json.loads,
                apply=lambda s, e: s + e,
            )

        for mode in ("all", "required"):
            a, b = counter(), counter()
            a.write(1, replica="a")
            b.write(2, replica="b")
            a.sync(b, mode)  # returns rather than recursing forever


class SyncRequiredTests(unittest.TestCase):
    def test_skips_overwritten_changes(self):
        a, b = replicas({}, "a", "b")
        for i in range(10):
            b["k"] = i
        a.sync(b, mode="required")
        self.assertEqual(a, b)
        self.assertEqual(len(a.hashes()), 1)
        self.assertEqual(len(b.hashes()), 10)

    def test_concurrent_edits_converge(self):
        a, b = replicas({"x": 0, "y": 0}, "a", "b")
        for i in range(5):
            a["x"] = i
            b["y"] = i * 10
        b["x"] = "b wins"
        a.sync(b, mode="required")
        self.assertEqual(a.value, {"x": "b wins", "y": 40})
        self.assertEqual(a, b)

    def test_matches_syncing_everything(self):
        rng = random.Random(3)
        for _ in range(20):
            scripts = [
                [(rng.choice("abc"), rng.randint(0, 3)) for _ in range(6)] for _ in "ab"
            ]
            full, lean = [replicas({}, "a", "b") for _ in range(2)]
            for pair in (full, lean):
                for value, script in zip(pair, scripts):
                    for key, item in script:
                        value[key] = item
            full[0].sync(full[1])
            lean[0].sync(lean[1], mode="required")
            self.assertEqual(lean[0].value, full[0].value)
            self.assertEqual(lean[1].value, full[0].value)

    def test_three_replicas(self):
        values = replicas(0, "a", "b", "c")
        for amount, value in zip([1, 2, 3], values):
            value += amount
        values[0].sync(values[1], mode="required")
        values[1].sync(values[2], mode="required")
        values[2].sync(values[0], mode="required")
        self.assertEqual([v.value for v in values], [6, 6, 6])

    def test_skipped_changes_still_advance_the_clock(self):
        # b's second change is a no-op, so a skips it. a's next write must
        # still order after it, or receiving it later would undo that write.
        a, b = merge_dict(), merge_dict()
        b.write({"color": "red"}, replica="b")
        b.write({"size": 1}, replica="b")  # size is already 1
        a.pull(b, mode="required")
        self.assertEqual(len(a.hashes()), 1)
        a.write({"size": 3}, replica="a")
        a.pull(b)  # now take everything
        self.assertEqual(a.value, {"color": "red", "size": 3})


if __name__ == "__main__":
    unittest.main()
