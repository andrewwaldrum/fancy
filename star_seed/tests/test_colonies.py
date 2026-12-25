"""Colonies: bloom on the land, two resources, towers that build drones
first and rise after, and the brains that play it."""

from __future__ import annotations

import copy
import math
import random
import time

import pytest

from fancy_types.change import Change
from star_seed.bots import (
    CARRY,
    GROW,
    RISE,
    colony_goal,
    decide_colony_effect,
    decide_drone_effect,
    wanted_resources,
)
from star_seed.codec import (
    UNREADABLE,
    change_line,
    change_of_line,
    decode_effect,
    encode_effect,
)
from star_seed.effects import (
    BLOOM_SHARDS,
    BUILD_SPOTS,
    CRYSTAL_SHARDS,
    DRONE_COST,
    DRONE_MOVE,
    MAX_DRONES,
    RESOURCES,
    RULES_VERSION,
    TOWER_GOAL,
    apply_effect,
    build_effect,
    build_spot,
    deposit_effect,
    drones_of,
    empty_state,
    found_effect,
    is_covered,
    is_drone_free,
    is_growing,
    launch_effect,
    spawn_effect,
    spend,
    strike_effect,
    tower_centre,
    tower_cost,
)
from star_seed.fractal import (
    ROCK_LEVEL,
    leaves_of,
    presence_of,
    LEAF,
    strike_leaf,
)
from star_seed.honeycomb import cell_key, centre_of, children_of
from star_seed.motion import DRONE_RADIUS, STEP_UP, slide
from star_seed.render import entity_frame
from star_seed.session import COLONIES, YOU, start_session, step_session
from star_seed.store import Recipe, StoreError, open_store, recipe_of_json, store_of
from star_seed.world import (
    BLOOM,
    BLOOM_DEPTH,
    CRYSTAL,
    World,
    WorldSpec,
    base_material,
    generate_world,
    height_at,
    level0_cells_of_chunk,
)

SMALL = WorldSpec(7, width=32, height=24, depth=32, sea_level=8)
OWNER = "bot-1"
FIRST = "bot-1.0"


@pytest.fixture(scope="module")
def world() -> World:
    return generate_world(SMALL)


def ore_cells(world: World, ore: int) -> list:
    return [cell for cells in world.ore_buckets[ore].values() for cell in cells]


def colony(world: World, tower=(16, 9, 18), drones: int = 1) -> dict:
    """A state with a tower, and `drones` drones far above the land."""
    state = empty_state()
    apply_effect(world, state, found_effect(OWNER, tower))
    apply_effect(world, state, spawn_effect(FIRST, OWNER, (2.5, 22.5, 2.5)))
    for n in range(1, drones):
        state["drones"][f"{OWNER}.{n}"] = dict(state["drones"][FIRST], x=2.5 + n)
    return state


def bank(state: dict, crystal: int = 0, bloom: int = 0) -> dict:
    tower = state["towers"][OWNER]
    tower.update(crystal=crystal, bloom=bloom)
    return tower


def carry(state: dict, drone: str, crystal: int = 0, bloom: int = 0) -> None:
    """Puts the drone beside its tower, holding a load."""
    x, y, z = tower_centre(state["towers"][OWNER])
    state["drones"][drone].update(x=x + 1, y=y, z=z, crystal=crystal, bloom=bloom)


# ===================================================================
# Bloom in the world
# ===================================================================


def test_bloom_grows_only_in_the_top_layer_of_the_land(world):
    blooms = ore_cells(world, BLOOM)
    assert blooms
    for cell in blooms:
        x, y, z = centre_of(cell)
        ground = height_at(world, round(2 * x), round(2 * z))
        assert ground - BLOOM_DEPTH <= y < ground
        assert ground >= SMALL.sea_level + 1


