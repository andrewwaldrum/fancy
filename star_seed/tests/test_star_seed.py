"""star_seed: the honeycomb, the world, breaking it, and keeping peers in sync."""

from __future__ import annotations

import json
import math
import random
import threading
import urllib.request

import pytest

from star_seed.controls import find_ray_hit, ship_effects
from star_seed.economy import (
    CRYSTAL_SHARDS,
    SEGMENT,
    level_cost,
    level_power,
)
from star_seed.effects import (
    charge_effect,
    deposit_effect,
    bots_of,
    empty_state,
    found_effect,
    launch_effect,
    raise_effect,
    spawn_effect,
    strike_effect,
)
from star_seed.fractal import (
    EMPTY,
    LEAF,
    MAX_LEVEL,
    SPLIT,
    blast_sphere,
    carved_of_root,
    cell_at,
    circumradius_of,
    exposed_faces_of,
    is_solid,
    leaves_of,
    level0_cell_at,
    presence_of,
    solid_leaf_at,
    strike_leaf,
    surface_of_chunk,
)
from star_seed.honeycomb import (
    HALVES,
    INV,
    KINDS,
    OCT,
    PYR,
    TET,
    oct_piece,
    pyramid,
    cell_key,
    cell_of_key,
    centre_of,
    children_of,
    corners_of,
    face_neighbours_of,
    octa,
    parent_of,
    root_of,
    tet,
    volume_of,
)
from star_seed.motion import is_free, slide
from star_seed.net import Remote, batch_since, certified_clock, pull_from
from star_seed.noise import hash_ints, hash_unit
from star_seed.peer import make_peer, queue_input, start_column, start_peer, step_peer
from star_seed.process import PeerGame, PeerServer
from star_seed.render import (
    Sent,
    Surfaces,
    entity_frame,
    frame_json,
    refresh_surfaces,
)
from star_seed.session import (
    player_names,
    YOU,
    certified_hash,
    local_fetch,
    start_session,
    step_session,
)
from star_seed.store import (
    Recipe,
    StoreError,
    journal_to,
    lock_store,
    open_store,
    read_changes,
    read_recipe,
    replay_stores,
    store_of,
    stores_by_world,
)
from star_seed.world import (
    SETTLED,
    erode,
    height_at,
    is_carved,
    band_cells,
    columns_of_chunk,
    index_chunk,
    AIR,
    BEDROCK,
    BLOOM,
    CRYSTAL,
    STONE,
    WorldSpec,
    level0_cells_of_chunk,
    base_material,
    generate_world,
)
from star_seed.config import BREAKING, CONTROLS, ECONOMY, MOTION

SMALL = WorldSpec(7, height=24, sea_level=8)
CHUNKS = [(0, 0), (0, 1), (1, 0), (1, 1)]
"""The chunks the tests below look at (the world goes on past them)."""


def stock_tower(state, owner, levels):
    """Fills a tower's bank and power with what `levels` more levels take."""
    tower = state["towers"][owner]
    start = tower["levels"]
    for level in range(start, start + levels):
        for good, amount in level_cost(level).items():
            tower[good] += amount
    tower["power"] = 10**6


@pytest.fixture(scope="module")
def world():
    return generate_world(SMALL)


def crystal_cell(world):
    """Some cell of crystal, from the ore index (its chunks indexed first)."""
    for chunk in CHUNKS:
        index_chunk(world, chunk)
    return next(iter(world.ore_buckets[CRYSTAL].values()))[0]


def solid_cell(world, level=0):
    """Some solid level-0 cell (or its first descendant at `level`)."""
    for x in range(32):
        cell = tet(0, (x, 2, x))
        if base_material(world, cell) != AIR:
            while cell.level < level:
                cell = children_of(cell)[0]
            return cell
    raise AssertionError("no solid cell")


# ===================================================================
# The honeycomb
# ===================================================================

