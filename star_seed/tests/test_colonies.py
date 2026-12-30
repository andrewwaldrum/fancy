"""Colonies: bloom on the land, goods and power, buildings and lines,
towers that build bots and rise, the strategies, and the brains that
play them."""

from __future__ import annotations

import copy
import math
import random
import time

import pytest

from fancy_types.change import Change
from star_seed.bots import (
    COURIER,
    ERECT,
    FIT,
    GATHERING,
    WIRE,
    ColonyMemory,
    Job,
    assign_jobs,
    building_spot,
    decide_bot_effect,
    is_loaded_for,
    is_low,
    is_wandering,
    note_progress,
    line_job,
    next_building_id,
    power_short,
    power_sources,
    power_to_get_back,
    remembered_spot,
    spare_power,
    tower_reserve,
)
from star_seed.codec import (
    TASK_LETTERS,
    UNREADABLE,
    change_line,
    change_of_line,
    decode_effect,
    encode_effect,
)
from star_seed.economy import (
    ADDONS,
    BATTERY,
    BLOOM_SHARDS,
    CELL,
    CRYSTAL_SHARDS,
    DRILL,
    FACTORY,
    GOODS,
    RESOURCES,
    SEGMENT,
    SOLAR,
    add_power,
    cargo_of,
    empty_goods,
    even_out,
    expand_parts,
    is_covered,
    lacking,
    level_cost,
    level_power,
    spend,
    bot_capacity,
)
from star_seed.effects import (
    RULES_VERSION,
    apply_effect,
    build_effect,
    build_spot,
    can_build_bot,
    charge_effect,
    deposit_effect,
    bots_of,
    empty_state,
    erect_effect,
    fit_effect,
    found_effect,
    holder_of,
    is_bot_free,
    is_open_spot,
    launch_effect,
    move_effect,
    order_effect,
    pulse_effect,
    pulses_of,
    raise_effect,
    share_effect,
    spawn_effect,
    strike_effect,
    tower_centre,
    tower_id,
    wire_effect,
)
from star_seed.fractal import (
    LEAF,
    leaves_of,
    presence_of,
    solid_leaf_at,
    strike_leaf,
)
from star_seed.honeycomb import cell_key, cells_of_cube, centre_of, children_of
from star_seed.motion import (
    is_free,
    is_supported,
    is_walk_legal,
    landing,
    position_of,
    slide,
    walk,
)
from star_seed.paths import (
    Paths,
    Survey,
    survey_of,
    cube_centre as standing_centre,
    cube_of,
    is_at,
    is_foundation,
    look_at,
    plan_path,
)
from star_seed.plans import (
    Step,
    current_step,
    decide_colony_effects,
    is_connected,
    is_fed_by_solar,
    is_step_done,
    parts_wanted,
    step_of_text,
    strategy_of_text,
    wanted_resources,
)
from star_seed.render import entity_frame
from star_seed.session import YOU, player_names, start_session, step_session
from star_seed.store import Recipe, StoreError, open_store, recipe_of_json, store_of
from star_seed.world import (
    AIR,
    BLOOM,
    CRYSTAL,
    World,
    WorldSpec,
    base_material,
    generate_world,
    height_at,
    index_chunk,
    level0_cells_of_chunk,
)
from star_seed.config import BOTS, BREAKING, ECONOMY, MOTION, PATHS, PLANS, RULES, WORLD

SMALL = WorldSpec(7, height=24, sea_level=8)
OWNER = "player-1"
FIRST = "player-1.0"
TOWER = "player-1.tower"
TOWER_CUBE = (16, 8, 18)
"""On the land of SMALL, with open sky beside it."""
GRID = strategy_of_text("grid")


@pytest.fixture(scope="module")
def world() -> World:
    return generate_world(SMALL)


# region helpers


CHUNKS = [(0, 0), (0, 1), (1, 0), (1, 1)]
"""The chunks the tests look at (the world goes on past them)."""


def ore_cells(world: World, ore: int) -> list:
    """The indexed cells of an ore in CHUNKS (indexed first)."""
    for chunk in CHUNKS:
        index_chunk(world, chunk)
    return [cell for cells in world.ore_buckets[ore].values() for cell in cells]


def colony(world: World, bots: int = 1) -> dict:
    """A state with a tower, and `bots` bots far above the land."""
    state = empty_state()
    apply_effect(world, state, found_effect(OWNER, TOWER_CUBE))
    apply_effect(world, state, spawn_effect(FIRST, OWNER, (2.5, 22.5, 2.5)))
    for n in range(1, bots):
        state["bots"][f"{OWNER}.{n}"] = dict(state["bots"][FIRST], x=2.5 + n, addons=[])
    return state


def bank(state: dict, **goods: int) -> dict:
    tower = state["towers"][OWNER]
    tower.update(goods)
    return tower


def beside(state: dict, bot: str, point, dx: float = 1.0) -> None:
    """Puts a bot just off a point (dx across)."""
    x, y, z = point
    state["bots"][bot].update(x=x + dx, y=y, z=z)


def beside_tower(state: dict, bot: str) -> None:
    beside(state, bot, tower_centre(state["towers"][OWNER]))


def cube_centre(cube) -> tuple:
    return cube[0] + 0.5, cube[1] + 0.5, cube[2] + 0.5


def with_building(world, state, kind=SOLAR, name=None, power=0) -> str:
    """Erects a building at the colony's spot for it (by its first
    bot, given what it costs); returns its id."""
    name = name or next_building_id(state, OWNER, kind)
    cube = building_spot(world, state, OWNER, kind)
    assert cube is not None
    tower = state["towers"][OWNER]
    for good, n in ECONOMY.buildings[kind].cost.items():
        tower[good] += n
    state["bots"][FIRST]["power"] = ECONOMY.bot_capacity
    beside(state, FIRST, cube_centre(cube), dx=1.6)
    apply_effect(world, state, erect_effect(FIRST, kind, name, cube))
    assert name in state["buildings"]
    state["buildings"][name]["power"] = power
    return name


def unchanged(world, state, effect) -> bool:
    before = copy.deepcopy(state)
    apply_effect(world, state, effect)
    return state == before


# endregion
# ===================================================================
# Bloom in the world
# ===================================================================


def test_bloom_grows_only_in_the_top_layer_of_the_land(world):
    blooms = ore_cells(world, BLOOM)
    assert blooms
    for cell in blooms:
        x, y, z = centre_of(cell)
        ground = height_at(world, round(2 * x), round(2 * z))
        assert ground - WORLD.bloom_depth <= y < ground


def test_every_ore_cell_is_indexed_and_nothing_else(world):
    found = {CRYSTAL: set(), BLOOM: set()}
    for chunk in CHUNKS:
        for cell in level0_cells_of_chunk(world, chunk):
            material = base_material(world, cell)
            if material in found:
                found[material].add(cell)
    for ore, cells in found.items():
        assert set(ore_cells(world, ore)) == cells


def test_bloom_comes_from_the_seed(world):
    again = generate_world(SMALL)
    assert ore_cells(again, BLOOM) == ore_cells(world, BLOOM)
    other = generate_world(WorldSpec(8, height=24, sea_level=8))
    assert ore_cells(other, BLOOM) != ore_cells(world, BLOOM)


def test_bloom_is_picked_in_one_split(world):
    marks = {}
    root = ore_cells(world, BLOOM)[0]
    assert strike_leaf(world, marks, root) is None
    piece = children_of(root)[0]
    assert (
        piece.level == BREAKING.bloom_level and presence_of(world, marks, piece) == LEAF
    )
    assert strike_leaf(world, marks, piece) == BLOOM


# ===================================================================
# The economy: goods, costs, power
# ===================================================================


def test_covering_spending_and_lacking():
    holder = {CRYSTAL_SHARDS: 30, BLOOM_SHARDS: 4}
    assert is_covered(holder, {CRYSTAL_SHARDS: 30})
    assert not is_covered(holder, {CRYSTAL_SHARDS: 30, BLOOM_SHARDS: 5})
    assert is_covered(holder, {})
    assert not is_covered(holder, {SEGMENT: 1})  # a good it has none of
    assert lacking(holder, {CRYSTAL_SHARDS: 31, BLOOM_SHARDS: 4, CELL: 2}) == {
        CRYSTAL_SHARDS: 1,
        CELL: 2,
    }
    assert lacking(holder, {}) == {}
    spend(holder, {CRYSTAL_SHARDS: 10, BLOOM_SHARDS: 4})
    assert holder == {CRYSTAL_SHARDS: 20, BLOOM_SHARDS: 0}
    assert cargo_of(holder) == 20
    assert set(empty_goods()) == set(GOODS) and not any(empty_goods().values())