def test_every_ore_cell_is_indexed_and_nothing_else(world):
    found = {CRYSTAL: set(), BLOOM: set()}
    for chunk in world.chunks:
        for cell in level0_cells_of_chunk(world, chunk):
            material = base_material(world, cell)
            if material in found:
                found[material].add(cell)
    for ore, cells in found.items():
        assert set(ore_cells(world, ore)) == cells


def test_bloom_comes_from_the_seed(world):
    again = generate_world(SMALL)
    assert ore_cells(again, BLOOM) == ore_cells(world, BLOOM)
    other = generate_world(WorldSpec(8, width=32, height=24, depth=32, sea_level=8))
    assert ore_cells(other, BLOOM) != ore_cells(world, BLOOM)


def test_bloom_is_picked_in_one_split(world):
    marks = {}
    root = ore_cells(world, BLOOM)[0]
    assert strike_leaf(world, marks, root) is None
    piece = children_of(root)[0]
    assert piece.level == ROCK_LEVEL and presence_of(world, marks, piece) == LEAF
    assert strike_leaf(world, marks, piece) == BLOOM


# ===================================================================
# Resources and costs
# ===================================================================


def test_costs_grow_with_height_in_both_resources():
    for levels in range(TOWER_GOAL - 1):
        low, high = tower_cost(levels), tower_cost(levels + 1)
        assert all(high[r] > low[r] > 0 for r in RESOURCES)


def test_covering_and_spending():
    holder = {CRYSTAL_SHARDS: 30, BLOOM_SHARDS: 4}
    assert is_covered(holder, {CRYSTAL_SHARDS: 30})
    assert not is_covered(holder, {CRYSTAL_SHARDS: 30, BLOOM_SHARDS: 5})
    assert is_covered(holder, {})
    spend(holder, {CRYSTAL_SHARDS: 10, BLOOM_SHARDS: 4})
    assert holder == {CRYSTAL_SHARDS: 20, BLOOM_SHARDS: 0}


@pytest.mark.parametrize("ore, resource", [(CRYSTAL, "crystal"), (BLOOM, "bloom")])
def test_striking_ore_gathers_its_resource(world, ore, resource):
    state = colony(world)
    root = ore_cells(world, ore)[0]
    leaf = root
    gathered = None
    for _ in range(40):  # down to its finest piece, then gathered
        x, y, z = centre_of(leaf)
        state["drones"][FIRST].update(x=x, y=y, z=z)
        apply_effect(world, state, strike_effect(FIRST, cell_key(leaf), "mine"))
        if state["drones"][FIRST][resource]:
            gathered = resource
            break
        leaf = next(leaves_of(world, state["cells"], root))
    assert gathered == resource
    other = next(r for r in RESOURCES if r != resource)
    assert state["drones"][FIRST][other] == 0
    assert state["gathered"][OWNER] == {resource: 1, other: 0}


def test_a_blast_gathers_both_resources(world):
    state = empty_state()
    apply_effect(world, state, found_effect(YOU, (26, 9, 6)))
    bloom = ore_cells(world, BLOOM)[0]
    x, y, z = centre_of(bloom)
    apply_effect(world, state, launch_effect(YOU, (x, 22.0, z), 0))
    apply_effect(world, state, ["blast", YOU, x, y, z, 1])
    assert state["ships"][YOU]["bloom"] > 0
    assert set(state["gathered"][YOU]) == set(RESOURCES)


# ===================================================================
# A colony grows, then rises
# ===================================================================


def test_a_colony_starts_with_one_drone_once(world):
    state = colony(world)
    apply_effect(world, state, spawn_effect("bot-1.9", OWNER, (3.5, 22.5, 3.5)))
    assert drones_of(state, OWNER) == [FIRST]


def test_a_tower_builds_a_drone_from_its_crystal(world):
    state = colony(world)
    tower = bank(state, crystal=DRONE_COST[CRYSTAL_SHARDS] + 3, bloom=7)
    apply_effect(world, state, build_effect(OWNER, "bot-1.1"))
    built = state["drones"]["bot-1.1"]
    assert built["owner"] == OWNER and built["task"] == "roam"
    assert (tower["crystal"], tower["bloom"]) == (3, 7)
    spot = (built["x"], built["y"], built["z"])
    assert math.dist(spot, tower_centre(tower)) < tower["levels"] + 2.5