SAMPLE_CELLS = [
    tet(0, (1, 2, 3)),
    pyramid(0, (1, 0, 0), PYR),
    pyramid(0, (1, 0, 0), INV),
    octa(1, (1, 1, 1)),
]
SAMPLE_CELLS += [child for cell in SAMPLE_CELLS for child in children_of(cell)]
CHILD_COUNTS = {TET: 5, OCT: 14, PYR: 9, INV: 9}
CORNER_COUNTS = {TET: 4, OCT: 6, PYR: 5, INV: 5}


@pytest.mark.parametrize("cell", SAMPLE_CELLS, ids=cell_key)
def test_children_fill_their_parent(cell):
    children = children_of(cell)
    assert math.isclose(sum(volume_of(c) for c in children), volume_of(cell))
    assert all(parent_of(child) == cell for child in children)
    assert len(children) == CHILD_COUNTS[cell.kind]


@pytest.mark.parametrize("cell", SAMPLE_CELLS, ids=cell_key)
def test_cells_are_regular(cell):
    """Every corner the same distance from the middle (a pyramid's: its
    octahedron's), and every edge a cube's face diagonal."""
    scale = 1 / (1 << cell.level)
    corners = [tuple(c * scale for c in p) for p in corners_of(cell)]
    assert len(corners) == CORNER_COUNTS[cell.kind]
    centre = centre_of(cell)
    if cell.kind in HALVES:
        centre = tuple(c * scale for c in cell.point)
        assert centre_of(cell)[1] == centre[1] + 0.25 * scale * (
            1 if cell.kind == PYR else -1
        )
    radii = {round(math.dist(centre, c), 9) for c in corners}
    assert len(radii) == 1
    edges = {round(math.dist(a, b), 9) for a in corners for b in corners if a != b}
    shortest = math.sqrt(2) * scale  # every edge, a face diagonal of a cube
    assert min(edges) == round(shortest, 9)


@pytest.mark.parametrize("cell", SAMPLE_CELLS, ids=cell_key)
def test_keys_round_trip_and_neighbours_are_mutual(cell):
    assert cell_of_key(cell_key(cell)) == cell
    for neighbour in face_neighbours_of(cell):
        assert neighbour.kind != cell.kind
        assert cell in face_neighbours_of(neighbour)


def test_octahedra_sit_on_odd_points_and_halve_on_level_planes():
    for bad in ((0, 0, 0), (1, 0, 0), (1, 2, 0)):  # even; level-0 planes
        with pytest.raises(ValueError):
            octa(0, bad)
    with pytest.raises(ValueError):
        octa(1, (1, 2, 0))  # y 2 at level 1 is a level-0 plane
    assert octa(1, (2, 1, 0)).kind == OCT
    for bad, kind in (((0, 0, 0), PYR), ((2, 1, 0), INV), ((1, 0, 0), OCT)):
        with pytest.raises(ValueError):
            pyramid(1 if bad == (2, 1, 0) else 0, bad, kind)
    assert oct_piece(0, (1, 0, 0), upper=True) == pyramid(0, (1, 0, 0), PYR)
    assert oct_piece(1, (2, 1, 0), upper=True) == octa(1, (2, 1, 0))
    deep = children_of(children_of(pyramid(0, (1, 0, 0), INV))[3])[2]
    assert root_of(deep).kind == INV


def test_no_cell_crosses_a_level_plane():
    """Space is slabs one unit high: every cell, at every level, lies
    between two whole-number heights."""
    cells = list(SAMPLE_CELLS)
    for _ in range(2):
        cells += [child for cell in cells for child in children_of(cell)]
    for cell in cells:
        scale = 1 / (1 << cell.level)
        heights = [p[1] * scale for p in corners_of(cell)]
        assert math.floor(min(heights)) >= max(heights) - 1, cell


def test_every_point_is_in_one_cell_at_every_level():
    rng = random.Random(4)
    for _ in range(2000):
        point = tuple(rng.uniform(-3, 3) for _ in range(3))
        for level in range(1, 4):
            cell = cell_at(point, level)
            assert parent_of(cell) == cell_at(point, level - 1)
            assert math.dist(centre_of(cell), point) <= circumradius_of(cell) + 1e-9
            if cell.kind in HALVES:  # inside the pyramid, not just near it
                q = [c * (1 << level) - o for c, o in zip(point, cell.point)]
                up = q[1] * (1 if cell.kind == PYR else -1)
                assert 0 <= up <= 1 and abs(q[0]) + abs(q[2]) <= 1 - up + 1e-9