def test_levels_cost_more_as_the_tower_rises():
    for levels in range(ECONOMY.tower_goal - 1):
        low, high = level_cost(levels), level_cost(levels + 1)
        assert high[CRYSTAL_SHARDS] > low[CRYSTAL_SHARDS] > 0
        assert high[SEGMENT] >= low[SEGMENT] >= 1
        assert level_power(levels + 1) > level_power(levels) > 0


def test_parts_expand_to_what_must_be_gathered():
    assert expand_parts({}) == {}
    assert expand_parts({CRYSTAL_SHARDS: 3}) == {CRYSTAL_SHARDS: 3}
    segment = ECONOMY.part_recipes[SEGMENT].cost
    assert expand_parts({SEGMENT: 2, CRYSTAL_SHARDS: 1}) == {
        CRYSTAL_SHARDS: 2 * segment[CRYSTAL_SHARDS] + 1,
        BLOOM_SHARDS: 2 * segment[BLOOM_SHARDS],
    }
    for kind, spec in ECONOMY.buildings.items():
        assert set(expand_parts(spec.cost)) <= set(RESOURCES), kind


def test_power_is_added_only_to_capacity():
    holder = {"power": 90}
    assert add_power(holder, 30, 100) == 10 and holder["power"] == 100
    assert add_power(holder, 5, 100) == 0
    assert add_power(holder, -5, 200) == 0 and holder["power"] == 100  # never taken
    assert bot_capacity({"addons": []}) == ECONOMY.bot_capacity
    assert (
        bot_capacity({"addons": [BATTERY]})
        == ECONOMY.bot_capacity + ECONOMY.battery_capacity
    )
    assert bot_capacity({"addons": [DRILL]}) == ECONOMY.bot_capacity


@pytest.mark.parametrize(
    "a, cap_a, b, cap_b, rate, moved",
    [
        (50, 100, 50, 100, 12, 0),  # the same share: nothing moves
        (100, 100, 0, 100, 12, 12),  # at most the rate
        (100, 100, 0, 100, 1000, 50),  # to the same share
        (0, 100, 100, 100, 12, -12),  # the other way
        (60, 60, 0, 240, 100, 48),  # by share of capacity, not amount
        (100, 100, 95, 100, 12, 3),  # an odd total: the receiving end gets the odd one
        (1000, 1000, 0, 5, 12, 5),  # no more than it has room for
        (0, 10, 0, 10, 12, 0),  # both empty
    ],
)
def test_lines_even_out_power_by_share_of_capacity(a, cap_a, b, cap_b, rate, moved):
    ends = {"power": a}, {"power": b}
    assert even_out(ends[0], cap_a, ends[1], cap_b, rate) == moved
    assert ends[0]["power"] + ends[1]["power"] == a + b  # nothing made or lost
    assert 0 <= ends[0]["power"] <= cap_a and 0 <= ends[1]["power"] <= cap_b


def test_evening_out_settles_and_stays_settled():
    rng = random.Random(3)
    for _ in range(500):
        cap_a, cap_b = rng.randint(1, 500), rng.randint(1, 500)
        a, b = {"power": rng.randint(0, cap_a)}, {"power": rng.randint(0, cap_b)}
        for _ in range(200):
            if even_out(a, cap_a, b, cap_b, ECONOMY.line_rate) == 0:
                break
        assert even_out(a, cap_a, b, cap_b, ECONOMY.line_rate) == 0
        assert 0 <= a["power"] <= cap_a and 0 <= b["power"] <= cap_b


# ===================================================================
# The rules: a colony's tower, pulse and bots
# ===================================================================


def test_a_colony_starts_with_a_powered_tower_and_one_full_bot_once(world):
    state = colony(world)
    tower = state["towers"][OWNER]
    assert tower["power"] == ECONOMY.tower_start_power and tower["levels"] == 0
    assert state["bots"][FIRST]["power"] == ECONOMY.bot_capacity
    assert unchanged(world, state, found_effect(OWNER, (2, 9, 2)))
    assert unchanged(world, state, spawn_effect("player-1.9", OWNER, (5.5, 22.5, 5.5)))


def test_a_pulse_generates_trickles_and_counts(world):
    state = colony(world)
    state["towers"][OWNER]["power"] = 0
    state["bots"][FIRST]["power"] = 0
    apply_effect(world, state, pulse_effect(OWNER))
    assert state["towers"][OWNER]["power"] == ECONOMY.tower_generation
    assert state["bots"][FIRST]["power"] == ECONOMY.bot_trickle
    assert pulses_of(state, OWNER) == 1
    state["towers"][OWNER]["power"] = ECONOMY.tower_capacity
    apply_effect(world, state, pulse_effect(OWNER))
    assert state["towers"][OWNER]["power"] == ECONOMY.tower_capacity  # full
    apply_effect(world, state, pulse_effect("nobody"))  # no tower: only counted
    assert pulses_of(state, "nobody") == 1


def test_panels_generate_lines_carry_and_factories_work(world):
    state = colony(world)
    solar = with_building(world, state, SOLAR)
    factory = with_building(world, state, FACTORY)
    state["buildings"][solar]["power"] = ECONOMY.buildings[SOLAR].capacity
    state["lines"] = [sorted([solar, factory])]
    bank(state, **ECONOMY.part_recipes[SEGMENT].cost)
    apply_effect(world, state, order_effect(OWNER, factory, SEGMENT))
    assert state["buildings"][factory]["making"] == SEGMENT
    assert state["towers"][OWNER][CRYSTAL_SHARDS] == 0
    for _ in range(ECONOMY.part_recipes[SEGMENT].pulses):
        apply_effect(world, state, pulse_effect(OWNER))
    assert state["towers"][OWNER][SEGMENT] == 1
    assert state["buildings"][factory]["making"] is None
    assert state["buildings"][factory]["power"] > 0  # fed along the line


def test_a_factory_without_power_waits(world):
    state = colony(world)
    factory = with_building(world, state, FACTORY)
    bank(state, **ECONOMY.part_recipes[CELL].cost)
    apply_effect(world, state, order_effect(OWNER, factory, CELL))
    for _ in range(10):
        apply_effect(world, state, pulse_effect(OWNER))
    assert state["buildings"][factory]["progress"] == 0
    state["buildings"][factory]["power"] = (
        ECONOMY.factory_power * ECONOMY.part_recipes[CELL].pulses
    )
    for _ in range(ECONOMY.part_recipes[CELL].pulses):
        apply_effect(world, state, pulse_effect(OWNER))
    assert state["towers"][OWNER][CELL] == 1


def ready_to_build(world) -> dict:
    state = colony(world)
    bank(state, **ECONOMY.bot_cost)
    return state


def test_a_tower_builds_a_bot_from_its_bank_and_power(world):
    state = ready_to_build(world)
    assert can_build_bot(state, OWNER)
    apply_effect(world, state, build_effect(OWNER, "player-1.1"))
    tower = state["towers"][OWNER]
    assert "player-1.1" in state["bots"]
    assert state["bots"]["player-1.1"]["power"] == ECONOMY.bot_power
    assert tower["power"] == ECONOMY.tower_start_power - ECONOMY.bot_power
    assert not any(tower[r] for r in RESOURCES)
    assert tower["built_at"] == pulses_of(state, OWNER)


def test_a_tower_builds_one_bot_every_bot_every_pulses(world):
    state = ready_to_build(world)
    apply_effect(world, state, build_effect(OWNER, "player-1.1"))
    bank(state, **ECONOMY.bot_cost, power=ECONOMY.tower_capacity)
    for _ in range(ECONOMY.bot_every - 1):
        apply_effect(world, state, pulse_effect(OWNER))
    assert unchanged(world, state, build_effect(OWNER, "player-1.2"))  # too soon
    apply_effect(world, state, pulse_effect(OWNER))
    apply_effect(world, state, build_effect(OWNER, "player-1.2"))
    assert "player-1.2" in state["bots"]


