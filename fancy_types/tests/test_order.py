"""Custom order: a sort key that decides the order changes apply in."""

import random
import unittest

from fancy_types import Value, Versioned
from fancy_types.change import Change, clock_order, ordered


def by_hash(*changes):
    return {c.hash(): c for c in changes}


def replica_first(change):
    """Every change from a lower-named replica applies first."""
    return (change.replica, change.clock)


class OrderedTests(unittest.TestCase):
    def test_default_is_clock_then_replica(self):
        a1, b1, a2 = Change(1, "a", b"x"), Change(1, "b", b"x"), Change(2, "a", b"x")
        self.assertEqual(ordered(by_hash(a2, b1, a1)), [a1, b1, a2])
        self.assertEqual(clock_order(b1), (1, "b"))

    def test_custom_key(self):
        a2, b1 = Change(2, "a", b"x"), Change(1, "b", b"x")
        self.assertEqual(ordered(by_hash(b1, a2), replica_first), [a2, b1])

    def test_ties_break_by_hash_whatever_the_input_order(self):
        changes = [Change(1, "a", bytes([n])) for n in range(8)]
        expected = sorted(changes, key=Change.hash)
        for seed in range(5):
            shuffled = random.Random(seed).sample(changes, len(changes))
            constant = ordered(by_hash(*shuffled), lambda change: 0)
            self.assertEqual(constant, expected, seed)


class VersionedOrderTests(unittest.TestCase):
    def test_order_decides_who_wins(self):
        def pair(order):
            a, b = (Value({}, replica=name, order=order) for name in "zy")
            a["k"] = "from z"
            b["k"] = "from y"
            b["j"] = 1  # y's "k" write now has the lower clock
            a.sync_changes(b)
            return a, b

        by_clock, by_replica = pair(clock_order), pair(replica_first)
        self.assertEqual(by_clock[0]["k"], "from z")  # equal clocks: "z" last
        self.assertEqual(by_replica[0]["k"], "from z")  # replica "z" last
        reverse = pair(lambda c: (-ord(c.replica), c.clock))
        self.assertEqual(reverse[0]["k"], "from y")
        for a, b in (by_clock, by_replica, reverse):
            self.assertEqual(a, b)

    def test_newest_first_order(self):
        # Reversing the clock makes the first write win.
        first_wins = lambda change: (-change.clock, change.replica)
        v = Value({}, replica="a", order=first_wins)
        v["k"] = "first"
        v["k"] = "second"
        self.assertEqual(v["k"], "first")

    def test_order_is_used_for_minimal_changes(self):
        first_wins = lambda change: -change.clock
        v = Value({}, replica="a", order=first_wins)
        v["k"] = "first"
        v["k"] = "second"
        (kept,) = v.minimal_changes()
        self.assertEqual(kept.clock, 1)

    def test_required_sync_with_custom_order(self):
        first_wins = lambda change: (-change.clock, change.replica)
        a, b = (Value({}, replica=name, order=first_wins) for name in "ab")
        for i in range(5):
            b["k"] = i
        a.sync_required_changes(b)
        self.assertEqual(a["k"], 0)
        self.assertEqual(a, b)
        self.assertEqual(len(a.hashes()), 1)

    def test_versioned_accepts_order(self):
        log = Versioned(
            [],
            encode=str.encode,
            decode=bytes.decode,
            apply=lambda state, edit: [*state, edit],
            order=lambda change: change.payload,
        )
        for word in ("pear", "apple", "fig"):
            log.write_edit(word, replica="a")
        self.assertEqual(log.value, ["apple", "fig", "pear"])


if __name__ == "__main__":
    unittest.main()