@pytest.mark.parametrize(
    "why, setup",
    [
        ("short of crystal", lambda s: bank(s, crystal=DRONE_COST["crystal"] - 1)),
        ("name taken", lambda s: s["drones"].update({"bot-1.1": {}})),
        ("colony full", lambda s: s["drones"].update(colony_drones(s, MAX_DRONES))),
        ("no tower", lambda s: s["towers"].clear()),
    ],
)
def test_a_tower_refuses_a_build(world, why, setup):
    state = colony(world)
    bank(state, crystal=500)
    setup(state)
    before = copy.deepcopy(state)
    apply_effect(world, state, build_effect(OWNER, "bot-1.1"))
    assert state == before, why


def colony_drones(state, count):
    first = state["drones"][FIRST]
    return {f"{OWNER}.{n}": dict(first) for n in range(1, count)}


def test_a_ship_owner_has_no_colony_to_build(world):
    state = empty_state()
    apply_effect(world, state, found_effect(YOU, (26, 9, 6)))
    state["towers"][YOU]["crystal"] = 500
    apply_effect(world, state, build_effect(YOU, "you.0"))
    assert not state["drones"]


def test_a_buried_tower_has_nowhere_to_build(world):
    state = colony(world, tower=(8, 2, 8))
    spots = [(8.5 + dx, 2.5 + dy, 8.5 + dz) for dx, dy, dz in BUILD_SPOTS]
    assert not any(is_drone_free(world, state, s) for s in spots)
    assert build_spot(world, state, state["towers"][OWNER]) is None
    bank(state, crystal=500)
    apply_effect(world, state, build_effect(OWNER, "bot-1.1"))
    assert "bot-1.1" not in state["drones"]


def test_a_growing_colony_saves_its_bank_for_drones(world):
    state = colony(world, drones=MAX_DRONES - 1)
    carry(state, FIRST, crystal=500, bloom=500)
    apply_effect(world, state, deposit_effect(FIRST))
    tower = state["towers"][OWNER]
    assert tower["levels"] == 0 and tower["crystal"] == 500
    apply_effect(world, state, build_effect(OWNER, "bot-1.9"))  # the last drone
    assert not is_growing(state, OWNER)
    assert tower["levels"] > 0  # risen at once, from what it saved


def test_a_level_needs_both_resources(world):
    state = colony(world, drones=MAX_DRONES)
    carry(state, FIRST, crystal=10_000)
    apply_effect(world, state, deposit_effect(FIRST))
    assert state["towers"][OWNER]["levels"] == 0
    carry(state, FIRST, bloom=tower_cost(0)["bloom"])
    apply_effect(world, state, deposit_effect(FIRST))
    assert state["towers"][OWNER]["levels"] == 1


def test_a_ship_tower_rises_without_a_colony(world):
    state = empty_state()
    apply_effect(world, state, found_effect(YOU, (26, 9, 6)))
    apply_effect(world, state, launch_effect(YOU, (26.5, 12.0, 6.5), 0))
    state["ships"][YOU].update(crystal=tower_cost(0)["crystal"], bloom=99)
    apply_effect(world, state, deposit_effect(YOU))
    assert state["towers"][YOU]["levels"] == 1
    assert state["towers"][YOU]["bloom"] == 99 - tower_cost(0)["bloom"]


# ===================================================================
# The brains
# ===================================================================


def test_a_growing_colony_wants_crystal_only(world):
    state = colony(world)
    assert colony_goal(state, OWNER) == GROW
    assert wanted_resources(state, OWNER) == [CRYSTAL_SHARDS]