@pytest.mark.parametrize(
    "point", [(4.3, 5.7, 6.1), (3.05, 2.5, 2.9), (5.5, 5.4, 5.6), (1.9, 0.2, 7.77)]
)
def test_each_level_finds_the_cell_inside_the_coarser_one(point):
    for level in range(1, MAX_LEVEL + 1):
        assert parent_of(cell_at(point, level)) == cell_at(point, level - 1)


def test_points_find_the_cell_they_are_in():
    for cell in (
        tet(0, (4, 5, 6)),
        pyramid(0, (3, 2, 2), PYR),
        pyramid(0, (5, 4, 4), INV),
    ):
        assert level0_cell_at(centre_of(cell)) == cell
    assert cell_at(centre_of(octa(1, (5, 5, 5))), 1) == octa(1, (5, 5, 5))


# ===================================================================
# The world
# ===================================================================


def test_noise_is_fixed_by_its_inputs():
    assert hash_ints(7, 1, 2) == hash_ints(7, 1, 2)
    assert hash_ints(7, 1, 2) != hash_ints(7, 2, 1)
    values = [hash_unit(7, 17, i) for i in range(2000)]
    assert all(0 <= v < 1 for v in values)
    assert 0.45 < sum(values) / len(values) < 0.55


def test_the_same_spec_makes_the_same_world(world):
    again = generate_world(SMALL)
    assert again.carved_cubes == world.carved_cubes
    assert again.crystal_cubes == world.crystal_cubes
    cells = [tet(0, (x, y, x)) for x in range(32) for y in range(24)]
    assert [base_material(again, c) for c in cells] == [
        base_material(world, c) for c in cells
    ]
    other = generate_world(WorldSpec(8, height=24, sea_level=8))
    assert other.crystal_cubes != world.crystal_cubes


def test_the_world_has_land_sky_and_crystal(world):
    assert base_material(world, tet(0, (5, 0, 5))) != AIR  # bedrock
    assert base_material(world, tet(0, (5, 23, 5))) == AIR  # sky
    crystal = crystal_cell(world)
    assert base_material(world, crystal) == CRYSTAL


def test_the_land_is_whole_heights_never_below_the_plain(world):
    heights = [
        height_at(world, x2, z2) for x2 in range(-64, 64) for z2 in range(-64, 64)
    ]
    assert all(isinstance(h, int) and h >= SMALL.sea_level for h in heights)
    assert SMALL.sea_level in heights  # the salt flat
    assert height_at(world, -5, 10**6) >= SMALL.sea_level  # no edge: land goes on


def test_erosion_fills_pits_first_and_wears_spikes():
    flat = [[10] * 9 for _ in range(9)]
    pit = [row[:] for row in flat]
    pit[4][4] = 7
    spike = [row[:] for row in flat]
    spike[4][4] = 14
    assert erode(pit, 9, 0)[4][4] == 8
    assert erode(spike, 9, 0)[4][4] == 13
    assert erode(pit, 9, 1) is None  # not a cell's column: left as it is
    assert erode(flat, 9, 0) is None  # nothing changes, pass after pass
    low = [[9] * 9 for _ in range(9)]
    low[4][4] = 10
    assert erode(low, 9, 0)[4][4] == 9
    assert erode(low, 10, 0) is None  # never under the floor


def test_level_ground_is_the_tops_of_inverted_pyramids(world):
    """Where the land is level, all that shows of it is squares, facing up."""
    level = SMALL.sea_level
    found = 0
    for chunk in CHUNKS:
        for code, x, y, z in surface_of_chunk(world, {}, chunk):
            kind = KINDS[code & 3]
            columns = [
                (2 * x + dx, 2 * z + dz)
                for dx in (-2, -1, 0, 1, 2)
                for dz in (-2, -1, 0, 1, 2)
            ]
            if (
                kind != INV
                or y != level
                or any(height_at(world, *c) != level for c in columns)
            ):
                continue
            cell = pyramid(0, (x, y, z), INV)
            if any(is_carved(world, n) for n in face_neighbours_of(cell)):
                continue
            assert code >> 7 == 1 << 4, cell  # only its square
            found += 1
    assert found > 10


