"""The core: Change hashing and the Versioned change log."""

import random
import unittest

from fancy_types.change import Change
from fancy_types.versioned import Memo, Versioned
from helpers import merge_dict


class ChangeTests(unittest.TestCase):
    def test_hash_is_deterministic(self):
        self.assertEqual(Change(1, "a", b"x").hash(), Change(1, "a", b"x").hash())

    def test_hash_covers_every_field(self):
        changes = [
            Change(1, "a", b"x"),
            Change(2, "a", b"x"),
            Change(1, "b", b"x"),
            Change(1, "a", b"y"),
        ]
        self.assertEqual(len({c.hash() for c in changes}), len(changes))

    def test_header_and_payload_boundary_is_unambiguous(self):
        # A replica name can't swallow the start of the payload.
        self.assertNotEqual(Change(1, "a", b"bc").hash(), Change(1, "ab", b"c").hash())

    def test_hash_names_its_recipe(self):
        hash = Change(1, "a", b"x").hash()
        recipe, _, hex_digits = hash.partition(":")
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
        hash = v.write_edit({"color": "red"}, replica="a")
        self.assertEqual(v.hashes(), {hash})
        (change,) = v.get_changes([hash])
        self.assertEqual(change.hash(), hash)

    def test_writes_tick_the_clock(self):
        v = merge_dict()
        first = v.write_edit({"size": 2}, replica="a")
        second = v.write_edit({"size": 3}, replica="a")
        clocks = [c.clock for c in v.get_changes([first, second])]
        self.assertEqual(clocks, [1, 2])

    def test_later_writes_win(self):
        v = merge_dict()
        v.write_edit({"color": "red"}, replica="a")
        v.write_edit({"color": "blue"}, replica="a")
        self.assertEqual(v.value["color"], "blue")

    def test_identical_edits_get_distinct_hashes(self):
        v = merge_dict()
        v.write_edit({"size": 2}, replica="a")
        v.write_edit({"size": 2}, replica="a")
        self.assertEqual(len(v.hashes()), 2)

    def test_hashes_returns_a_copy(self):
        v = merge_dict()
        v.write_edit({"size": 2}, replica="a")
        v.hashes().clear()
        self.assertEqual(len(v.hashes()), 1)

    def test_value_does_not_alias_initial(self):
        # Before and after changes, mutating what you read changes nothing.
        v = merge_dict()
        v.value["color"] = "mutated"
        self.assertEqual(v.value["color"], "gray")
        v.write_edit({"size": 2}, replica="a")
        v.value["color"] = "mutated"
        self.assertEqual(v.value, {"color": "gray", "size": 2})


class SyncTests(unittest.TestCase):
    def test_missing_hashes(self):
        a, b = merge_dict(), merge_dict()
        mine = a.write_edit({"size": 2}, replica="a")
        theirs = b.write_edit({"size": 3}, replica="b")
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
        alice.write_edit({"color": "red"}, replica="alice")
        bob.write_edit({"color": "blue"}, replica="bob")
        bob.write_edit({"size": 2}, replica="bob")
        alice.merge_changes(bob.get_changes(alice.missing_hashes(bob.hashes())))
        bob.merge_changes(alice.get_changes(bob.missing_hashes(alice.hashes())))
        self.assertEqual(alice.value, {"color": "blue", "size": 2})
        self.assertEqual(alice.value, bob.value)
        self.assertEqual(alice.hashes(), bob.hashes())

    def test_merge_is_idempotent(self):
        a, b = merge_dict(), merge_dict()
        b.write_edit({"size": 2}, replica="b")
        changes = b.get_changes(b.hashes())
        a.merge_changes(changes)
        a.merge_changes(changes)
        self.assertEqual(a.hashes(), b.hashes())
        self.assertEqual(a.value, b.value)

    def test_merge_advances_the_clock(self):
        a, b = merge_dict(), merge_dict()
        for size in range(5):
            b.write_edit({"size": size}, replica="b")
        a.merge_changes(b.get_changes(b.hashes()))
        hash = a.write_edit({"color": "red"}, replica="a")
        (change,) = a.get_changes([hash])
        self.assertEqual(change.clock, 6)

    def test_write_after_merge_wins_over_what_was_seen(self):
        a, b = merge_dict(), merge_dict()
        for _ in range(3):
            b.write_edit({"color": "blue"}, replica="b")
        a.merge_changes(b.get_changes(b.hashes()))
        a.write_edit({"color": "red"}, replica="a")
        b.merge_changes(a.get_changes(b.missing_hashes(a.hashes())))
        self.assertEqual(b.value["color"], "red")

    def test_arrival_order_does_not_matter(self):
        source = merge_dict()
        for i in range(12):
            source.write_edit({f"k{i % 4}": i}, replica=f"r{i % 3}")
        changes = source.get_changes(source.hashes())
        for seed in range(5):
            copy = merge_dict()
            for change in random.Random(seed).sample(changes, len(changes)):
                copy.merge_changes([change])
            self.assertEqual(copy.value, source.value, seed)

    def test_ties_break_by_hash(self):
        # Same clock and replica (two instances sharing a name): the order
        # still doesn't depend on who merged what first.
        a, b = merge_dict(), merge_dict()
        a.write_edit({"color": "red"}, replica="same")
        b.write_edit({"color": "blue"}, replica="same")
        a.merge_changes(b.get_changes(b.hashes()))
        b.merge_changes(a.get_changes(a.hashes()))
        self.assertEqual(a.value, b.value)


