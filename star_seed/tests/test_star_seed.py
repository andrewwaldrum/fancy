"""star_seed: the map, the rules, the ledger's rollback, and peers that
converge through conflux."""

import json
import random
import unittest
from functools import partial

from star_seed import effects as fx
from star_seed.ledger import CHECKPOINT_EVERY, Ledger
from star_seed.render import frame_of_session
from star_seed.server import Game
from star_seed.session import (
    BOT_PEERS,
    YOU,
    start_session,
    step_session,
    sync_peers,
    toggle_partition,
    your_ship_cell,
)
from star_seed.world import BEDROCK, EMPTY, ORE, ROCK, WorldMap, generate_map

# A tiny hand-made map: bedrock around, rock and ore inside.
TINY = WorldMap(
    0,
    7,
    5,
    (
        "XXXXXXX",
        "X  #* X",
        "X   * X",
        "X #   X",
        "XXXXXXX",
    ),
)


def tiny_ledger(replica: str) -> Ledger:
    return Ledger(
        fx.empty_state(),
        replica=replica,
        apply_in_place=partial(fx.apply_effect, TINY),
    )


class MapTests(unittest.TestCase):
    def test_same_seed_same_map(self):
        self.assertEqual(generate_map(3), generate_map(3))
        self.assertNotEqual(generate_map(3).rows, generate_map(4).rows)

    def test_walled_with_bedrock_and_holds_ore(self):
        world = generate_map(3)
        self.assertTrue(set(world.rows[0]) == set(world.rows[-1]) == {BEDROCK})
        self.assertTrue(all(r[0] == r[-1] == BEDROCK for r in world.rows))
        text = "".join(world.rows)
        self.assertGreater(text.count(ORE), 100)
        self.assertGreater(text.count(ROCK), text.count(EMPTY) / 3)


class RuleTests(unittest.TestCase):
    def setUp(self):
        self.state = fx.empty_state()
        self.apply(fx.spawn_effect("b", "bot-1", (3, 2)))

    def apply(self, effect):
        fx.apply_effect(TINY, self.state, effect)

    def bot(self):
        return self.state["bots"]["b"]

    def test_mining_ore_carries_it_and_opens_the_tile(self):
        self.apply(fx.mine_effect("b", (4, 2)))
        self.assertEqual(self.bot()["ore"], 1)
        self.assertEqual(self.state["tiles"]["4,2"], EMPTY)
        self.assertEqual(self.state["mined"], {"bot-1": 1})
        self.apply(fx.mine_effect("b", (4, 2)))  # nothing left there
        self.assertEqual(self.bot()["ore"], 1)

    def test_illegal_effects_change_nothing(self):
        before = json.dumps(self.state, sort_keys=True)
        self.apply(fx.move_effect("b", (3, 1)))  # rock
        self.apply(fx.move_effect("b", (1, 1)))  # not beside it
        self.apply(fx.mine_effect("b", (3, 4)))  # bedrock
        self.apply(fx.build_effect("b", "c", (2, 2)))  # no ore
        self.apply(["warp", "b", 9, 9])  # unknown
        self.assertEqual(json.dumps(self.state, sort_keys=True), before)

    def test_building_spends_ore(self):
        self.bot()["ore"] = fx.BUILD_COST
        self.apply(fx.build_effect("b", "c", (2, 2)))
        self.assertEqual(self.bot()["ore"], 0)
        self.assertEqual(self.state["bots"]["c"]["owner"], "bot-1")

    def test_a_blast_clears_rock_and_ore_not_bedrock(self):
        self.apply(fx.launch_effect("s", (3, 2)))
        self.apply(fx.blast_effect("s", (3, 2), tick=1))
        self.assertEqual(self.state["tiles"]["3,1"], EMPTY)
        self.assertEqual(self.state["tiles"]["4,1"], EMPTY)
        self.assertNotIn("3,4", self.state["tiles"])  # bedrock stays
        self.assertEqual(self.state["blasts"], [[3, 2, 1]])


class LedgerTests(unittest.TestCase):
    def test_two_bots_mining_one_ore_agree_who_got_it(self):
        a, b = tiny_ledger("a"), tiny_ledger("b")
        a.write(fx.spawn_effect("a1", "a", (4, 3)))
        b.write(fx.spawn_effect("b1", "b", (5, 2)))
        a.sync(b)
        a.write(fx.mine_effect("a1", (4, 2)))  # both at once
        b.write(fx.mine_effect("b1", (4, 2)))
        a.sync(b)
        self.assertEqual(a.state, b.state)
        carried = [bot["ore"] for bot in a.state["bots"].values()]
        self.assertEqual(sorted(carried), [0, 1])

    def test_incremental_state_matches_a_full_replay(self):
        # Many writes on three replicas, synced at random: late changes
        # sort into the middle and make the ledgers roll back.
        rng = random.Random(5)
        ledgers = [tiny_ledger(name) for name in "abc"]
        for i, ledger in enumerate(ledgers):
            ledger.write(
                fx.spawn_effect(f"{ledger.replica}0", ledger.replica, (1 + i, 3 - i))
            )
        for _ in range(3 * CHECKPOINT_EVERY):
            ledger = rng.choice(ledgers)
            bot = f"{ledger.replica}0"
            cell = (rng.randrange(1, 6), rng.randrange(1, 4))
            ledger.write(rng.choice([fx.move_effect, fx.mine_effect])(bot, cell))
            if rng.random() < 0.05:
                rng.choice(ledgers).sync(rng.choice(ledgers))
            _ = ledger.state
        self.assertGreater(sum(l.rollbacks for l in ledgers), 0)
        for ledger in ledgers:
            self.assertEqual(ledger.state, ledger.log.value)
        ledgers[0].sync(ledgers[1])
        ledgers[1].sync(ledgers[2])
        ledgers[0].sync(ledgers[1])
        self.assertTrue(ledgers[0].state == ledgers[1].state == ledgers[2].state)


class SessionTests(unittest.TestCase):
    def test_colonies_grow_and_replicas_converge(self):
        session = start_session(7)
        for _ in range(300):
            step_session(session)
        state = session.peers[YOU].ledger.state
        for name in BOT_PEERS:
            self.assertGreater(len(fx.bots_of(state, name)), 1)
        self.assertEqual(len(set(session.digests.values())), 1)

    def test_a_partition_diverges_then_heals(self):
        session = start_session(7)
        for _ in range(20):
            step_session(session)
        toggle_partition(session)
        for _ in range(40):
            step_session(session)
        self.assertGreater(len(set(session.digests.values())), 1)
        toggle_partition(session)
        sync_peers(session)
        self.assertEqual(len(set(session.digests.values())), 1)

    def test_your_inputs_fly_your_ship(self):
        game = Game(start_session(7))
        start = your_ship_cell(game.session)
        game.take_input({"steer": [0, -1]})
        step_session(game.session)
        self.assertEqual(your_ship_cell(game.session), (start[0], start[1] - 1))

    def test_a_frame_is_json(self):
        frame = json.loads(json.dumps(frame_of_session(start_session(7))))
        self.assertEqual([v["name"] for v in frame["views"]], [YOU, *BOT_PEERS])
        self.assertEqual(len(frame["views"][0]["rows"]), frame["height"])


if __name__ == "__main__":
    unittest.main()
