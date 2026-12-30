"""The core's `required`: the greedy rule, computed by trials that stop
when they converge, and for Values by replaying only related edits."""

from __future__ import annotations

import copy
import json
import random
import time
import unittest
import pytest

from fancy_types import _core
from fancy_types.change import Change, clock_order, ordered, find_required
from fancy_types.squash import drop_redundant
from fancy_types.value import Value, encode_edit
from fancy_types.versioned import Versioned

# region: the rule as written


def required_by_replay(initial, held, offered, step, order=clock_order, view=None):
    """One full replay per offered change, as the rule reads."""
    view = view or (lambda state: state)

    def replay(changes):
        state = copy.deepcopy(initial)
        for change in ordered(changes, order):
            state = step(state, change)
        return state

    target = view(replay({**held, **offered}))
    kept = dict(offered)
    for change in ordered(offered, order):
        trial = {d: c for d, c in kept.items() if d != change.hash()}
        try:
            reached = view(replay({**held, **trial})) == target
        except Exception:
            reached = False
        if reached:
            kept = trial
    return ordered(kept, order)


def by_hash(changes):
    return {change.hash(): change for change in changes}


def sum_step(state, change):
    text = change.payload.decode()
    if text.startswith("="):
        return int(text[1:])
    if state + int(text) < 0:
        raise ValueError("negative")
    return state + int(text)


def random_sums(rng, length):
    texts = [
        rng.choice([f"={rng.randint(0, 2)}", "0", str(rng.randint(-2, 2))])
        for _ in range(length)
    ]
    return [Change(i + 1, rng.choice("ab"), t.encode()) for i, t in enumerate(texts)]


def value_step(state, change):
    """The core's step, on Python states: it refuses what Python allows
    (an int key into a dict)."""
    log = _core.ValueLog(state)
    log.write_change("a", change.payload)
    return log.copy_state()


def random_value_run(rng, initial, length):
    """Random edits from `initial`, each one that applies."""
    keys, state, run = "abc", copy.deepcopy(initial), []
    while len(run) < length:
        path = [rng.choice(keys) for _ in range(rng.randint(1, 3))]
        edit = rng.choice(
            [
                ["delete_in", path],
                ["set_in", path + [0], rng.randint(0, 2)],
                ["set_in", path, [1, 2]],
                ["set_item", rng.choice(keys), rng.randint(0, 1)],
                ["set_in", path, {}],
                ["delete_in", path + [-1]],
                ["set_in", path, rng.randint(0, 2)],
            ]
        )
        change = Change(len(run) + 1, "a", encode_edit(edit))
        try:
            state = value_step(state, change)
        except Exception:
            continue
        run.append(change)
    return run


# endregion

# region: any rules


class RequiredTests(unittest.TestCase):
    def test_matches_the_rule_on_random_runs(self):
        rng = random.Random(3)
        checked = 0
        for _ in range(400):
            changes = random_sums(rng, rng.randint(0, 12))
            split = rng.randint(0, len(changes))
            held, offered = by_hash(changes[:split]), by_hash(changes[split:])
            try:
                expected = required_by_replay(3, held, offered, sum_step)
            except ValueError:
                continue
            checked += 1
            self.assertEqual(find_required(3, held, offered, sum_step), expected)
        self.assertGreater(checked, 200)

    def test_matches_the_rule_with_an_order_and_a_view(self):
        rng = random.Random(4)
        backwards = lambda change: (-change.clock, change.replica)
        parity = lambda state: state % 2
        for _ in range(300):
            offered = by_hash(random_sums(rng, rng.randint(0, 10)))
            try:
                expected = required_by_replay(
                    5, {}, offered, sum_step, backwards, parity
                )
            except ValueError:
                continue
            got = find_required(5, {}, offered, sum_step, backwards, parity)
            self.assertEqual(got, expected)

    def test_a_failing_full_replay_raises(self):
        offered = by_hash([Change(1, "a", b"-9")])
        with self.assertRaises(ValueError):
            find_required(0, {}, offered, sum_step)

    def test_a_failing_view_means_not_reached(self):
        def picky(state):
            if state == 1:
                raise RuntimeError("no")
            return state

        offered = by_hash([Change(1, "a", b"=1"), Change(2, "a", b"=2")])
        self.assertEqual(len(find_required(0, {}, offered, sum_step, view=picky)), 1)

    def test_the_initial_state_is_not_changed(self):
        initial = {"n": [1]}

        def append(state, change):
            state["n"].append(1)
            return state

        find_required(initial, {}, by_hash([Change(1, "a", b"x")]), append)
        self.assertEqual(initial, {"n": [1]})

    def test_empty(self):
        self.assertEqual(find_required(0, {}, {}, sum_step), [])


