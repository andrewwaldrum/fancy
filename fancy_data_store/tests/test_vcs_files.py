"""The files CRDT: making edits, applying them, and merging concurrent ones."""

import random
import unittest

from fancy_data_store.files import (
    UnknownLine,
    apply_change,
    encode_edit,
    render,
    touched,
    tree_edit,
)
from fancy_types.change import Change, ordered
from fancy_types.hashing import short_of


def edit(tree, files, clock, replica="a"):
    """The change that turns `tree` into `files`, and the tree after it."""
    body = tree_edit(tree, files)
    change = Change(clock, replica, encode_edit(body or {"files": {}}))
    return change, apply_change(tree, change)


def merged(*changes, base=()):
    """The files that base changes plus concurrent changes build."""
    tree = {}
    for change in ordered({c.hash(): c for c in [*base, *changes]}):
        tree = apply_change(tree, change)
    return render(tree)


def lines(*items):
    return "".join(f"{item}\n" for item in items).encode()


class RoundTripTests(unittest.TestCase):
    def test_edit_rebuilds_the_files(self):
        cases = [
            {"a.txt": lines("one", "two")},
            {"a.txt": lines("one", "2", "three"), "b.txt": b"no newline"},
            {"b.txt": b"no newline\nat end"},
            {"empty.txt": b""},
            {"blob.bin": b"\x00\x01\x02"},
            {"a.txt": "unicode é中\n".encode()},
            {},
        ]
        tree = {}
        for clock, files in enumerate(cases, 1):
            _, tree = edit(tree, files, clock)
            self.assertEqual(render(tree), files)

    def test_random_edits_round_trip(self):
        rng = random.Random(11)
        words = ["alpha", "beta", "gamma", "delta", ""]
        tree, files = {}, {}
        for clock in range(1, 60):
            files = {
                f"f{n}.txt": lines(
                    *(rng.choice(words) for _ in range(rng.randint(0, 8)))
                )
                for n in range(3)
                if rng.random() < 0.8
            }
            _, tree = edit(tree, files, clock)
            self.assertEqual(render(tree), files)

    def test_no_edit_for_the_same_files(self):
        _, tree = edit({}, {"a.txt": lines("x")}, 1)
        self.assertIsNone(tree_edit(tree, {"a.txt": lines("x")}))

    def test_line_ids_are_deterministic(self):
        change, first = edit({}, {"a.txt": lines("x", "y")}, 1)
        self.assertEqual(apply_change({}, change), first)
        ids = [line.id for line in first["a.txt"].lines]
        self.assertEqual(len(set(ids)), 2)
        self.assertTrue(all(i.startswith(short_of(change.hash(), 20)) for i in ids))

    def test_touched(self):
        change, _ = edit({}, {"a": b"1\n", "b/c": b"2\n"}, 1)
        self.assertEqual(touched(change), {"a", "b/c"})

    def test_edits_only_touch_changed_files(self):
        _, tree = edit({}, {"a": b"1\n", "b": b"2\n"}, 1)
        change, _ = edit(tree, {"a": b"1\n", "b": b"3\n"}, 2)
        self.assertEqual(touched(change), {"b"})

    def test_missing_anchor_raises(self):
        base, tree = edit({}, {"a": lines("x")}, 1)
        later, _ = edit(tree, {"a": lines("x", "y")}, 2)
        with self.assertRaises(UnknownLine):
            apply_change({}, later)  # without the change that made "x"


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.base, self.tree = edit(
            {}, {"a.txt": lines("one", "two", "three", "four")}, 1
        )

    def fork(self, files, replica):
        change, _ = edit(self.tree, files, 2, replica)
        return change

    def test_edits_to_different_lines_both_land(self):
        a = self.fork({"a.txt": lines("ONE", "two", "three", "four")}, "a")
        b = self.fork({"a.txt": lines("one", "two", "three", "FOUR")}, "b")
        self.assertEqual(
            merged(a, b, base=[self.base]),
            {"a.txt": lines("ONE", "two", "three", "FOUR")},
        )

    def test_replacing_the_same_line_keeps_both(self):
        a = self.fork({"a.txt": lines("one", "TWO-a", "three", "four")}, "a")
        b = self.fork({"a.txt": lines("one", "TWO-b", "three", "four")}, "b")
        result = merged(a, b, base=[self.base])["a.txt"].decode().splitlines()
        self.assertEqual(result[0], "one")
        self.assertEqual(sorted(result[1:3]), ["TWO-a", "TWO-b"])
        self.assertEqual(result[3:], ["three", "four"])

    def test_inserts_at_the_same_place_both_land(self):
        a = self.fork({"a.txt": lines("one", "a1", "a2", "two", "three", "four")}, "a")
        b = self.fork({"a.txt": lines("one", "b1", "two", "three", "four")}, "b")
        result = merged(a, b, base=[self.base])["a.txt"].decode().splitlines()
        # Each insert stays in one piece; the later-applied one comes first.
        self.assertEqual(result, ["one", "b1", "a1", "a2", "two", "three", "four"])

    def test_deleting_the_same_line_twice(self):
        a = self.fork({"a.txt": lines("one", "three", "four")}, "a")
        b = self.fork({"a.txt": lines("one", "three", "four")}, "b")
        self.assertEqual(
            merged(a, b, base=[self.base]), {"a.txt": lines("one", "three", "four")}
        )

    def test_insert_next_to_a_deleted_line(self):
        a = self.fork({"a.txt": lines("one", "three", "four")}, "a")  # deletes two
        b = self.fork({"a.txt": lines("one", "two", "new", "three", "four")}, "b")
        self.assertEqual(
            merged(a, b, base=[self.base]),
            {"a.txt": lines("one", "new", "three", "four")},
        )

    def test_remove_and_edit_later_wins(self):
        removed = self.fork({}, "a")
        edited = self.fork({"a.txt": lines("one", "two", "three", "4")}, "b")
        # Equal clocks: replica "b" applies last, so the edit wins.
        self.assertEqual(
            merged(removed, edited, base=[self.base]),
            {"a.txt": lines("one", "two", "three", "4")},
        )
        removed_late = self.fork({}, "c")
        self.assertEqual(merged(removed_late, edited, base=[self.base]), {})

    def test_new_files_on_both_sides(self):
        a = self.fork({"a.txt": lines("one", "two", "three", "four"), "x": b"x\n"}, "a")
        b = self.fork({"a.txt": lines("one", "two", "three", "four"), "y": b"y\n"}, "b")
        self.assertEqual(set(merged(a, b, base=[self.base])), {"a.txt", "x", "y"})

    def test_binary_files_are_replaced_whole(self):
        a = self.fork({"a.txt": b"\x00a"}, "a")
        b = self.fork({"a.txt": b"\x00b"}, "b")
        self.assertEqual(merged(a, b, base=[self.base]), {"a.txt": b"\x00b"})

    def test_text_to_binary_and_back(self):
        to_binary, tree = edit(self.tree, {"a.txt": b"\x00\xff"}, 2)
        back, tree = edit(tree, {"a.txt": lines("fresh")}, 3)
        self.assertEqual(render(tree), {"a.txt": lines("fresh")})
        self.assertEqual(
            merged(to_binary, back, base=[self.base]), {"a.txt": lines("fresh")}
        )

    def test_merge_order_does_not_matter(self):
        rng = random.Random(5)
        words = ["one", "two", "three", "four", "five"]
        forks = []
        for n, replica in enumerate("abcd"):
            text = [w for w in words if rng.random() < 0.7] + [f"{replica}{n}"]
            rng.shuffle(text)
            forks.append(self.fork({"a.txt": lines(*text)}, replica))
        results = {
            tuple(
                sorted(merged(*rng.sample(forks, len(forks)), base=[self.base]).items())
            )
            for _ in range(6)
        }
        self.assertEqual(len(results), 1)


if __name__ == "__main__":
    unittest.main()
