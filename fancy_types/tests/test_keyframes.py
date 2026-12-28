"""Making history smaller: squash methods, keyframes and rebasing, and the
horizon replicas agree on before they forget anything."""

import json
import random
import time
import unittest

from fancy_types import Value, Versioned
from fancy_types.change import Change, change_from_json, change_to_json
from fancy_types.hashing import content_hash, json_hash
from fancy_types.horizon import agreed_clock, diverged_clocks, horizon_of, snap_to
from fancy_types.squash import (
    SQUASH_REPLICA,
    Keyframe,
    combine_with,
    covered_by,
    drop_redundant,
)
from fancy_types.value import replace_whole
from helpers import merge_dict, sync

combine = combine_with(replace_whole)


def counter(name):
    return Value({}, replica=name)


def write_colors(value, count, start=0):
    """Overwrites the same few keys, so most changes are redundant."""
    for i in range(start, start + count):
        value[f"k{i % 3}"] = i


def undoable(initial=0):
    """An int log whose edits are amounts, or ["undo", hash]."""
    return Versioned(
        initial,
        encode=lambda edit: json.dumps(edit).encode(),
        decode=json.loads,
        apply=lambda state, edit: state + edit,
        undoes=lambda edit: edit[1] if isinstance(edit, list) else None,
    )


H, P, Q, C1, C2 = (content_hash(name) for name in ("h", "p", "q", "c1", "c2"))


class ChangeCoversTests(unittest.TestCase):
    def test_an_ordinary_change_is_named_by_the_change_recipe(self):
        digest = Change(1, "a", b"x").digest()
        self.assertTrue(digest.startswith("fb1:"))
        self.assertEqual(Change(1, "a", b"x", ()).digest(), digest)

    def test_covers_are_part_of_the_hash(self):
        self.assertNotEqual(
            Change(1, "a", b"x").digest(), Change(1, "a", b"x", (H,)).digest()
        )

    def test_covers_are_sorted_and_must_be_digests(self):
        self.assertEqual(Change(2, "s", b"", (Q, P, Q)).covers, tuple(sorted((P, Q))))
        with self.assertRaises(ValueError):
            Change(2, "s", b"", ("not a digest",))

    def test_json_round_trips_with_and_without_covers(self):
        for change in [Change(1, "a", b"x"), Change(2, "b", b"y", (P, Q))]:
            data = change_to_json(change)
            self.assertEqual(change_from_json(data), change)
        self.assertNotIn("covers", change_to_json(Change(1, "a", b"x")))

    def test_covered_by_includes_what_earlier_squashes_covered(self):
        first = Change(1, "a", b"x")
        squash = Change(2, SQUASH_REPLICA, b"y", (C1, C2))
        self.assertEqual(
            set(covered_by([first, squash])),
            {first.digest(), squash.digest(), C1, C2},
        )


class DropRedundantTests(unittest.TestCase):
    def test_keeps_the_value_with_fewer_changes(self):
        value = counter("a")
        write_colors(value, 30)
        before = value.value
        kept = value.squash()
        self.assertEqual(value.value, before)
        self.assertEqual(len(kept), 3)
        self.assertEqual(len(value.changes()), 3)

    def test_is_the_default_method(self):
        a, b = counter("a"), counter("b")
        write_colors(a, 9)
        sync(a, b)
        self.assertEqual(a.squash(), b.squash(method=drop_redundant))

    def test_only_up_to_the_clock_given(self):
        value = counter("a")
        write_colors(value, 12)
        value.squash(through=6)
        clocks = [c.clock for c in value.changes()]
        self.assertEqual(clocks, [4, 5, 6, 7, 8, 9, 10, 11, 12])

    def test_dropped_changes_are_never_taken_again(self):
        a, b = counter("a"), counter("b")
        write_colors(a, 12)
        sync(a, b)
        a.squash()
        self.assertEqual(a.missing_hashes(b.hashes()), set())
        a.pull(b)
        self.assertEqual(len(a.changes()), 3)
        self.assertEqual(a.value, b.value)

    def test_drops_undone_changes_and_their_undos(self):
        log = undoable()
        kept = log.write(5, replica="a")
        gone = log.write(7, replica="a")
        log.write(["undo", gone], replica="a")
        self.assertEqual(log.squash(), [kept])
        self.assertEqual(log.value, 5)

    def test_squashing_nothing_is_a_no_op(self):
        value = counter("a")
        self.assertEqual(value.squash(), [])
        self.assertEqual(value.value, {})