@pytest.mark.parametrize(
    "why, setup, name",
    [
        (
            "poor",
            lambda s: bank(s, crystal=ECONOMY.bot_cost[CRYSTAL_SHARDS] - 1),
            "player-1.1",
        ),
        ("no bloom", lambda s: bank(s, bloom=0), "player-1.1"),
        ("low power", lambda s: bank(s, power=ECONOMY.bot_power - 1), "player-1.1"),
        ("too soon", lambda s: bank(s, built_at=0), "player-1.1"),
        (
            "full",
            lambda s: s["bots"].update(
                {
                    f"player-1.{n}": dict(s["bots"][FIRST], y=99)
                    for n in range(1, ECONOMY.max_bots)
                }
            ),
            "player-1.9",
        ),
        ("taken name", lambda s: None, FIRST),
        ("not its name", lambda s: None, "player-2.1"),
        ("no name", lambda s: None, ""),
    ],
)
def test_a_tower_refuses_a_build(world, why, setup, name):
    state = ready_to_build(world)
    setup(state)
    assert unchanged(world, state, build_effect(OWNER, name)), why


def test_a_buried_tower_has_nowhere_to_build(world):
    state = empty_state()
    apply_effect(world, state, found_effect(OWNER, (16, 2, 16)))  # deep in rock
    tower = bank(state, **ECONOMY.bot_cost)
    assert build_spot(world, state, tower) is None
    assert unchanged(world, state, build_effect(OWNER, "player-1.1"))


def test_moving_and_striking_spend_power(world):
    state = colony(world)
    bot = state["bots"][FIRST]
    x, y, z = bot["x"], bot["y"], bot["z"]
    apply_effect(world, state, move_effect(FIRST, (x, y - 0.25, z), "roam"))  # falling
    assert (
        bot["power"] == ECONOMY.bot_capacity - ECONOMY.move_power
        and bot["y"] == y - 0.25
    )
    bot["power"] = ECONOMY.move_power - 1
    assert unchanged(world, state, move_effect(FIRST, (x, y, z), "roam"))
    cell = ore_cells(world, CRYSTAL)[0]
    beside(state, FIRST, centre_of(cell), dx=0.0)
    bot["power"] = ECONOMY.strike_power - 1
    assert unchanged(world, state, strike_effect(FIRST, cell_key(cell), "mine"))
    bot["power"] = ECONOMY.strike_power
    apply_effect(world, state, strike_effect(FIRST, cell_key(cell), "mine"))
    assert bot["power"] == 0


@pytest.mark.parametrize("addons, each", [([], 1), ([DRILL], ECONOMY.drill_yield)])
@pytest.mark.parametrize("ore, resource", [(CRYSTAL, "crystal"), (BLOOM, "bloom")])
def test_striking_ore_gathers_its_resource(world, ore, resource, addons, each):
    state = colony(world)
    state["bots"][FIRST]["addons"] = addons
    root = ore_cells(world, ore)[0]
    leaf = root
    for _ in range(40):  # down to its finest piece, then gathered
        state["bots"][FIRST].update(zip("xyz", centre_of(leaf)))
        apply_effect(world, state, strike_effect(FIRST, cell_key(leaf), "mine"))
        if state["bots"][FIRST][resource]:
            break
        leaf = next(leaves_of(world, state["cells"], root))
    assert state["bots"][FIRST][resource] == each
    other = next(r for r in RESOURCES if r != resource)
    assert state["bots"][FIRST][other] == 0
    assert state["gathered"][OWNER] == {resource: each, other: 0}


def test_a_blast_gathers_both_resources_and_spends_the_ships_power(world):
    state = empty_state()
    apply_effect(world, state, found_effect(YOU, (26, 9, 6)))
    bloom = ore_cells(world, BLOOM)[0]
    x, y, z = centre_of(bloom)
    apply_effect(world, state, launch_effect(YOU, (x, 22.0, z), 0))
    assert state["ships"][YOU]["power"] == ECONOMY.ship_capacity
    apply_effect(world, state, ["blast", YOU, x, y, z, 1])
    assert state["ships"][YOU]["bloom"] > 0
    assert state["ships"][YOU]["power"] < ECONOMY.ship_capacity
    assert set(state["gathered"][YOU]) == set(RESOURCES)
    state["ships"][YOU]["power"] = 0
    assert unchanged(world, state, ["blast", YOU, x, y - 1, z, 2])


def test_deposits_take_only_shards_to_a_near_tower(world):
    state = colony(world)
    state["bots"][FIRST].update(crystal=5, bloom=3)
    assert unchanged(world, state, deposit_effect(FIRST))  # far off
    beside_tower(state, FIRST)
    apply_effect(world, state, deposit_effect(FIRST))
    tower = state["towers"][OWNER]
    assert (tower[CRYSTAL_SHARDS], tower[BLOOM_SHARDS]) == (5, 3)
    assert cargo_of(state["bots"][FIRST]) == 0


def test_a_level_takes_segments_crystal_and_power(world):
    state = colony(world)
    bank(state, **level_cost(0), power=level_power(0) - 1)
    assert unchanged(world, state, raise_effect(OWNER))
    bank(state, power=level_power(0))
    apply_effect(world, state, raise_effect(OWNER))
    assert state["towers"][OWNER]["levels"] == 1
    assert unchanged(world, state, raise_effect("nobody"))


# ===================================================================
# The rules: buildings, lines, power carried
# ===================================================================


def test_a_bot_erects_a_building_from_the_bank_and_its_power(world):
    state = colony(world)
    cube = building_spot(world, state, OWNER, FACTORY)
    bank(state, **ECONOMY.buildings[FACTORY].cost)
    beside(state, FIRST, cube_centre(cube), dx=1.6)
    apply_effect(world, state, erect_effect(FIRST, FACTORY, "player-1.factory0", cube))
    made = state["buildings"]["player-1.factory0"]
    assert (made["kind"], made["owner"], made["power"]) == (FACTORY, OWNER, 0)
    assert (made["x"], made["y"], made["z"]) == cube and made["making"] is None
    assert (
        state["bots"][FIRST]["power"]
        == ECONOMY.bot_capacity - ECONOMY.buildings[FACTORY].power
    )
    assert not any(state["towers"][OWNER][g] for g in ECONOMY.buildings[FACTORY].cost)
    assert not is_bot_free(world, state, cube_centre(cube))  # solid now
    assert not is_open_spot(world, state, cube, SOLAR)


@pytest.mark.parametrize(
    "why, change",
    [
        ("unknown kind", lambda s, e: e.__setitem__(2, "castle")),
        ("not its colony's id", lambda s, e: e.__setitem__(3, "player-2.solar0")),
        ("taken id", lambda s, e: s["buildings"].update({"player-1.solar0": {}})),
        (
            "too far",
            lambda s, e: s["bots"][FIRST].update(x=s["bots"][FIRST]["x"] + 3),
        ),
        ("poor", lambda s, e: bank(s, cell=0)),
        (
            "low power",
            lambda s, e: s["bots"][FIRST].update(
                power=ECONOMY.buildings[SOLAR].power - 1
            ),
        ),
        ("in the land", lambda s, e: e.__setitem__(5, 2)),
        ("nobody", lambda s, e: e.__setitem__(1, "player-1.7")),
    ],
)
def test_erecting_is_refused(world, why, change):
    state = colony(world)
    cube = building_spot(world, state, OWNER, SOLAR)
    bank(state, **ECONOMY.buildings[SOLAR].cost)
    beside(state, FIRST, cube_centre(cube), dx=1.6)
    effect = erect_effect(FIRST, SOLAR, "player-1.solar0", cube)
    change(state, effect)
    if why == "in the land":
        state["bots"][FIRST]["y"] = 2.5  # beside it still
    assert unchanged(world, state, effect), why


def test_a_panel_needs_open_sky_and_a_factory_does_not(world):
    state = colony(world)
    cube = building_spot(world, state, OWNER, FACTORY)
    with_building(world, state, FACTORY)
    above = (cube[0], cube[1] + 1, cube[2])
    assert not is_open_spot(world, state, cube, SOLAR)  # taken
    beneath = building_spot(world, state, OWNER, SOLAR)
    assert beneath is not None and beneath != cube
    if is_open_spot(world, state, above, FACTORY):  # on the factory's roof
        assert is_open_spot(world, state, above, SOLAR)