def test_settling_leaves_no_loose_pieces_at_the_top(world):
    loose = [
        cell
        for chunk in CHUNKS
        for cell in band_cells(world, columns_of_chunk(chunk))
        if base_material(world, cell) in SETTLED
        and sum(base_material(world, n) != AIR for n in face_neighbours_of(cell)) == 0
    ]
    assert loose == []


def test_peers_start_apart(world):
    columns = [start_column(world, name) for name in (YOU, *player_names())]
    assert len(set(columns)) == 3
    assert min(math.dist(a, b) for a in columns for b in columns if a != b) >= 36


# ===================================================================
# Breaking things
# ===================================================================


def test_crystal_splits_until_the_last_level_then_is_gathered(world):
    marks = {}
    cell = crystal_cell(world)
    assert presence_of(world, marks, cell) == LEAF
    while cell.level < MAX_LEVEL:
        assert strike_leaf(world, marks, cell) is None
        assert presence_of(world, marks, cell) == SPLIT
        cell = children_of(cell)[0]
        assert presence_of(world, marks, cell) == LEAF
    assert strike_leaf(world, marks, cell) == CRYSTAL
    assert presence_of(world, marks, cell) == EMPTY
    assert strike_leaf(world, marks, cell) is None  # nothing left to strike


def test_rock_and_soil_come_away_whole(world):
    marks = {}
    root = solid_cell(world)
    assert (
        base_material(world, root) not in (CRYSTAL, BLOOM) and BREAKING.rock_level == 0
    )
    assert strike_leaf(world, marks, root) == base_material(world, root)
    assert presence_of(world, marks, root) == EMPTY
    assert marks == {cell_key(root): "gone"}


def test_bedrock_never_breaks(world):
    marks = {}
    floor = level0_cell_at((5.3, 0.4, 5.6))
    assert base_material(world, floor) == BEDROCK
    assert strike_leaf(world, marks, floor) is None
    blast_sphere(world, marks, (5.3, 0.4, 5.6), 2.0)
    assert presence_of(world, marks, floor) == LEAF


def test_leaves_keep_the_volume_that_is_left(world):
    marks = {}
    root = crystal_cell(world)
    strike_leaf(world, marks, root)
    first = children_of(root)[0]
    strike_leaf(world, marks, first)
    gathered = children_of(first)[0]
    strike_leaf(world, marks, gathered)
    volume = sum(volume_of(c) for c in leaves_of(world, marks, root))
    assert math.isclose(volume, volume_of(root) - volume_of(gathered))


def test_solid_pieces_are_found_at_any_level(world):
    marks = {}
    assert solid_leaf_at(world, marks, (5.5, 22.5, 5.5)) is None  # sky
    assert solid_leaf_at(world, marks, (5.3, 0.4, 5.6)).level == 0  # bedrock
    root = crystal_cell(world)
    strike_leaf(world, marks, root)
    inside = centre_of(children_of(root)[0])
    assert solid_leaf_at(world, marks, inside) == children_of(root)[0]


def test_a_blast_empties_its_middle_and_breaks_its_edge(world):
    marks = {}
    centre = (16.0, 3.0, 16.0)
    taken = blast_sphere(world, marks, centre, 2.6)
    assert taken[STONE] > 0  # what it took, by material
    assert presence_of(world, marks, level0_cell_at(centre)) == EMPTY
    assert "split" in marks.values()
    for key, mark in marks.items():
        if mark == "gone":
            assert math.dist(centre_of(cell_of_key(key)), centre) < 2.6 + 1


# ===================================================================
# The log
# ===================================================================


def make_two_peers(world):
    you = make_peer(YOU, world, flies_ship=True)
    player = make_peer("player-1", world, flies_ship=False)
    start_peer(you)
    start_peer(player)
    return you, player