# endregion

# region: Value rules


class ValueRequiredTests(unittest.TestCase):
    def test_matches_the_rule_on_random_runs(self):
        rng = random.Random(5)
        initial = {"a": {"b": 1}, "c": [1, 2]}
        for round in range(400):
            changes = random_value_run(rng, initial, 1 + round % 12)
            split = rng.randint(0, len(changes)) if round % 2 else 0
            held, offered = changes[:split], changes[split:]
            log = _core.ValueLog(initial)
            got = log.find_required(offered, held=held)
            expected = required_by_replay(
                initial, by_hash(held), by_hash(offered), value_step
            )
            self.assertEqual(got, expected, [c.payload for c in changes])

    def test_a_value_squash_keeps_the_last_write_per_key(self):
        v = Value({}, replica="a")
        for i in range(300):
            v.set_in([f"k{i % 10}"], i)
        before = v.value
        kept = v.squash_changes()
        self.assertEqual(len(kept), 10)
        self.assertEqual(v.value, before)

    def test_minimal_and_required_changes(self):
        alice, bob = Value({}, replica="alice"), Value({}, replica="bob")
        alice.set_in(["x"], 1)
        bob.set_in(["x"], 2)
        bob.set_in(["y"], 3)
        self.assertEqual(len(bob.minimal_changes()), 2)
        needed = alice.required_changes(bob.changes())
        self.assertEqual(
            [json.loads(c.payload) for c in needed][-1], ["set_in", ["y"], 3]
        )
        alice.pull_required_changes(bob)
        self.assertEqual(alice.value, {"x": 2, "y": 3})


# endregion

# region: performance


@pytest.mark.performance
class PerformanceTests(unittest.TestCase):
    def test_value_drop_redundant_is_near_linear(self):
        def time_squash(n):
            v = Value({}, replica="a")
            for i in range(n):
                v.set_in([f"k{i % 100}", "x"], i)
            started = time.perf_counter()
            kept = v.squash_changes()
            elapsed = time.perf_counter() - started
            self.assertEqual(len(kept), 100)
            return elapsed

        small, large = time_squash(2_000), time_squash(20_000)
        print(f"\nValue drop_redundant, 20k writes over 100 keys: {large * 1e3:.1f} ms")
        self.assertLess(large, max(small, 0.001) * 10 * 4)

    def test_python_rules_converge_early(self):
        log = Versioned(
            {},
            encode=lambda edit: json.dumps(edit).encode(),
            decode=json.loads,
            apply=lambda state, edit: {**state, edit[0]: edit[1]},
        )
        for i in range(2_000):
            log.write_edit([f"k{i % 20}", i], replica="a")
        started = time.perf_counter()
        kept = log.squash_changes()
        elapsed = time.perf_counter() - started
        print(
            f"\nPython-rules drop_redundant, 2k writes over 20 keys: {elapsed * 1e3:.1f} ms"
        )
        self.assertEqual(len(kept), 20)
        self.assertLess(elapsed, 2.0)


# endregion


if __name__ == "__main__":
    unittest.main()