def test_a_bot_wires_two_of_its_colonys_holders(world):
    state = colony(world)
    solar = with_building(world, state, SOLAR)
    beside_tower(state, FIRST)
    bank(state, **ECONOMY.line_cost)
    power = state["bots"][FIRST]["power"]
    apply_effect(world, state, wire_effect(FIRST, TOWER, solar))
    assert state["lines"] == [sorted([TOWER, solar])]
    assert state["bots"][FIRST]["power"] == power - ECONOMY.line_power
    assert is_connected(state, solar, OWNER) and is_fed_by_solar(state, TOWER)
    bank(state, **ECONOMY.line_cost)
    assert unchanged(world, state, wire_effect(FIRST, solar, TOWER))  # already joined


@pytest.mark.parametrize(
    "why, ends, setup",
    [
        ("one end", (TOWER, TOWER), None),
        ("a bot end", (TOWER, FIRST), None),
        ("another colony's", (TOWER, "player-2.tower"), None),
        ("nothing there", (TOWER, "player-1.solar9"), None),
        ("poor", (TOWER, "SOLAR"), lambda s: bank(s, crystal=0)),
        (
            "tired",
            (TOWER, "SOLAR"),
            lambda s: s["bots"][FIRST].update(power=ECONOMY.line_power - 1),
        ),
        ("far from both", (TOWER, "SOLAR"), lambda s: s["bots"][FIRST].update(y=99)),
    ],
)
def test_wiring_is_refused(world, why, ends, setup):
    state = colony(world)
    solar = with_building(world, state, SOLAR)
    apply_effect(world, state, found_effect("player-2", (4, 9, 4)))
    beside_tower(state, FIRST)
    bank(state, **ECONOMY.line_cost)
    if setup:
        setup(state)
    a, b = (solar if e == "SOLAR" else e for e in ends)
    assert unchanged(world, state, wire_effect(FIRST, a, b)), why


def test_a_line_reaches_only_so_far(world):
    state = colony(world)
    far = "player-1.solar5"
    state["buildings"][far] = {
        "kind": SOLAR,
        "owner": OWNER,
        "x": 2,
        "y": 9,
        "z": 2,
        "power": 0,
    }
    beside_tower(state, FIRST)
    bank(state, **ECONOMY.line_cost)
    assert unchanged(world, state, wire_effect(FIRST, TOWER, far))


def test_charging_takes_what_was_asked_up_to_room_and_supply(world):
    state = colony(world)
    beside_tower(state, FIRST)
    bot, tower = state["bots"][FIRST], state["towers"][OWNER]
    bot["power"] = 100
    apply_effect(world, state, charge_effect(FIRST, TOWER, 50))
    assert (bot["power"], tower["power"]) == (150, ECONOMY.tower_start_power - 50)
    assert bot["task"] == "charge"
    apply_effect(world, state, charge_effect(FIRST, TOWER, 10**6))
    assert bot["power"] == ECONOMY.bot_capacity  # its room
    bot["power"], tower["power"] = 0, 30
    apply_effect(world, state, charge_effect(FIRST, TOWER, 10**6))
    assert (bot["power"], tower["power"]) == (30, 0)  # the tower's all


@pytest.mark.parametrize(
    "why, effect, setup",
    [
        (
            "far",
            charge_effect(FIRST, TOWER, 50),
            lambda s: s["bots"][FIRST].update(y=99),
        ),
        ("from a bot", charge_effect(FIRST, "player-1.1", 50), None),
        ("from another colony", charge_effect(FIRST, "player-2.tower", 50), None),
        ("a building charging", charge_effect(TOWER, FIRST, 50), None),
        ("not a number", charge_effect(FIRST, TOWER, "50"), None),
        ("nothing asked", charge_effect(FIRST, TOWER, 0), None),
        ("less than nothing", charge_effect(FIRST, TOWER, -50), None),
        ("nobody", charge_effect("player-1.8", TOWER, 50), None),
    ],
)
def test_charging_is_refused(world, why, effect, setup):
    state = colony(world, bots=2)
    apply_effect(world, state, found_effect("player-2", (17, 9, 19)))
    beside_tower(state, FIRST)
    beside_tower(state, "player-1.1")
    state["bots"][FIRST]["power"] = 100
    if setup:
        setup(state)
    assert unchanged(world, state, effect), why


def test_a_ship_docks_from_further_off(world):
    state = colony(world)
    apply_effect(world, state, found_effect(YOU, (4, 9, 4)))
    apply_effect(world, state, launch_effect(YOU, (4.5, 22.5, 4.5), 0))
    x, y, z = tower_centre(state["towers"][YOU])
    state["ships"][YOU].update(x=x + 4, y=y + 2, z=z, power=0)  # beyond a bot's reach
    apply_effect(world, state, charge_effect(YOU, tower_id(YOU), ECONOMY.ship_capacity))
    assert state["ships"][YOU]["power"] == ECONOMY.tower_start_power


def test_a_bot_shares_power_with_its_colony(world):
    state = colony(world, bots=2)
    factory = with_building(world, state, FACTORY)
    giver = state["bots"][FIRST]
    giver["power"] = 300
    apply_effect(world, state, share_effect(FIRST, factory, 100))
    assert state["buildings"][factory]["power"] == 100 and giver["power"] == 200
    assert giver["task"] == "courier"
    beside(state, "player-1.1", (giver["x"], giver["y"], giver["z"]), dx=0.5)
    state["bots"]["player-1.1"]["power"] = ECONOMY.bot_capacity - 10
    apply_effect(world, state, share_effect(FIRST, "player-1.1", 100))
    assert state["bots"]["player-1.1"]["power"] == ECONOMY.bot_capacity  # its room
    assert giver["power"] == 190
    assert unchanged(world, state, share_effect(FIRST, FIRST, 10))  # itself
    assert unchanged(world, state, share_effect(FIRST, "player-2.tower", 10))
    state["bots"]["player-1.1"]["y"] = 99
    state["bots"]["player-1.1"]["power"] = 0
    assert unchanged(world, state, share_effect(FIRST, "player-1.1", 10))  # far


@pytest.mark.parametrize(
    "why, effect, setup",
    [
        ("unknown part", order_effect(OWNER, "F", "laser"), None),
        ("a resource", order_effect(OWNER, "F", CRYSTAL_SHARDS), None),
        ("poor", order_effect(OWNER, "F", SEGMENT), lambda s: bank(s, crystal=0)),
        (
            "busy",
            order_effect(OWNER, "F", SEGMENT),
            lambda s: s["buildings"]["F"].update(making=CELL),
        ),
        ("not a factory", order_effect(OWNER, "S", SEGMENT), None),
        ("not its colony's", order_effect("player-2", "F", SEGMENT), None),
        ("nothing there", order_effect(OWNER, "player-1.factory7", SEGMENT), None),
    ],
)
def test_ordering_is_refused(world, why, effect, setup):
    state = colony(world)
    names = {
        "F": with_building(world, state, FACTORY),
        "S": with_building(world, state, SOLAR),
    }
    apply_effect(world, state, found_effect("player-2", (4, 9, 4)))
    bank(state, crystal=100, bloom=100)
    if setup:
        if why == "busy":
            state["buildings"]["F"] = state["buildings"][names["F"]]
        setup(state)
    effect = [names.get(a, a) if i == 2 else a for i, a in enumerate(effect)]
    assert unchanged(world, state, effect), why


def test_a_tower_fits_add_ons_to_bots_beside_it(world):
    state = colony(world)
    bank(state, battery=1, drill=1)
    assert unchanged(world, state, fit_effect(OWNER, FIRST, BATTERY))  # far
    beside_tower(state, FIRST)
    apply_effect(world, state, fit_effect(OWNER, FIRST, BATTERY))
    apply_effect(world, state, fit_effect(OWNER, FIRST, DRILL))
    assert state["bots"][FIRST]["addons"] == sorted([BATTERY, DRILL])
    assert state["towers"][OWNER][BATTERY] == 0
    bank(state, battery=1)
    assert unchanged(world, state, fit_effect(OWNER, FIRST, BATTERY))  # has one
    assert unchanged(world, state, fit_effect(OWNER, FIRST, SEGMENT))  # not an add-on
    assert unchanged(world, state, fit_effect("player-2", FIRST, BATTERY))