def test_a_ledger_reads_what_replaying_the_log_makes(world):
    you, player = make_two_peers(world)
    for _ in range(40):
        step_peer(you)
        step_peer(player)
    you.ledger.merge(player.ledger.arrivals)
    player.ledger.merge(you.ledger.arrivals)
    assert you.ledger.rollbacks or player.ledger.rollbacks  # late arrivals
    assert you.ledger.state == you.ledger.log.value
    assert player.ledger.state == player.ledger.log.value
    assert you.ledger.hash() == player.ledger.hash()


def test_effects_that_no_longer_apply_do_nothing(world):
    ledger = make_peer("player-1", world, flies_ship=False).ledger
    ledger.write(strike_effect("nobody.0", "T0:0,0,0", "mine"))
    ledger.write(spawn_effect("player-1.0", "player-1", (3.5, 0.5, 3.5)))  # in bedrock
    ledger.write(deposit_effect("nobody"))
    assert ledger.state == empty_state()


def test_cursor_sync_catches_up_and_restarts_with_a_new_epoch(world):
    you, player = make_two_peers(world)
    for _ in range(20):
        step_peer(player)
    remote = Remote("player-1", local_fetch(player))
    assert certified_clock(you.ledger, [remote]) == 0  # not heard from yet
    assert pull_from(you.ledger, remote) == player.ledger.change_count()
    assert pull_from(you.ledger, remote) == 0
    assert remote.cursor == player.ledger.change_count()
    assert certified_clock(you.ledger, [remote]) == min(
        you.ledger.latest_clock(), player.ledger.latest_clock()
    )
    restarted = Remote(
        "player-1",
        lambda cursor, marked=(): batch_since(player.ledger, "new", cursor, marked),
    )
    restarted.cursor = 999
    pull_from(you.ledger, restarted)
    assert restarted.epoch == "new" and restarted.cursor == player.ledger.change_count()


def test_peers_agree_at_every_certified_point():
    session = start_session(SMALL)
    for _ in range(120):
        step_session(session)
    certified = {name: certified_hash(session, name) for name in session.peers}
    point = min(p for p, _ in certified.values())
    assert point > 0
    hashes = {p.ledger.hash_at_clock(point) for p in session.peers.values()}
    assert len(hashes) == 1
    state = session.peers[YOU].ledger.state
    assert bots_of(state, "player-1") and YOU in state["ships"]


# ===================================================================
# Moving, and the goal
# ===================================================================


def test_ships_slide_along_what_they_bump(world):
    state = empty_state()
    above = (8.5, 20.0, 8.5)
    assert is_free(world, state, above, MOTION.ship_radius, 24)
    assert not is_free(world, state, (8.5, 0.5, 8.5), MOTION.ship_radius, 24)
    fallen = above
    for _ in range(80):  # down until the land stops it
        fallen = slide(world, state, fallen, (0.1, -0.4, 0.0), MOTION.ship_radius, 24)
    assert fallen[0] > above[0]  # still sliding across
    under = fallen[1] - MOTION.ship_radius - 0.4  # within a step's fall of it
    assert solid_leaf_at(world, {}, (fallen[0], under, fallen[2]))
    assert is_free(world, state, fallen, MOTION.ship_radius, 24)


def test_a_tower_rises_a_level_at_a_time_from_its_bank_and_power(world):
    ledger = make_peer("player-1", world, flies_ship=False).ledger
    ledger.write(found_effect("player-1", (10, 12, 10)))
    state = ledger.state
    assert not is_free(
        world, state, (10.5, 12.5, 10.5), MOTION.bot_radius, 24
    )  # its column
    ledger.write(raise_effect("player-1"))  # nothing in the bank
    assert ledger.state["towers"]["player-1"]["levels"] == 0
    stock_tower(ledger.state, "player-1", 1)
    tower = ledger.state["towers"]["player-1"]
    tower["power"] = level_power(0)
    ledger.write(raise_effect("player-1"))
    tower = ledger.state["towers"]["player-1"]
    assert (tower["levels"], tower[SEGMENT], tower[CRYSTAL_SHARDS], tower["power"]) == (
        1,
        0,
        0,
        0,
    )