def test_a_rising_colony_wants_what_its_tower_lacks_most(world):
    state = colony(world, drones=MAX_DRONES)
    assert colony_goal(state, OWNER) == RISE
    cost = tower_cost(0)
    bank(state, crystal=cost["crystal"] - 1, bloom=0)
    assert wanted_resources(state, OWNER) == [BLOOM_SHARDS, CRYSTAL_SHARDS]
    bank(state, crystal=0, bloom=cost["bloom"] - 1)
    assert wanted_resources(state, OWNER) == [CRYSTAL_SHARDS, BLOOM_SHARDS]
    bank(state, crystal=cost["crystal"] * 5, bloom=0)
    assert wanted_resources(state, OWNER) == [BLOOM_SHARDS]  # crystal is covered
    state["towers"][OWNER]["levels"] = TOWER_GOAL
    assert wanted_resources(state, OWNER) == []


def test_the_colony_builds_while_it_grows_and_its_bank_covers_one(world):
    state = colony(world)
    assert decide_colony_effect(state, OWNER, "bot-1.1") is None
    bank(state, crystal=DRONE_COST["crystal"])
    assert decide_colony_effect(state, OWNER, "bot-1.1") == build_effect(
        OWNER, "bot-1.1"
    )
    state["drones"].update(colony_drones(state, MAX_DRONES))
    assert decide_colony_effect(state, OWNER, "bot-1.9") is None


def test_a_full_drone_goes_home_and_deposits(world):
    state = colony(world)
    state["drones"][FIRST].update(crystal=CARRY, x=12.5, y=14.5, z=14.5)
    effect = decide_drone_effect(world, state, FIRST, 0.0)
    assert effect[0] in ("move", "strike") and effect[-1] in ("home", "dig")
    carry(state, FIRST, crystal=CARRY)
    assert decide_drone_effect(world, state, FIRST, 0.0) == deposit_effect(FIRST)


def drone_over_bloom(world, state):
    """Puts the colony's drone just above a bloom cell it can reach."""
    for cell in ore_cells(world, BLOOM):
        x, y, z = centre_of(cell)
        above = (x, y + 1.0, z)
        if is_drone_free(world, state, above):
            state["drones"][FIRST].update(x=above[0], y=above[1], z=above[2])
            return
    raise AssertionError("no open bloom")


def test_growing_drones_leave_bloom_and_rising_ones_pick_it(world):
    state = colony(world)
    drone_over_bloom(world, state)
    growing = decide_drone_effect(world, state, FIRST, 0.0)
    assert growing[-1] in ("seek", "mine", "dig")
    state["drones"].update(colony_drones(state, MAX_DRONES))
    for drone in drones_of(state, OWNER)[1:]:
        state["drones"][drone]["y"] = 22.5
    bank(state, crystal=10_000)
    rising = decide_drone_effect(world, state, FIRST, 0.0)
    assert rising[-1] in ("forage", "pick")


# ===================================================================
# Moving
# ===================================================================


def test_a_slide_climbs_once_so_every_step_is_legal(world):
    """Before, a step blocked on both level axes climbed twice and came
    out longer than the rules allow, so a drone could stall for good."""
    rng = random.Random(5)
    state = empty_state()
    for _ in range(3000):
        here = (rng.uniform(1, 31), rng.uniform(6, 16), rng.uniform(1, 31))
        if not is_drone_free(world, state, here):
            continue
        angle = rng.uniform(0, 2 * math.pi)
        pitch = rng.uniform(-1, 1)
        delta = tuple(
            0.4 * c
            for c in (
                math.cos(angle) * math.cos(pitch),
                math.sin(pitch),
                math.sin(angle) * math.cos(pitch),
            )
        )
        there = slide(world, state, here, delta, DRONE_RADIUS, 24)
        assert math.dist(here, there) <= 0.4 + STEP_UP + 1e-6
        assert math.dist(here, there) <= DRONE_MOVE + 1e-6


# ===================================================================
# The log: codec, recipe, frames
# ===================================================================