@pytest.mark.parametrize(
    "effect",
    [
        ["erect"],
        ["erect", FIRST, SOLAR, "player-1.solar0", "x", 1, 2],
        ["wire", FIRST, None, TOWER],
        ["wire", FIRST, 5, 6],
        ["charge", FIRST],
        ["charge", None, TOWER, 5],
        ["share", FIRST, TOWER, None],
        ["share", FIRST, [1], 5],
        ["order", OWNER, None, SEGMENT],
        ["order", OWNER, "player-1.factory0", ["segment"]],
        ["fit", OWNER, FIRST, ["battery"]],
        ["fit", OWNER],
        ["raise"],
        ["raise", None],
        ["pulse"],
        ["pulse", OWNER, OWNER],
        ["build", OWNER, None],
        ["move", FIRST, "a", "b", "c", "roam"],
        ["levitate", FIRST],
    ],
    ids=lambda e: " ".join(map(str, e)),
)
def test_malformed_effects_change_nothing(world, effect):
    state = colony(world)
    with_building(world, state, FACTORY, name="player-1.factory0")
    beside_tower(state, FIRST)
    bank(state, crystal=100, bloom=100, battery=1)
    assert unchanged(world, state, effect)


# ===================================================================
# Strategies
# ===================================================================


def test_every_named_strategy_reads():
    for name, text in PLANS.strategies.items():
        strategy = strategy_of_text(name)
        assert strategy.name == name
        assert " ".join(map(str, strategy.steps)) == text
        assert strategy.steps[-1] == Step("tower")
    assert PLANS.default_strategy in PLANS.strategies
    assert set(PLANS.strategy_of) == {YOU, *player_names()}
    assert len(set(PLANS.strategy_of.values())) == len(
        PLANS.strategy_of
    )  # each plays its own


def test_a_strategy_may_be_written_out():
    strategy = strategy_of_text("  bots:4 factory:2 addon:drill tower ")
    assert strategy.steps == (
        Step("bots", 4),
        Step("factory", 2),
        Step("addon", DRILL),
        Step("tower"),
    )


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "tower:2",
        "lines:3",
        "bots tower",
        "bots:0 tower",
        "bots:-1 tower",
        "bots:x tower",
        "factory:1 addon:laser tower",
        "factory:1 addon tower",
        "fly tower",
        "bots:2",
        "solar:1 tower",
        "addon:drill factory:1 tower",
        "tower factory:1",
        "factory:1 tower bots:2",
    ],
)
def test_a_malformed_strategy_is_refused(text):
    with pytest.raises(ValueError):
        strategy_of_text(text)


@pytest.mark.parametrize(
    "text", ["bots:3", "solar:12", "lines", "addon:battery", "tower"]
)
def test_each_step_reads_as_it_writes(text):
    assert str(step_of_text(text)) == text


def test_a_colony_works_through_its_steps_in_order(world):
    state = colony(world)
    assert current_step(state, OWNER, GRID) == Step("bots", 2)
    state["bots"]["player-1.1"] = dict(state["bots"][FIRST], addons=[])
    assert current_step(state, OWNER, GRID) == Step("factory", 1)
    with_building(world, state, FACTORY)
    assert current_step(state, OWNER, GRID) == Step("solar", 2)
    solars = [with_building(world, state, SOLAR) for _ in range(2)]
    assert current_step(state, OWNER, GRID) == Step("lines")
    assert not is_step_done(state, OWNER, Step("lines"))
    factory = "player-1.factory0"
    state["lines"] = sorted([sorted([TOWER, factory]), sorted([factory, solars[0]])])
    assert not is_step_done(state, OWNER, Step("lines"))  # one panel unjoined
    state["lines"] = sorted([*state["lines"], sorted([solars[0], solars[1]])])
    assert is_step_done(state, OWNER, Step("lines"))
    assert current_step(state, OWNER, GRID) == Step("bots", 3)
    state["towers"][OWNER]["levels"] = ECONOMY.tower_goal
    assert is_step_done(state, OWNER, Step("tower"))
    assert current_step(empty_state(), OWNER, GRID) is None  # no colony


def test_bots_gather_what_the_step_lacks_most(world):
    state = colony(world)
    assert set(wanted_resources(state, OWNER, GRID)) == set(
        RESOURCES
    )  # lacks all of both
    bank(state, crystal=ECONOMY.bot_cost[CRYSTAL_SHARDS] - 10)
    assert wanted_resources(state, OWNER, GRID) == [BLOOM_SHARDS, CRYSTAL_SHARDS]
    bank(state, crystal=ECONOMY.bot_cost[CRYSTAL_SHARDS])
    assert wanted_resources(state, OWNER, GRID) == [BLOOM_SHARDS]
    bank(
        state,
        crystal=ECONOMY.bot_cost[CRYSTAL_SHARDS],
        bloom=ECONOMY.bot_cost[CRYSTAL_SHARDS] + 5,
    )  # covered: the scarcer next
    assert wanted_resources(state, OWNER, GRID) == [CRYSTAL_SHARDS, BLOOM_SHARDS]
    assert wanted_resources(empty_state(), OWNER, GRID) == [CRYSTAL_SHARDS]


def test_parts_are_wanted_for_the_step_less_what_is_held_or_being_made(world):
    state = colony(world)
    assert parts_wanted(state, OWNER, Step("solar", 2)) == [CELL]
    assert parts_wanted(state, OWNER, Step("bots", 3)) == []
    assert parts_wanted(state, OWNER, None) == []
    factory = with_building(world, state, FACTORY)
    state["buildings"][factory]["making"] = CELL
    assert parts_wanted(state, OWNER, Step("solar", 2)) == []
    segments = level_cost(0)[SEGMENT] + 1  # one ahead
    assert parts_wanted(state, OWNER, Step("tower")) == [SEGMENT] * segments
    bank(state, segment=segments)
    assert parts_wanted(state, OWNER, Step("tower")) == []
    assert parts_wanted(state, OWNER, Step("addon", DRILL)) == [DRILL]
    state["bots"][FIRST]["addons"] = [DRILL]
    assert parts_wanted(state, OWNER, Step("addon", DRILL)) == []


def test_the_tower_builds_raises_orders_and_fits(world):
    state = ready_to_build(world)
    assert decide_colony_effects(world, state, OWNER, GRID, "player-1.1") == [
        build_effect(OWNER, "player-1.1")
    ]
    tower_first = strategy_of_text("factory:1 tower")
    factory = with_building(world, state, FACTORY)
    bank(
        state,
        segment=level_cost(0)[SEGMENT],
        crystal=100,
        bloom=100,
        power=ECONOMY.tower_capacity,
    )
    bank(state, drill=1)
    beside_tower(state, FIRST)
    effects = decide_colony_effects(world, state, OWNER, tower_first, "player-1.1")
    assert raise_effect(OWNER) in effects
    assert order_effect(OWNER, factory, SEGMENT) in effects
    assert fit_effect(OWNER, FIRST, DRILL) in effects
    assert decide_colony_effects(world, empty_state(), OWNER, GRID, "player-1.1") == []


# ===================================================================
# The brains: jobs and bots
# ===================================================================


def test_buildings_go_on_open_spots_near_enough_to_wire(world):
    state = colony(world)
    for kind in (FACTORY, SOLAR):
        cube = building_spot(world, state, OWNER, kind)
        assert cube is not None and is_open_spot(world, state, cube, kind)
        assert math.dist(cube_centre(cube), tower_centre(state["towers"][OWNER])) < 10
    memory = ColonyMemory()
    first = remembered_spot(world, state, OWNER, SOLAR, memory)
    assert memory.spots[SOLAR] == first
    with_building(world, state, SOLAR)  # takes it
    second = remembered_spot(world, state, OWNER, SOLAR, memory)
    assert second != first and memory.spots[SOLAR] == second
    assert next_building_id(state, OWNER, SOLAR) == "player-1.solar1"
    assert next_building_id(state, OWNER, FACTORY) == "player-1.factory0"


def test_a_line_job_joins_an_unjoined_building_to_the_nearest_joined(world):
    state = colony(world)
    assert line_job(state, OWNER) is None
    solar = with_building(world, state, SOLAR)
    assert line_job(state, OWNER) == Job(WIRE, solar, TOWER)
    state["lines"] = [sorted([TOWER, solar])]
    assert line_job(state, OWNER) is None