class CombineTests(unittest.TestCase):
    def test_one_change_does_the_runs_work(self):
        value = counter("a")
        write_colors(value, 20)
        before = value.value
        [digest] = value.squash(method=combine)
        [change] = value.changes()
        self.assertEqual(change.digest(), digest)
        self.assertEqual(change.replica, SQUASH_REPLICA)
        self.assertEqual(change.clock, 20)
        self.assertEqual(len(change.covers), 20)
        self.assertEqual(value.value, before)

    def test_replicas_squashing_the_same_run_make_the_same_change(self):
        a, b = counter("a"), counter("b")
        write_colors(a, 10)
        write_colors(b, 10, start=50)
        sync(a, b)
        self.assertEqual(a.squash(method=combine), b.squash(method=combine))

    def test_the_squash_spreads_and_drops_the_originals(self):
        a, b, c = counter("a"), counter("b"), counter("c")
        write_colors(a, 10)
        sync(a, b)
        sync(b, c)
        a.squash(method=combine)
        b["late"] = 1
        sync(a, b)  # b takes the squash; a takes b's late write
        sync(b, c)
        for replica in [a, b, c]:
            self.assertEqual(len(replica.changes()), 2)
            self.assertEqual(replica.value, a.value)
        self.assertEqual(a.value["late"], 1)

    def test_an_original_arriving_after_the_squash_is_ignored(self):
        a, b = counter("a"), counter("b")
        write_colors(a, 5)
        originals = a.changes()
        sync(a, b)
        b.squash(method=combine)
        b.merge(originals)
        self.assertEqual(len(b.changes()), 1)
        self.assertEqual(b.value, a.value)

    def test_a_squash_of_a_squash_drops_the_first_ones_originals(self):
        a, b = counter("a"), counter("b")
        write_colors(a, 6)
        sync(a, b)  # b keeps the originals
        a.squash(method=combine)
        write_colors(a, 4, start=10)
        a.squash(method=combine)
        b.pull(a)
        self.assertEqual(len(b.changes()), 1)
        self.assertEqual(b.value, a.value)

    def test_versioned_sync_settles(self):
        a, b = counter("a"), counter("b")
        write_colors(a, 8)
        a.sync(b)
        a.squash(method=combine)
        write_colors(b, 3, start=20)
        a.sync(b)
        self.assertEqual(a.hashes(), b.hashes())
        self.assertEqual(a.value, b.value)

    def test_squashing_nothing_writes_nothing(self):
        self.assertEqual(counter("a").squash(method=combine), [])