class MemoTests(unittest.TestCase):
    """A Memo steps each (state, change) once: for a step that is costly
    or has effects, like running a command."""

    def counting(self, memo=None):
        ran = []

        def apply(state, edit):
            ran.append(edit)
            return state + edit

        log = Versioned(
            0, encode=lambda e: str(e).encode(), decode=int, apply=apply, memo=memo
        )
        return log, ran

    def test_without_a_memo_every_replay_steps_again(self):
        log, ran = self.counting()
        log.write_edit(1, replica="a")
        log.write_edit(2, replica="a")
        self.assertEqual(log.value, 3)
        log.trace_changes()
        self.assertEqual(len(ran), 4)

    def test_a_memo_steps_each_state_and_change_once(self):
        memo = Memo(key=lambda state: state)
        log, ran = self.counting(memo)
        log.write_edit(1, replica="a")
        log.write_edit(2, replica="a")
        self.assertEqual(log.value, 3)
        log.trace_changes()
        self.assertEqual(ran, [1, 2])
        self.assertEqual(len(memo.results), 2)

    def test_a_remembered_result_isnt_stepped(self):
        memo = Memo(key=lambda state: state)
        log, ran = self.counting(memo)
        before = log.value
        change = log.write_edit(5, replica="a")
        memo.remember_result(before, change, 50)  # carried out already: it made 50
        self.assertEqual(log.value, 50)
        self.assertEqual(ran, [])

    def test_results_carry_over_to_a_new_log(self):
        memo = Memo(key=lambda state: state)
        log, _ = self.counting(memo)
        log.write_edit(1, replica="a")
        self.assertEqual(log.value, 1)
        again, ran = self.counting(Memo(memo.key, dict(memo.results)))
        again.merge_changes(log.changes())
        self.assertEqual((again.value, ran), (1, []))

    def test_an_apply_that_edits_in_place_cant_change_what_was_remembered(self):
        def append(state, edit):
            state.append(edit)
            return state

        memo = Memo(key=tuple)
        log = Versioned(
            [], encode=str.encode, decode=bytes.decode, apply=append, memo=memo
        )
        for edit in "xyz":
            log.write_edit(edit, replica="a")
        self.assertEqual(log.value, ["x", "y", "z"])
        self.assertEqual(
            sorted(memo.results.values()), [["x"], ["x", "y"], ["x", "y", "z"]]
        )
        self.assertEqual(
            [after for _, _, after in log.trace_changes()],
            [["x"], ["x", "y"], ["x", "y", "z"]],
        )


class PublicLogTests(unittest.TestCase):
    def test_the_core_log_is_public(self):
        log = Versioned(
            [], encode=str.encode, decode=bytes.decode, apply=lambda s, e: [*s, e]
        )
        log.write_edit("x", replica="a")
        self.assertEqual(len(log.log), 1)
        self.assertEqual(log.log.current_state(), ["x"])
        self.assertIsNone(log.base)

    def test_base_is_read_from_the_log(self):
        from fancy_types.squash import Keyframe

        log = Versioned(
            [], encode=str.encode, decode=bytes.decode, apply=lambda s, e: [*s, e]
        )
        for edit in "abc":
            log.write_edit(edit, replica="a")
        log.rebase_onto(log.make_keyframe(2))
        self.assertEqual(log.base, Keyframe(2, ["a", "b"]))
        self.assertEqual(log.value, ["a", "b", "c"])
        with self.assertRaises(ValueError):
            log.rebase_onto(Keyframe(1, ["a"]))


if __name__ == "__main__":
    unittest.main()