def test_the_first_tower_to_the_goal_wins(world):
    ledger = make_peer("player-1", world, flies_ship=False).ledger
    for owner, x in (("player-1", 4), ("player-2", 20)):
        ledger.write(found_effect(owner, (x, 18, 10)))
    for owner in ("player-2", "player-1"):
        stock_tower(ledger.state, owner, ECONOMY.tower_goal + 1)
        for _ in range(ECONOMY.tower_goal + 1):  # one too many: it stops at the goal
            ledger.write(raise_effect(owner))
    assert ledger.state["towers"]["player-1"]["levels"] == ECONOMY.tower_goal
    assert ledger.state["winner"] == "player-2"


# ===================================================================
# Stores
# ===================================================================


def test_stores_replay_to_one_state_in_any_order(tmp_path, world):
    you, player = make_two_peers(world)
    stores = [tmp_path / "you", tmp_path / "player-1"]
    for store, peer in zip(stores, (you, player)):
        open_store(store, Recipe(peer.name, SMALL, peer.flies_ship))
        journal = journal_to(store)
        for change in peer.ledger.arrivals:
            journal(change)
        peer.ledger.journal = journal
    for _ in range(30):
        step_peer(you)
        step_peer(player)
    you.ledger.merge(player.ledger.arrivals)
    assert len(read_changes(stores[0])) == you.ledger.change_count()
    _, forward = replay_stores(stores)
    _, backward = replay_stores(stores[::-1])
    assert forward.hash() == backward.hash() == you.ledger.hash()


def test_a_store_keeps_to_its_peer(tmp_path):
    recipe = Recipe("player-1", SMALL, False)
    open_store(tmp_path, recipe)
    open_store(tmp_path, recipe)
    assert read_recipe(tmp_path) == recipe
    for other in [
        Recipe("player-2", SMALL, False),
        Recipe("player-1", WorldSpec(8), False),
        Recipe("player-1", SMALL, True),
    ]:
        with pytest.raises(StoreError):
            open_store(tmp_path, other)


def test_each_recipe_has_its_own_store_path(tmp_path):
    recipes = [
        Recipe(name, WorldSpec(seed), ship)
        for name in ["you", "player-1"]
        for seed in [7, 8]
        for ship in [False, True]
    ]
    paths = {store_of(tmp_path, r) for r in recipes}
    assert len(paths) == len(recipes)
    assert store_of(tmp_path, recipes[0]) == store_of(tmp_path, recipes[0])
    assert all(p.parent == tmp_path for p in paths)


def test_a_store_is_held_by_one_process_at_a_time(tmp_path):
    held = lock_store(tmp_path)
    with pytest.raises(StoreError):
        lock_store(tmp_path)
    held.close()
    lock_store(tmp_path).close()


