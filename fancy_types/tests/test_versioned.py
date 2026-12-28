"""The core: Change hashing and the Versioned change log."""

import random
import unittest

from fancy_types.change import Change
from helpers import merge_dict


class ChangeTests(unittest.TestCase):
    def test_digest_is_deterministic(self):
        self.assertEqual(Change(1, "a", b"x").digest(), Change(1, "a", b"x").digest())

    def test_digest_covers_every_field(self):
        changes = [
            Change(1, "a", b"x"),
            Change(2, "a", b"x"),
            Change(1, "b", b"x"),
            Change(1, "a", b"y"),
        ]
        self.assertEqual(len({c.digest() for c in changes}), len(changes))

    def test_header_and_payload_boundary_is_unambiguous(self):
        # A replica name can't swallow the start of the payload.
        self.assertNotEqual(
            Change(1, "a", b"bc").digest(), Change(1, "ab", b"c").digest()
        )

    def test_digest_names_its_recipe(self):
        digest = Change(1, "a", b"x").digest()
        recipe, _, hex_digits = digest.partition(":")
        self.assertEqual((recipe, len(hex_digits)), ("fb1", 64))
        int(hex_digits, 16)

    def test_changes_are_immutable(self):
        with self.assertRaises(AttributeError):
            Change(1, "a", b"x").clock = 2


class WriteTests(unittest.TestCase):
    def test_starts_empty(self):
        v = merge_dict()
        self.assertEqual(v.hashes(), set())
        self.assertEqual(v.value, {"color": "gray", "size": 1})

    def test_write_returns_the_change_hash(self):
        v = merge_dict()
        digest = v.write({"color": "red"}, replica="a")
        self.assertEqual(v.hashes(), {digest})
        (change,) = v.get_changes([digest])
        self.assertEqual(change.digest(), digest)

    def test_writes_tick_the_clock(self):
        v = merge_dict()
        first = v.write({"size": 2}, replica="a")
        second = v.write({"size": 3}, replica="a")
        clocks = [c.clock for c in v.get_changes([first, second])]
        self.assertEqual(clocks, [1, 2])

    def test_later_writes_win(self):
        v = merge_dict()
        v.write({"color": "red"}, replica="a")
        v.write({"color": "blue"}, replica="a")
        self.assertEqual(v.value["color"], "blue")

    def test_identical_edits_get_distinct_hashes(self):
        v = merge_dict()
        v.write({"size": 2}, replica="a")
        v.write({"size": 2}, replica="a")
        self.assertEqual(len(v.hashes()), 2)

    def test_hashes_returns_a_copy(self):
        v = merge_dict()
        v.write({"size": 2}, replica="a")
        v.hashes().clear()
        self.assertEqual(len(v.hashes()), 1)

    def test_value_does_not_alias_initial(self):
        # Before and after changes, mutating what you read changes nothing.
        v = merge_dict()
        v.value["color"] = "mutated"
        self.assertEqual(v.value["color"], "gray")
        v.write({"size": 2}, replica="a")
        v.value["color"] = "mutated"
        self.assertEqual(v.value, {"color": "gray", "size": 2})


class SyncTests(unittest.TestCase):
    def test_missing_hashes(self):
        a, b = merge_dict(), merge_dict()
        mine = a.write({"size": 2}, replica="a")
        theirs = b.write({"size": 3}, replica="b")
        self.assertEqual(a.missing_hashes(b.hashes()), {theirs})
        self.assertEqual(a.missing_hashes([mine]), set())
        self.assertEqual(a.missing_hashes([]), set())

    def test_get_changes_raises_for_unknown_hashes(self):
        with self.assertRaises(KeyError):
            merge_dict().get_changes(["nope"])

    def test_get_changes_of_nothing(self):
        self.assertEqual(merge_dict().get_changes([]), [])

    def test_concurrent_edits_converge(self):
        # The original demo: at equal clocks, replica "b" sorts after "a".
        alice, bob = merge_dict(), merge_dict()
        alice.write({"color": "red"}, replica="alice")
        bob.write({"color": "blue"}, replica="bob")
        bob.write({"size": 2}, replica="bob")
        alice.merge(bob.get_changes(alice.missing_hashes(bob.hashes())))
        bob.merge(alice.get_changes(bob.missing_hashes(alice.hashes())))
        self.assertEqual(alice.value, {"color": "blue", "size": 2})
        self.assertEqual(alice.value, bob.value)
        self.assertEqual(alice.hashes(), bob.hashes())

    def test_merge_is_idempotent(self):
        a, b = merge_dict(), merge_dict()
        b.write({"size": 2}, replica="b")
        changes = b.get_changes(b.hashes())
        a.merge(changes)
        a.merge(changes)
        self.assertEqual(a.hashes(), b.hashes())
        self.assertEqual(a.value, b.value)

    def test_merge_advances_the_clock(self):
        a, b = merge_dict(), merge_dict()
        for size in range(5):
            b.write({"size": size}, replica="b")
        a.merge(b.get_changes(b.hashes()))
        digest = a.write({"color": "red"}, replica="a")
        (change,) = a.get_changes([digest])
        self.assertEqual(change.clock, 6)

    def test_write_after_merge_wins_over_what_was_seen(self):
        a, b = merge_dict(), merge_dict()
        for _ in range(3):
            b.write({"color": "blue"}, replica="b")
        a.merge(b.get_changes(b.hashes()))
        a.write({"color": "red"}, replica="a")
        b.merge(a.get_changes(b.missing_hashes(a.hashes())))
        self.assertEqual(b.value["color"], "red")

    def test_arrival_order_does_not_matter(self):
        source = merge_dict()
        for i in range(12):
            source.write({f"k{i % 4}": i}, replica=f"r{i % 3}")
        changes = source.get_changes(source.hashes())
        for seed in range(5):
            copy = merge_dict()
            for change in random.Random(seed).sample(changes, len(changes)):
                copy.merge([change])
            self.assertEqual(copy.value, source.value, seed)

    def test_ties_break_by_hash(self):
        # Same clock and replica (two instances sharing a name): the order
        # still doesn't depend on who merged what first.
        a, b = merge_dict(), merge_dict()
        a.write({"color": "red"}, replica="same")
        b.write({"color": "blue"}, replica="same")
        a.merge(b.get_changes(b.hashes()))
        b.merge(a.get_changes(a.hashes()))
        self.assertEqual(a.value, b.value)


if __name__ == "__main__":
    unittest.main()