def test_jobs_hand_out_one_builder_couriers_and_fits(world):
    state = colony(world, bots=3)
    memory = ColonyMemory()
    factory_first = strategy_of_text("factory:1 tower")
    bank(state, **ECONOMY.buildings[FACTORY].cost)
    jobs = assign_jobs(world, state, OWNER, factory_first, memory)
    assert [j.kind for j in jobs.values()] == [ERECT]
    state["bots"]["player-1.2"]["power"] = 0  # flat: a courier comes
    bank(state, crystal=0, battery=1)
    jobs = assign_jobs(world, state, OWNER, factory_first, memory)
    couriers = [d for d, j in jobs.items() if j == Job(COURIER, "player-1.2")]
    assert len(couriers) == 1 and "player-1.2" not in jobs
    assert [j.kind for d, j in jobs.items() if d not in couriers] == [FIT]
    assert assign_jobs(world, empty_state(), OWNER, GRID, memory) == {}


def test_a_courier_sets_out_loaded_or_with_enough_to_spare(world):
    state = colony(world, bots=2)
    state["buildings"]["player-1.factory0"] = {
        "kind": FACTORY,
        "owner": OWNER,
        "x": 20,
        "y": 8,
        "z": 20,
        "power": 0,
        "making": "cell",
        "progress": 0,
    }
    short = power_short(state, "player-1.factory0")
    assert short == ECONOMY.factory_power * BOTS.factory_short_pulses
    courier, capacity = state["bots"][FIRST], ECONOMY.bot_capacity
    keeps = int(capacity * BOTS.courier_keeps)
    courier["power"] = keeps + short - 1  # short of the factory's need: charge
    assert not is_loaded_for(state, FIRST, "player-1.factory0")
    courier["power"] = keeps + short  # enough to spare: go
    assert is_loaded_for(state, FIRST, "player-1.factory0")
    courier["power"] = int(capacity * BOTS.courier_loaded)  # loaded: go anyway
    state["towers"][OWNER]["power"] = 0
    assert is_loaded_for(state, FIRST, TOWER)
    courier["power"] = keeps + 1  # the tower's short of a lot
    assert not is_loaded_for(state, FIRST, TOWER)
    state["bots"]["player-1.1"]["power"] = BOTS.flat - 3
    assert power_short(state, "player-1.1") == 3
    assert not is_loaded_for(state, FIRST, "player-1.1")  # spares 1 of 3
    courier["power"] = keeps + 3
    assert is_loaded_for(state, FIRST, "player-1.1")
    state["buildings"]["player-1.factory0"]["power"] = 10**4  # not short at all
    assert power_short(state, "player-1.factory0") < 0
    courier["power"] = keeps  # nothing to spare: charge
    assert not is_loaded_for(state, FIRST, "player-1.factory0")


def test_a_tower_keeps_power_for_its_next_bot_or_level(world):
    state = colony(world)
    tower = state["towers"][OWNER]
    assert tower_reserve(tower) == max(ECONOMY.bot_power, level_power(0))
    tower["power"] = tower_reserve(tower) + 5
    assert spare_power(state, TOWER) == 5
    assert power_sources(state, OWNER) == []  # under BOTS.source_min to spare
    tower["power"] = tower_reserve(tower) + BOTS.source_min
    assert power_sources(state, OWNER) == [TOWER]
    assert power_sources(state, OWNER, exclude=TOWER) == []
    solar = with_building(world, state, SOLAR, power=BOTS.source_min)
    assert spare_power(state, solar) == BOTS.source_min  # a panel gives its all
    assert spare_power(state, "player-1.solar9") == 0


def test_a_bot_is_low_when_it_could_not_get_back(world):
    state = colony(world)
    bot = state["bots"][FIRST]
    beside_tower(state, FIRST)
    here = (bot["x"], bot["y"], bot["z"])
    assert not is_low(state, bot, here)
    bot["power"] = power_to_get_back(state, here, OWNER) + ECONOMY.bot_capacity // 5
    assert not is_low(state, bot, here)
    far = (2.5, 22.5, 2.5)
    assert power_to_get_back(state, far, OWNER) > power_to_get_back(state, here, OWNER)
    bot["power"] = power_to_get_back(state, far, OWNER) - 1
    assert is_low(state, bot, far)


def test_a_low_bot_charges_or_waits_at_its_tower(world):
    state = colony(world)
    beside_tower(state, FIRST)
    bot = state["bots"][FIRST]
    bot["power"] = 50
    effect = decide_bot_effect(
        world, state, Paths(), FIRST, GATHERING, [CRYSTAL_SHARDS], 0.0
    )
    assert effect == charge_effect(FIRST, TOWER, spare_power(state, TOWER))
    state["towers"][OWNER]["power"] = tower_reserve(state["towers"][OWNER])
    assert (
        decide_bot_effect(
            world, state, Paths(), FIRST, GATHERING, [CRYSTAL_SHARDS], 0.0
        )
        is None
    )
    bot["power"] = 0
    assert (
        decide_bot_effect(
            world, state, Paths(), FIRST, GATHERING, [CRYSTAL_SHARDS], 0.0
        )
        is None
    )
    assert (
        decide_bot_effect(world, state, Paths(), "player-1.9", GATHERING, [], 0.0)
        is None
    )


# ===================================================================
# Moving
# ===================================================================


# region walking

ROCK_Z = 2
"""A row of SMALL that's solid rock from x 1 to 11, z 1 to 3, heights 2 to 7."""


def carve(world, marks: dict, cubes) -> dict:
    """Digs out unit cubes (the level-0 pieces that hold some of each)."""
    for cube in cubes:
        for cell in cells_of_cube(cube):
            if base_material(world, cell) != AIR:
                marks[cell_key(cell)] = "gone"
    return marks


def carved_state(world, cubes) -> dict:
    state = empty_state()
    carve(world, state["cells"], cubes)
    return state


def test_the_rock_row_is_solid(world):
    survey = Survey()
    for x in range(1, 12):
        for y in range(2, 8):
            assert look_at(world, empty_state(), survey, (x, y, ROCK_Z)) is False


def test_a_bot_needs_a_hole_its_size(world):
    state = carved_state(world, [(4, 4, ROCK_Z)])
    assert is_free(
        world,
        state,
        standing_centre((4, 4, ROCK_Z), MOTION.bot_radius),
        MOTION.bot_radius,
        24,
    )
    narrow = empty_state()
    piece = next(iter(cells_of_cube((4, 4, ROCK_Z))))  # one piece out: too small
    narrow["cells"][cell_key(piece)] = "gone"
    assert not is_free(world, narrow, centre_of(piece), MOTION.bot_radius, 24)
    assert is_free(world, narrow, centre_of(piece), 0.05, 24)  # a speck fits


def test_a_bot_over_nothing_falls_straight_down(world):
    state = empty_state()
    high = (5.5, 22.0, 5.5)
    assert not is_supported(world, state, high, MOTION.bot_radius)
    fallen = landing(world, state, high, MOTION.bot_radius, 24)
    assert fallen == (5.5, 22.0 - MOTION.fall, 5.5)
    assert walk(world, state, high, (0.4, 0.0), MOTION.bot_radius, 24) == fallen
    assert is_walk_legal(
        world, state, high, fallen, MOTION.bot_radius, 24, RULES.bot_move
    )
    for sideways in ((5.9, 22.0, 5.5), (5.9, 21.8, 5.5), (5.5, 22.3, 5.5)):
        assert not is_walk_legal(
            world, state, high, sideways, MOTION.bot_radius, 24, RULES.bot_move
        )


def test_a_falling_bot_lands_on_the_land(world):
    state, here = empty_state(), (20.5, 22.0, 20.5)
    for _ in range(100):
        fallen = landing(world, state, here, MOTION.bot_radius, 24)
        if fallen is None:
            break
        here = fallen
    assert is_supported(world, state, here, MOTION.bot_radius)
    assert solid_leaf_at(
        world, {}, (here[0], here[1] - MOTION.bot_radius - 0.1, here[2])
    )
    land = height_at(world, 41, 41)  # (half units: x 20.5, z 20.5)
    assert land - 1 <= here[1] - MOTION.bot_radius <= land + 1