def test_replay_groups_stores_by_world(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    open_store(a, Recipe("you", SMALL, True))
    open_store(b, Recipe("you", WorldSpec(8), True))
    assert stores_by_world([a, b]) == {SMALL: [a], WorldSpec(8): [b]}
    with pytest.raises(StoreError):
        stores_by_world([tmp_path / "nothing"])


# ===================================================================
# Controls, frames, and a peer over HTTP
# ===================================================================


def test_ship_inputs_become_effects(world):
    ledger = make_peer(YOU, world, flies_ship=True).ledger
    ledger.write(launch_effect(YOU, (16.5, 20.5, 16.5), 90))
    state = ledger.state
    moved = ship_effects(world, state, YOU, {"move": 1, "yaw": 80}, 5)
    kind, _, x, y, z, yaw = moved[0]
    assert kind == "fly" and yaw == 80 and y == 20.5
    assert math.isclose(
        math.dist((x, z), (16.5, 16.5)), CONTROLS.ship_speed, abs_tol=0.02
    )
    assert x > 16.5  # mostly toward +x, its heading
    _, _, x, y, z, yaw = ship_effects(world, state, YOU, {"strafe": 1}, 5)[0]
    assert yaw == 90 and z > 16.5 and math.isclose(x, 16.5, abs_tol=0.02)  # right of +x
    _, _, x, y, z, _ = ship_effects(world, state, YOU, {"climb": 1}, 5)[0]
    assert y > 20.5 and (x, z) == (16.5, 16.5)
    turned = ship_effects(world, state, YOU, {"yaw": -90}, 5)
    assert turned[0][-1] == 270  # whole degrees, 0 to 359
    for bad in ({"yaw": "east"}, {"yaw": float("nan")}, {"yaw": True}, {}):
        assert ship_effects(world, state, YOU, bad, 5) == []  # nothing asked
    down = ship_effects(world, state, YOU, {"blast": [16.5, 20.5, 16.5, 0, -1, 0]}, 5)
    assert down and down[0][0] == "blast"
    assert (
        ship_effects(world, state, YOU, {"blast": [16.5, 20.5, 16.5, 1, 0, 0]}, 5) == []
    )
    assert ship_effects(world, state, YOU, {"dock": True}, 5) == [
        deposit_effect(YOU),
        charge_effect(YOU, YOU + ".tower", ECONOMY.ship_capacity),
    ]
    assert ship_effects(world, state, "nobody", {"move": 1}, 5) == []


def test_rays_stop_at_the_first_solid_piece(world):
    state = empty_state()
    hit = find_ray_hit(world, state, (8.5, 22.0, 8.5), (0, -1, 0))
    assert hit is not None
    assert solid_leaf_at(world, {}, hit) is not None or hit[1] <= world.spec.sea_level
    assert solid_leaf_at(world, {}, (hit[0], hit[1] + 0.2, hit[2])) is None


def test_inputs_wait_for_the_tick(world):
    peer = make_peer(YOU, world, flies_ship=True)
    start_peer(peer)
    before = dict(peer.ledger.state["ships"][YOU])
    queue_input(peer, {"yaw": before["yaw"] + 30})
    assert peer.ledger.state["ships"][YOU] == before
    step_peer(peer)
    assert peer.ledger.state["ships"][YOU]["yaw"] == (before["yaw"] + 30) % 360


def test_surfaces_are_sent_once_and_again_when_they_change(world):
    surfaces = Surfaces(world)
    assert refresh_surfaces(surfaces, {}, CHUNKS, budget=9) == set(CHUNKS)
    sent = Sent()
    first = json.loads(frame_json(surfaces, sent, '{"tick":1}'))
    assert first["tick"] == 1
    assert set(first["chunks"]) == {f"{x},{z}" for x, z in CHUNKS}
    assert all(len(cells) % 4 == 0 and cells for cells in first["chunks"].values())
    assert set(first["carved"]) == set(first["chunks"])  # nothing carved yet
    assert all(cells == [] for cells in first["carved"].values())
    again = json.loads(frame_json(surfaces, sent, "{}"))
    assert again == {"chunks": {}, "carved": {}, "far": {}}
    marks = {}
    blast_sphere(world, marks, (5.0, 4.0, 5.0), 2.6)
    assert refresh_surfaces(surfaces, marks, CHUNKS) == {(0, 0)}
    changed = json.loads(frame_json(surfaces, sent, "{}"))
    assert set(changed["chunks"]) == set(changed["carved"]) == {"0,0"}
    assert changed["carved"]["0,0"]


def test_incremental_surfaces_match_a_full_recompute(world):
    surfaces = Surfaces(world)
    marks = {}
    refresh_surfaces(surfaces, marks, CHUNKS, budget=9)
    for centre in ((15.5, 5.0, 15.0), (8.0, 6.0, 20.0), (16.2, 4.0, 17.0)):
        blast_sphere(world, marks, centre, 2.6)
        refresh_surfaces(surfaces, marks, CHUNKS)
    for chunk in CHUNKS:
        flat = json.loads(surfaces.cells[chunk])
        shown = sorted(tuple(flat[i : i + 4]) for i in range(0, len(flat), 4))
        assert shown == sorted(surface_of_chunk(world, marks, chunk))


def test_carved_surfaces_are_the_changes_from_the_seed(world):
    """What's carved is exactly what the marks took that was solid in the
    seed: never natural air; and a face shows where it meets what isn't
    carved, so a dug hollow is one closed shape."""
    marks = {}
    root = solid_cell(world)
    assert carved_of_root(world, marks, root) == []
    strike_leaf(world, marks, root)
    [(code, *point)] = carved_of_root(world, marks, root)
    assert tuple(point) == root.point and KINDS[code & 3] == root.kind
    assert (code >> 4) & 7 == base_material(world, root)
    assert code >> 7 == (1 << len(face_neighbours_of(root))) - 1  # alone: all faces
    beside = next(n for n in face_neighbours_of(root) if is_solid(world, marks, n))
    strike_leaf(world, marks, beside)
    [(code, *_)] = carved_of_root(world, marks, root)
    shared = face_neighbours_of(root).index(beside)
    assert not code >> 7 & (1 << shared)  # the face between two carved pieces goes
    sky = level0_cell_at((5.5, 22.5, 5.5))
    assert carved_of_root(world, {cell_key(sky): "gone"}, sky) == []
    crystal = crystal_cell(world)
    strike_leaf(world, marks, crystal)
    gathered = children_of(crystal)[0]
    while presence_of(world, marks, gathered) != EMPTY:
        strike_leaf(world, marks, gathered)
        if presence_of(world, marks, gathered) == SPLIT:
            gathered = children_of(gathered)[0]
    pieces = carved_of_root(world, marks, crystal)
    assert [(c >> 2) & 3 for c, *_ in pieces] == [gathered.level]


def test_incremental_carving_matches_a_full_recompute(world):
    surfaces = Surfaces(world)
    marks = {}
    refresh_surfaces(surfaces, marks, CHUNKS, budget=9)
    for centre in ((15.5, 5.0, 15.0), (16.2, 4.0, 17.0)):
        blast_sphere(world, marks, centre, 2.6)
        refresh_surfaces(surfaces, marks, CHUNKS)
    for chunk in CHUNKS:
        flat = json.loads(surfaces.carved[chunk])
        shown = sorted(tuple(flat[i : i + 4]) for i in range(0, len(flat), 4))
        full = [
            cell
            for root in level0_cells_of_chunk(world, chunk)
            for cell in carved_of_root(world, marks, root)
        ]
        assert shown == sorted(full)


def test_surface_cells_carry_their_exposed_faces(world):
    marks = {}
    blast_sphere(world, marks, (8.0, 6.0, 8.0), 2.6)
    kinds = set()
    for code, x, y, z in surface_of_chunk(world, marks, (0, 0)):
        kind = KINDS[code & 3]
        kinds.add(kind)
        cell = cell_of_key(f"{kind}{(code >> 2) & 3}:{x},{y},{z}")
        assert code >> 7 == exposed_faces_of(world, marks, cell) != 0
        assert (code >> 4) & 7 == base_material(world, cell)
    assert kinds == set(KINDS)  # the blast broke pyramids into octahedra too


def test_a_peer_serves_its_changes_and_frames_over_http(world, tmp_path):
    peer = make_peer("player-1", world, flies_ship=False)
    start_peer(peer)
    game = PeerGame(peer, [], [], tmp_path)
    server = PeerServer(("127.0.0.1", 0), game)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{url}/sync?since=0", timeout=5) as reply:
            batch = json.load(reply)
        assert batch["epoch"] == game.epoch
        assert len(batch["changes"]) == peer.ledger.change_count() == batch["next"]
        with urllib.request.urlopen(
            f"{url}/sync?since=0&marked=400,800", timeout=5
        ) as reply:
            assert json.load(reply)["next"] == batch["next"]
        for bad in ("since=x", "since=0&marked=4,x"):
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(f"{url}/sync?{bad}", timeout=5)
            assert error.value.code == 400
        game.take_input({"isolate": True})
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"{url}/sync?since=0", timeout=5)
        frame = entity_frame(peer, game.certified, game.isolated)
        assert frame["isolated"] and frame["colonies"]["player-1"]["bots"] == 1
        assert (
            frame["towers"][0][:1] == ["player-1"]
            and frame["goal"] == ECONOMY.tower_goal
        )
    finally:
        server.shutdown()
        server.server_close()