@pytest.mark.parametrize("task", ["seek", "mine", "forage", "pick", "dig", "home"])
def test_every_task_round_trips(task):
    effect = ["move", "bot-1.2", 1.5, 2.25, 3.0, task]
    assert decode_effect(encode_effect(effect)) == effect


def test_a_build_names_the_tower_and_the_new_drone():
    effect = build_effect(OWNER, "bot-1.4")
    assert encode_effect(effect) == b"b bot-1 bot-1.4"
    assert decode_effect(b"b bot-1 bot-1.4") == effect
    assert decode_effect(b"b bot-1.0 bot-1.1 64 128 192") == UNREADABLE  # old rules
    with pytest.raises(ValueError):
        encode_effect(["build", "bot-1.0", "bot-1.1", 1.0, 2.0, 3.0])
    change = Change(7, OWNER, encode_effect(effect))
    assert change_of_line(change_line(change)) == change


def test_the_rules_version_names_its_own_store(tmp_path):
    recipe = Recipe(OWNER, SMALL, False)
    assert recipe.rules == RULES_VERSION
    older = Recipe(OWNER, SMALL, False, rules=RULES_VERSION - 1)
    assert store_of(tmp_path, recipe) != store_of(tmp_path, older)
    data = {"name": OWNER, "spec": vars(SMALL), "flies_ship": False}
    assert recipe_of_json(data).rules == 1  # written before rules had versions
    open_store(tmp_path / "old", older)
    with pytest.raises(StoreError):
        open_store(tmp_path / "old", recipe)


def test_frames_show_each_colony_its_goal_and_both_resources(world):
    session = start_session(SMALL)
    for _ in range(10):
        step_session(session)
    frame = entity_frame(session.peers[YOU], (0, ""), False)
    assert frame["colonies"]["bot-1"] == {"drones": 1, "goal": GROW}
    assert frame["max_drones"] == MAX_DRONES and frame["carry"] == CARRY
    assert frame["drone_cost"] == [DRONE_COST["crystal"], 0]
    for drone in frame["drones"]:
        assert len(drone[5]) == len(RESOURCES)
    for tower in frame["towers"]:
        assert len(tower[5]) == len(tower[6]) == len(RESOURCES)


# ===================================================================
# Whole games
# ===================================================================


def play(spec: WorldSpec, ticks: int, watch) -> tuple:
    session = start_session(spec)
    for _ in range(ticks):
        step_session(session)
        watch(session.peers[YOU].ledger.state)
    return session


def test_colonies_grow_to_full_before_their_towers_rise():
    seen = {name: {"most": 0, "rose_at": None} for name in COLONIES}
    tick = [0]

    def watch(state):
        tick[0] += 1
        for name in COLONIES:
            count = len(drones_of(state, name))
            assert count <= MAX_DRONES
            seen[name]["most"] = max(seen[name]["most"], count)
            if state["towers"][name]["levels"] and seen[name]["rose_at"] is None:
                assert count == MAX_DRONES  # risen only when grown
                seen[name]["rose_at"] = tick[0]

    session = play(SMALL, 700, watch)
    for name in COLONIES:
        assert seen[name]["most"] == MAX_DRONES
        assert seen[name]["rose_at"] is not None
    digests = {p.ledger.digest() for p in session.peers.values()}
    assert len(digests) <= 2  # the newest changes may still be in flight
    gathered = session.peers[YOU].ledger.state["gathered"]
    assert all(gathered[name]["bloom"] > 0 for name in COLONIES)


def test_a_full_size_game_is_won(capsys):
    """Performance: a whole game, at full size, to a winner."""
    started = time.perf_counter()
    winner = []

    def watch(state):
        if state["winner"] and not winner:
            winner.append((state["winner"], session_tick[0]))
        session_tick[0] += 1

    session_tick = [1]
    play(WorldSpec(7), 3200, watch)
    seconds = time.perf_counter() - started
    with capsys.disabled():
        print(f"\n  full game: {winner} after {seconds:.1f}s for 3200 ticks")
    assert winner and winner[0][0] in COLONIES
    assert seconds < 90