def test_the_rules_let_bots_walk_but_not_fly(world):
    state = colony(world)
    bot = state["bots"][FIRST]
    bot.update(x=5.5, y=22.0, z=5.5)
    assert unchanged(world, state, move_effect(FIRST, (5.9, 22.0, 5.5), "roam"))
    apply_effect(world, state, move_effect(FIRST, (5.5, 21.625, 5.5), "roam"))
    assert bot["y"] == 21.625


def tunnel(x0: int, x1: int, y: int) -> list:
    return [(x, y, ROCK_Z) for x in range(x0, x1 + 1)]


def walk_on(world, state, here, delta, steps: int):
    for _ in range(steps):
        there = walk(world, state, here, delta, MOTION.bot_radius, 24)
        assert is_walk_legal(
            world, state, here, there, MOTION.bot_radius, 24, RULES.bot_move
        )
        here = there
    return here


def test_a_bot_walks_a_tunnel_to_its_end(world):
    state = carved_state(world, tunnel(3, 8, 4))
    start = standing_centre((3, 4, ROCK_Z), MOTION.bot_radius)
    end = walk_on(world, state, start, (0.4, 0.0), 30)
    assert 8 < end[0] < 9.5 and math.isclose(end[1], start[1], abs_tol=0.6)
    assert walk(world, state, end, (0.4, 0.0), MOTION.bot_radius, 24) == end  # the wall


def test_a_bot_climbs_a_slab_but_not_two(world):
    step = carved_state(
        world, [(3, 4, ROCK_Z), (3, 5, ROCK_Z), (4, 5, ROCK_Z), (5, 5, ROCK_Z)]
    )
    start = standing_centre((3, 4, ROCK_Z), MOTION.bot_radius)
    up = walk_on(world, step, start, (0.4, 0.0), 10)
    assert up[0] > 4 and up[1] > start[1] + MOTION.climb / 2
    wall = carved_state(
        world,
        [
            (3, 4, ROCK_Z),
            (3, 5, ROCK_Z),
            (3, 6, ROCK_Z),
            (4, 6, ROCK_Z),
            (5, 6, ROCK_Z),
        ],
    )
    stuck = walk_on(world, wall, start, (0.4, 0.0), 10)
    assert stuck[0] < 4.2 and stuck[1] < start[1] + MOTION.climb / 2


def test_a_bot_steps_off_an_edge_and_falls(world):
    state = carved_state(world, tunnel(3, 6, 5) + [(6, 4, ROCK_Z), (7, 4, ROCK_Z)])
    start = standing_centre((3, 5, ROCK_Z), MOTION.bot_radius)
    here = start
    for _ in range(30):
        there = walk(world, state, here, (0.4, 0.0), MOTION.bot_radius, 24)
        assert is_walk_legal(
            world, state, here, there, MOTION.bot_radius, 24, RULES.bot_move
        )
        here = there
    assert (
        here[0] > 6 and here[1] < start[1] - MOTION.climb / 2
    )  # down in the lower tunnel
    assert is_supported(world, state, here, MOTION.bot_radius)


# endregion
# region paths


def is_path_walkable(path) -> bool:
    """Each step of a path is a cube across, and at most one up or down
    (falls aside)."""
    return all(
        abs(a[0] - b[0]) + abs(a[2] - b[2]) == 1 and b[1] - a[1] <= 1
        for a, b in zip(path, path[1:])
    )


def test_a_plan_digs_stairs_down_through_rock(world):
    state = carved_state(world, [(2, 7, ROCK_Z)])
    goal = (10.5, 3.5, ROCK_Z + 0.5)
    path = plan_path(world, state, Survey(), (2, 7, ROCK_Z), goal, MOTION.bot_radius)
    assert path[0] == (2, 7, ROCK_Z) and is_path_walkable(path)
    assert (
        math.dist(standing_centre(path[-1], MOTION.bot_radius), goal) <= PATHS.arrived
    )
    drops = [a[1] - b[1] for a, b in zip(path, path[1:])]
    # stairs, a slab a step either way (out onto the plain is cheaper than
    # rock): no shafts in rock
    assert all(d in (-1, 0, 1) for d in drops)
    assert max(c[1] for c in path) <= SMALL.sea_level  # over the plain at most


def test_a_plan_keeps_to_a_tunnel_already_dug(world):
    open_way = tunnel(2, 10, 4)
    state = carved_state(world, open_way)
    path = plan_path(
        world, state, Survey(), (2, 4, ROCK_Z), (10.5, 4.5, 2.5), MOTION.bot_radius
    )
    survey = Survey()
    assert all(look_at(world, state, survey, c) is True for c in path)


def test_a_plan_never_digs_bedrock_or_a_foundation(world):
    state = carved_state(world, [(5, 2, ROCK_Z)])
    survey = Survey()
    path = plan_path(
        world, state, survey, (5, 2, ROCK_Z), (5.5, -3.0, 2.5), MOTION.bot_radius
    )
    assert all(c[1] >= 1 and look_at(world, state, survey, c) is not None for c in path)
    colony_state = colony(world)
    tower = colony_state["towers"][OWNER]
    under = (tower["x"], tower["y"] - 1, tower["z"])
    assert look_at(world, colony_state, survey_of(colony_state), under) is None
    pieces = [c for c in cells_of_cube(under) if base_material(world, c) != AIR]
    assert any(is_foundation(colony_state, c) for c in pieces)


def test_a_survey_forgets_only_what_changed(world):
    state = empty_state()
    survey = Survey()
    plan_path(world, state, survey, (2, 7, ROCK_Z), (9.5, 4.5, 2.5), MOTION.bot_radius)
    known = dict(survey.cubes)
    carve(world, state["cells"], [(6, 5, ROCK_Z)])
    plan_path(world, state, survey, (2, 7, ROCK_Z), (2.5, 7.5, 2.5), MOTION.bot_radius)
    assert (6, 5, ROCK_Z) not in survey.cubes or survey.cubes[(6, 5, ROCK_Z)] is True
    kept = [c for c in known if c in survey.cubes]
    assert len(kept) > len(known) // 2  # the rest it still knows
    fresh = Survey()
    assert all(look_at(world, state, fresh, c) == survey.cubes[c] for c in kept)


def test_being_at_a_cube_allows_an_uneven_floor():
    centre = standing_centre((3, 4, 5), MOTION.bot_radius)
    assert is_at(centre, (3, 4, 5), MOTION.bot_radius)
    assert is_at(
        (centre[0] + 0.5, centre[1] + 0.9, centre[2]), (3, 4, 5), MOTION.bot_radius
    )
    assert not is_at(
        (centre[0] + 0.7, centre[1], centre[2]), (3, 4, 5), MOTION.bot_radius
    )
    assert not is_at(
        (centre[0], centre[1] + 1.2, centre[2]), (3, 4, 5), MOTION.bot_radius
    )
    assert cube_of(centre, MOTION.bot_radius) == (3, 4, 5)


@pytest.mark.performance
def test_planning_is_quick_enough(world, capsys):
    """Performance: plans through rock, from cold."""
    state = carved_state(world, [(2, 7, ROCK_Z)])
    started = time.perf_counter()
    for _ in range(5):
        plan_path(
            world,
            state,
            Survey(),
            (2, 7, ROCK_Z),
            (10.5, 3.5, 2.5),
            MOTION.bot_radius,
        )
    each = (time.perf_counter() - started) / 5
    with capsys.disabled():
        print(f"\n  a cold plan through rock: {each * 1000:.0f} ms")
    assert each < 2.0


# endregion
# region digging


def bot_in(world, cubes, at) -> dict:
    """A colony whose bot stands in a carved cube `at`, with power."""
    state = colony(world)
    carve(world, state["cells"], cubes)
    x, y, z = standing_centre(at, MOTION.bot_radius)
    state["bots"][FIRST].update(x=x, y=y, z=z)
    return state


def run_bot(world, state, wanted, turns: int, paths=None) -> list:
    """The bot's effects, applied, for `turns` turns."""
    paths = paths if paths is not None else Paths()
    done = []
    for _ in range(turns):
        effect = decide_bot_effect(world, state, paths, FIRST, GATHERING, wanted, 90.0)
        if effect is None:
            break
        apply_effect(world, state, effect)
        done.append(effect)
    return done