class KeyframeTests(unittest.TestCase):
    def test_rebase_keeps_the_value_and_forgets_the_history(self):
        value = counter("a")
        write_colors(value, 20)
        before = value.value
        value.rebase(value.keyframe(through=15))
        self.assertEqual(value.value, before)
        self.assertEqual([c.clock for c in value.changes()], [16, 17, 18, 19, 20])
        self.assertEqual(value.base.clock, 15)

    def test_a_keyframe_of_everything(self):
        value = counter("a")
        write_colors(value, 4)
        frame = value.keyframe()
        self.assertEqual(frame, Keyframe(4, value.value))
        value.rebase(frame)
        self.assertEqual(value.changes(), [])
        self.assertEqual(value.value, frame.state)

    def test_changes_before_the_base_are_ignored_and_later_ones_kept(self):
        value = counter("a")
        write_colors(value, 5)
        value.rebase(value.keyframe())
        value.merge([Change(3, "z", b'["set_item", "zz", 1]')])
        value.merge([Change(9, "z", b'["set_item", "zz", 2]')])
        self.assertEqual(value.value["zz"], 2)
        self.assertEqual(len(value.changes()), 1)

    def test_writes_after_a_rebase_come_after_the_base(self):
        value = counter("a")
        value.rebase(Keyframe(100, {"x": 1}))
        value["y"] = 2
        [change] = value.changes()
        self.assertEqual(change.clock, 101)
        self.assertEqual(value.value, {"x": 1, "y": 2})

    def test_an_older_keyframe_is_refused(self):
        value = counter("a")
        value.rebase(Keyframe(10, {}))
        with self.assertRaises(ValueError):
            value.rebase(Keyframe(9, {}))
        value.rebase(Keyframe(10, {}))  # the same clock again is fine

    def test_a_new_replica_starts_from_anothers_keyframe(self):
        a, b = counter("a"), counter("b")
        write_colors(a, 30)
        frame = a.keyframe(through=25)
        b.rebase(frame)
        b.pull(a)
        self.assertEqual(b.value, a.value)
        self.assertEqual(len(b.changes()), 5)

    def test_the_keyframe_is_its_own_copy(self):
        value = counter("a")
        value["x"] = [1]
        frame = value.keyframe()
        value.rebase(frame)
        frame.state["x"].append(2)
        self.assertEqual(value.value, {"x": [1]})

    def test_sync_with_a_replica_still_holding_the_history_settles(self):
        a, b = counter("a"), counter("b")
        write_colors(a, 10)
        a.sync(b)
        a.rebase(a.keyframe())
        write_colors(b, 2, start=40)
        a.sync(b)
        self.assertEqual(a.value, b.value)
        self.assertEqual(a.missing_hashes(b.hashes()), set())

    def test_rebasing_forgets_retired_hashes_the_base_rules_out(self):
        value = counter("a")
        write_colors(value, 12)
        value.squash(through=6)
        self.assertEqual(len(value.retired()), 3)
        value.rebase(value.keyframe(through=8))
        self.assertEqual(value.retired(), set())

    def test_a_keyframe_folds_undos_in(self):
        log = undoable(1)
        log.write(5, replica="a")
        gone = log.write(7, replica="a")
        log.write(["undo", gone], replica="a")
        self.assertEqual(log.keyframe().state, 6)

    def test_merge_dict_rebases_too(self):
        value = merge_dict()
        value.write({"color": "red"}, replica="a")
        value.rebase(value.keyframe())
        value.write({"size": 3}, replica="a")
        self.assertEqual(value.value, {"color": "red", "size": 3})


class HorizonTests(unittest.TestCase):
    def test_nothing_is_final_until_every_replica_is_heard_from(self):
        self.assertEqual(horizon_of(50, [40, None]), 0)

    def test_the_horizon_is_the_lowest_latest_clock(self):
        self.assertEqual(horizon_of(50, [40, 60]), 40)
        self.assertEqual(horizon_of(30, [40, 60]), 30)
        self.assertEqual(horizon_of(7, []), 7)

    def test_snap_to(self):
        self.assertEqual(snap_to(99, 40), 80)
        self.assertEqual(snap_to(80, 40), 80)
        self.assertEqual(snap_to(0, 40), 0)
        for bad in [0, -1]:
            with self.assertRaises(ValueError):
                snap_to(10, bad)

    def test_agreed_is_the_latest_clock_all_marked_alike(self):
        own = {40: "x", 80: "y", 120: "z"}
        self.assertEqual(agreed_clock(own, [{40: "x", 80: "y"}, {80: "y"}]), 80)

    def test_no_agreement_without_a_shared_clock(self):
        self.assertIsNone(agreed_clock({}, [{40: "x"}]))
        self.assertIsNone(agreed_clock({40: "x"}, [{80: "x"}]))

    def test_a_differing_digest_is_never_agreed(self):
        own = {40: "x", 80: "y"}
        others = [{40: "x", 80: "BAD"}]
        self.assertEqual(agreed_clock(own, others), 40)
        self.assertEqual(diverged_clocks(own, others), [80])

    def test_alone_a_replica_agrees_with_itself(self):
        self.assertEqual(agreed_clock({40: "x"}, []), 40)


class Peer:
    """A replica in the simulation: its log, what it heard, its marks. The
    log is a sum, so losing any change shows in the value."""

    def __init__(self, name):
        self.name = name
        self.log = Value(0, replica=name)
        self.heard: dict[str, int | None] = {}
        self.marks: dict[int, str] = {}
        self.frames: dict[int, Keyframe] = {}


KEYFRAME_EVERY = 20


def pull_and_hear(peer, other):
    peer.log.pull(other.log)
    peer.heard[other.name] = other.log.clock


def keep_up(peer, peers):
    """Marks keyframes below the horizon, and rebases onto the agreed one."""
    others = [p for p in peers if p is not peer]
    horizon = horizon_of(peer.log.clock, [peer.heard.get(p.name) for p in others])
    point = snap_to(horizon, KEYFRAME_EVERY)
    base = peer.log.base.clock if peer.log.base else 0
    if point > base and point not in peer.marks:
        frame = peer.log.keyframe(through=point)
        peer.frames[point] = frame
        peer.marks[point] = json_hash(frame.state)
    agreed = agreed_clock(peer.marks, [p.marks for p in others])
    if agreed is not None and agreed > base:
        peer.log.rebase(peer.frames[agreed])


class IntegrationTests(unittest.TestCase):
    def run_game(self, seed, rounds=300):
        rng = random.Random(seed)
        peers = [Peer(n) for n in "abc"]
        everything = Value(0, replica="everything")  # never forgets
        for _ in range(rounds):
            peer = rng.choice(peers)
            action = rng.random()
            if action < 0.5:
                peer.log += rng.randrange(1, 100)
            elif action < 0.9:
                pull_and_hear(peer, rng.choice([p for p in peers if p is not peer]))
            else:
                keep_up(peer, peers)
            for p in peers:
                everything.merge(p.log.changes())
        for _ in range(2):
            for peer in peers:
                for other in peers:
                    if other is not peer:
                        pull_and_hear(peer, other)
        return peers, everything

    def test_replicas_that_forget_still_agree_with_one_that_never_does(self):
        rebased = 0
        for seed in range(20):
            peers, everything = self.run_game(seed)
            for peer in peers:
                self.assertEqual(peer.log.value, everything.value, (seed, peer.name))
            rebased += sum(1 for p in peers if p.log.base is not None)
        self.assertGreater(rebased, 20)  # the test exercised forgetting

    def test_forgetting_keeps_the_logs_small(self):
        peers, everything = self.run_game(3, rounds=2000)
        for _ in range(3):
            for peer in peers:
                keep_up(peer, peers)
        held = max(len(p.log.changes()) for p in peers)
        self.assertLess(held, len(everything.changes()) / 4)


class PerformanceTests(unittest.TestCase):
    """Timings to know, with generous bounds."""

    def test_keyframe_and_rebase_of_ten_thousand_changes(self):
        value = counter("a")
        for i in range(10_000):
            value.merge([Change(i + 1, "a", json.dumps(["set_item", "k", i]).encode())])
        start = time.perf_counter()
        value.rebase(value.keyframe(through=9_000))
        elapsed = time.perf_counter() - start
        self.assertEqual(len(value.changes()), 1_000)
        self.assertLess(elapsed, 5.0, f"keyframe and rebase took {elapsed:.2f}s")

    def test_drop_redundant_replays_once_per_change(self):
        value = counter("a")
        write_colors(value, 300)
        start = time.perf_counter()
        value.squash()
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 10.0, f"dropping 300 took {elapsed:.2f}s")


if __name__ == "__main__":
    unittest.main()