def test_a_bot_digs_its_way_through_rock(world):
    state = bot_in(world, [(2, 4, ROCK_Z)], (2, 4, ROCK_Z))
    before = set(state["cells"])
    done = run_bot(world, state, [], 120)  # roams east (heading 90), digging
    dug = [e for e in done if e[0] == "strike" and e[-1] == "dig"]
    assert dug and len(set(state["cells"]) - before) >= len(dug) // 2
    bot = state["bots"][FIRST]
    assert bot["x"] > 4  # through the rock
    assert all(math.isclose(bot["z"], ROCK_Z + 0.5, abs_tol=0.6) for _ in [0])


def test_a_bot_reaches_ore_through_rock_and_mines_it(world):
    ore = ore_cells(world, CRYSTAL)[0]
    ox, oy, oz = (math.floor(c) for c in centre_of(ore))
    start = (ox - 3, oy, oz)
    state = bot_in(world, [start], start)
    if not is_free(
        world, state, position_of(state["bots"][FIRST]), MOTION.bot_radius, 24
    ):
        pytest.skip("no room by the ore")
    done = run_bot(world, state, [CRYSTAL_SHARDS], 400)
    assert any(e[0] == "strike" and e[-1] == "mine" for e in done)
    assert state["bots"][FIRST]["crystal"] > 0


def test_a_stuck_bot_goes_wandering_for_a_while():
    memory = ColonyMemory()
    for _ in range(BOTS.stuck_turns - 1):
        note_progress(
            memory, FIRST, (1.0, 2.0, 3.0), ["move", FIRST, 1.0, 2.0, 3.1, "roam"]
        )
    assert not is_wandering(memory, FIRST)
    note_progress(memory, FIRST, (1.0, 2.0, 3.0), None)
    assert is_wandering(memory, FIRST)
    for _ in range(BOTS.wander_turns - 1):
        assert is_wandering(memory, FIRST)
    assert not is_wandering(memory, FIRST)
    note_progress(memory, FIRST, (1.0, 2.0, 3.0), ["strike", FIRST, "T0:1,2,3", "dig"])
    assert FIRST not in memory.recent  # doing something isn't stuck


# endregion


def test_a_slide_climbs_once_so_every_step_is_legal(world):
    """Before, a step blocked on both level axes climbed twice and came
    out longer than the rules allow, so a ship could stall for good."""
    rng = random.Random(5)
    state = empty_state()
    for _ in range(3000):
        here = (rng.uniform(1, 31), rng.uniform(6, 16), rng.uniform(1, 31))
        if not is_free(world, state, here, MOTION.ship_radius, 24):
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
        there = slide(world, state, here, delta, MOTION.ship_radius, 24)
        assert math.dist(here, there) <= 0.4 + MOTION.step_up + 1e-6
        assert math.dist(here, there) <= RULES.ship_move + 1e-6


# ===================================================================
# The log: codec, recipe, frames
# ===================================================================


@pytest.mark.parametrize("task", sorted(TASK_LETTERS))
def test_every_task_round_trips(task):
    effect = ["move", "player-1.2", 1.5, 2.25, 3.0, task]
    assert decode_effect(encode_effect(effect)) == effect


def test_a_build_names_the_tower_and_the_new_bot():
    effect = build_effect(OWNER, "player-1.4")
    assert encode_effect(effect) == b"b player-1 player-1.4"
    assert decode_effect(b"b player-1 player-1.4") == effect
    assert (
        decode_effect(b"b player-1.0 player-1.1 64 128 192") == UNREADABLE
    )  # old rules
    assert (
        decode_effect(b"c player-1.0 player-1.tower") == UNREADABLE
    )  # a charge without power
    with pytest.raises(ValueError):
        encode_effect(["build", "player-1.0", "player-1.1", 1.0, 2.0, 3.0])
    change = Change(7, OWNER, encode_effect(effect))
    assert change_of_line(change_line(change)) == change


def test_the_rules_version_and_strategy_name_their_own_store(tmp_path):
    recipe = Recipe(OWNER, SMALL, False)
    assert recipe.rules == RULES_VERSION and recipe.strategy == PLANS.default_strategy
    older = Recipe(OWNER, SMALL, False, rules=RULES_VERSION - 1)
    other = Recipe(OWNER, SMALL, False, strategy="drills")
    assert len({store_of(tmp_path, r) for r in (recipe, older, other)}) == 3
    data = {"name": OWNER, "spec": vars(SMALL), "flies_ship": False}
    assert recipe_of_json(data).rules == 1  # written before rules had versions
    assert recipe_of_json(data).strategy == PLANS.default_strategy
    open_store(tmp_path / "old", older)
    with pytest.raises(StoreError):
        open_store(tmp_path / "old", recipe)


def test_frames_show_power_buildings_lines_and_each_plan(world):
    session = start_session(SMALL)
    for _ in range(30):
        step_session(session)
    peer = session.peers[OWNER]
    state = peer.ledger.state
    solar = with_building(peer.world, state, SOLAR, power=7)
    state["lines"] = [sorted([TOWER, solar])]
    frame = entity_frame(peer, (0, ""), False)
    own = frame["colonies"][OWNER]
    assert own["strategy"] == PLANS.strategy_of[OWNER] and own["step"]
    assert frame["colonies"][YOU]["strategy"] == ""  # only its own plan
    assert 0 <= own["next_bot"] <= ECONOMY.bot_every
    assert frame["goods"] == list(GOODS) and frame["carry"] == BOTS.carry
    for bot in frame["bots"]:
        assert len(bot) == 10 and len(bot[5]) == len(RESOURCES)
        assert 0 <= bot[7] <= bot[8]
    for tower in frame["towers"]:
        assert len(tower[5]) == len(GOODS) and len(tower[6]) == 3
        assert 0 <= tower[7] <= tower[8] == ECONOMY.tower_capacity
    row = next(b for b in frame["buildings"] if b[0] == solar)
    assert row[1:3] == [SOLAR, OWNER] and row[6:8] == [
        7,
        ECONOMY.buildings[SOLAR].capacity,
    ]
    assert len(frame["lines"]) == 1 and frame["lines"][0][-1] == OWNER


# ===================================================================
# Whole games
# ===================================================================


def play(spec: WorldSpec, ticks: int, watch, every: int = 1):
    session = start_session(spec)
    for tick in range(ticks):
        step_session(session)
        if tick % every == 0:
            watch(session.peers[YOU].ledger.state)
    return session


def check_power(state: dict) -> None:
    """Nothing holds less than nothing, or more than it can."""
    for name in [*state["bots"], *state["ships"], *state["buildings"]]:
        holder = holder_of(state, name)
        assert 0 <= holder.thing["power"] <= holder.capacity, name
    for owner, tower in state["towers"].items():
        assert 0 <= tower["power"] <= ECONOMY.tower_capacity, owner
        assert all(tower[g] >= 0 for g in GOODS), owner


def test_colonies_grow_build_and_keep_their_power_in_bounds():
    most = {name: 0 for name in player_names()}

    def watch(state):
        check_power(state)
        for name in player_names():
            most[name] = max(most[name], len(bots_of(state, name)))

    session = play(SMALL, 1200, watch, every=20)
    state = session.peers[YOU].ledger.state
    assert all(count >= 2 for count in most.values()), most  # each built a bot
    assert all(pulses_of(state, name) > 0 for name in player_names())
    assert any(state["buildings"].values())  # someone got as far as building
    hashes = {p.ledger.hash() for p in session.peers.values()}
    assert len(hashes) <= 2  # the newest changes may still be in flight
    gathered = state["gathered"]
    assert all(gathered[name]["bloom"] > 0 for name in player_names())


@pytest.mark.performance
def test_a_full_size_game_is_won(capsys):
    """Performance: a whole game, at full size, to a winner."""
    started = time.perf_counter()
    winner = []
    tick = [0]

    def watch(state):
        tick[0] += 50
        if state["winner"] and not winner:
            winner.append((state["winner"], tick[0]))

    ticks = 4500  # the salt flat's ore lies further apart than the hills' did
    session = play(WorldSpec(7), ticks, watch, every=50)
    seconds = time.perf_counter() - started
    state = session.peers[YOU].ledger.state
    levels = {o: t["levels"] for o, t in state["towers"].items()}
    with capsys.disabled():
        print(
            f"\n  full game: {winner} levels {levels} after {seconds:.1f}s for {ticks} ticks"
        )
    assert winner and winner[0][0] in {YOU, *player_names()}
    check_power(state)
    assert seconds < 120
