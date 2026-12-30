"""World gen: a world without an edge, made a chunk at a time the same
whatever order, its terrains and caves, where the players start, the far
land's coarse look, and the chunks a page loads."""

from __future__ import annotations

import json
import math
import time

import pytest

from star_seed import world as W
from star_seed.config import RUNTIME, WORLD, ConfigError, use_config_file
from star_seed.honeycomb import TET, Cell, centre_of
from star_seed.motion import is_free
from star_seed.peer import rival_column, start_column, yaw_toward
from star_seed.players import YOU, peer_names, player_names, player_number
from star_seed.render import (
    Sent,
    Surfaces,
    centres_of,
    chunks_near,
    frame_json,
    refresh_far,
    refresh_surfaces,
    refresh_view,
)
from star_seed.session import start_session, step_session
from star_seed.world import (
    AIR,
    BEDROCK,
    CHUNK,
    FAR_STEP,
    LIGHT,
    WorldSpec,
    base_material,
    chunks_around,
    column_height,
    generate_material,
    generate_world,
    height_at,
    level0_cells_of_chunk,
    settle_chunk,
    spawn_columns,
)
from star_seed.world_gen import land_map, map_bounds, world_gen_report

SMALL = WorldSpec(7, height=24, sea_level=8)
SOME = [(0, 0), (-1, 2), (3, -4), (-2, -2)]
"""Chunks on both sides of zero."""
OPTIONS = [("salt_flat", "none"), ("hills", "none"), ("salt_flat", "worms")]


def chunks_for(caves: str) -> list:
    """SOME, or for worms (a chunk of which makes 7 x 7 chunks' features) two."""
    return SOME if caves == "none" else [SOME[0], SOME[2]]


@pytest.fixture(autouse=True)
def defaults_after():
    yield
    use_config_file(None)


def use_options(terrain: str, caves: str) -> None:
    use_config_file(None, {"world": {"terrain": terrain, "caves": caves}})


def materials_of(world, chunk) -> dict:
    return {c: base_material(world, c) for c in level0_cells_of_chunk(world, chunk)}


# region made a chunk at a time


@pytest.mark.parametrize("terrain, caves", OPTIONS)
def test_chunks_come_out_the_same_whatever_order(terrain, caves):
    use_options(terrain, caves)
    forward, backward = generate_world(SMALL), generate_world(SMALL)
    chunks = chunks_for(caves)
    ahead = {c: materials_of(forward, c) for c in chunks}
    behind = {c: materials_of(backward, c) for c in reversed(chunks)}
    assert ahead == behind


@pytest.mark.parametrize("terrain, caves", OPTIONS)
def test_a_chunk_alone_is_as_it_is_among_its_neighbours(terrain, caves):
    use_options(terrain, caves)
    crowded = generate_world(SMALL)
    for chunk in chunks_around((0, 0), 2 if caves == "none" else 1):
        materials_of(crowded, chunk)
    alone = generate_world(SMALL)
    assert materials_of(alone, (0, 0)) == materials_of(crowded, (0, 0))


def reference_materials(spec, chunk) -> dict:
    """A chunk's materials the slow way: every cell generated on its own,
    then settled over every column of the chunk and its margin (no
    shortcut for level land)."""
    world = generate_world(spec)
    cells = level0_cells_of_chunk(world, chunk)
    generated = {c: generate_material(world, c) for c in cells}
    every = lambda w, ch: W.columns_of_chunk(ch, WORLD.settle_passes + 1)  # noqa: E731
    busy, W.busy_columns = W.busy_columns, every
    try:
        settle_chunk(world, chunk)
    finally:
        W.busy_columns = busy
    return {c: world.materials.get(c, generated[c]) for c in cells}


@pytest.mark.parametrize("terrain, caves", OPTIONS)
def test_filling_a_chunk_is_generating_each_cell_and_settling(terrain, caves):
    use_options(terrain, caves)
    for chunk in chunks_for(caves)[: 3 if caves == "none" else 1]:
        assert materials_of(generate_world(SMALL), chunk) == reference_materials(
            SMALL, chunk
        )


def test_nothing_is_solid_over_a_chunks_top():
    world = generate_world(SMALL)
    for chunk in SOME:
        top = W.chunk_top(world, chunk)
        x0, z0 = chunk[0] * CHUNK, chunk[1] * CHUNK
        for y in range(top, SMALL.height):
            assert generate_material(world, Cell(TET, 0, x0 + 3, y, z0 + 5)) == AIR


def test_the_world_goes_on_without_an_edge():
    world = generate_world(SMALL)
    for x, z in ((-5000, 7), (123_456, -98_765), (-1, -1)):
        assert base_material(world, Cell(TET, 0, x, 0, z)) == BEDROCK
        assert base_material(world, Cell(TET, 0, x, SMALL.height - 1, z)) == AIR
        ground = height_at(world, 2 * x + 1, 2 * z + 1)
        assert SMALL.sea_level <= ground <= SMALL.height - WORLD.below_top
        assert base_material(world, Cell(TET, 0, x, ground, z)) in (AIR, LIGHT)
        assert base_material(world, Cell(TET, 0, x, ground - 3, z)) != AIR
    assert base_material(world, Cell(TET, 0, 3, -1, 3)) == AIR  # under the floor
    assert base_material(world, Cell(TET, 0, 3, SMALL.height, 3)) == AIR  # over the top


def test_bodies_are_held_only_by_the_floor_and_the_top():
    world = generate_world(SMALL)
    state = {"cells": {}, "towers": {}, "buildings": {}}
    high = (-40_000.5, SMALL.height - 1.0, 77_000.5)
    assert is_free(world, state, high, 0.42, SMALL.height)
    assert not is_free(world, state, high, 0.42, SMALL.height - 1.2)  # over the top
    assert not is_free(
        world, state, (5.5, 0.2, 5.5), 0.42, SMALL.height
    )  # under the floor


def test_the_same_seed_makes_the_same_far_land_and_another_seed_another():
    one, two = WorldSpec(7), WorldSpec(8)
    samples = [
        column_height(one, x, z)
        for x in range(-300, 300, 7)
        for z in range(-300, 300, 11)
    ]
    assert samples == [
        column_height(one, x, z)
        for x in range(-300, 300, 7)
        for z in range(-300, 300, 11)
    ]
    assert samples != [
        column_height(two, x, z)
        for x in range(-300, 300, 7)
        for z in range(-300, 300, 11)
    ]


# endregion
# region terrain and holes


def test_the_salt_flat_is_mostly_a_level_plain_with_things_rising_from_it():
    spec = WorldSpec(7)
    heights = [
        column_height(spec, x, z)
        for x in range(-400, 400, 3)
        for z in range(-400, 400, 3)
    ]
    plain = sum(h == spec.sea_level for h in heights) / len(heights)
    assert 0.6 < plain < 0.97
    assert max(heights) >= spec.sea_level + 8  # mountains
    assert min(heights) == spec.sea_level
    assert max(heights) <= spec.height - WORLD.below_top


def test_mesas_are_flat_topped_and_stay_in_their_squares():
    spec = WorldSpec(3)
    cell = WORLD.salt_flat.mesa_cell
    found = 0
    for i in range(-6, 6):
        for j in range(-6, 6):
            mesa = W.mesa_of_square(spec, i, j)
            if mesa is None:
                continue
            found += 1
            mx, mz, radius, top = mesa
            assert W.mesa_height(spec, mx, mz) == top
            assert W.mesa_height(spec, mx + radius * 0.7, mz) == top
            for edge in ((i * cell, mz), (mx, j * cell), ((i + 1) * cell - 1e-9, mz)):
                assert W.mesa_height(spec, *edge) == -math.inf
    assert found > 20


def test_hills_are_the_old_rolling_land():
    use_options("hills", "none")
    spec = WorldSpec(7)
    heights = [
        column_height(spec, x, z)
        for x in range(-200, 200, 3)
        for z in range(-200, 200, 3)
    ]
    assert sum(h == spec.sea_level for h in heights) / len(heights) < 0.6


def air_under_the_ground(world, chunks) -> tuple[int, int]:
    """(carved by caves, dropped by settling): the air under the land."""
    carved = dropped = 0
    for chunk in chunks:
        for cell in level0_cells_of_chunk(world, chunk):
            x, y, z = centre_of(cell)
            if 1 < y < height_at(world, round(2 * x), round(2 * z)):
                if base_material(world, cell) == AIR:
                    if W.is_carved(world, cell):
                        carved += 1
                    else:
                        dropped += 1
    return carved, dropped


def test_without_caves_the_land_has_next_to_no_holes():
    chunks = chunks_around((0, 0), 1)
    carved, dropped = air_under_the_ground(generate_world(SMALL), chunks)
    assert carved == 0 and dropped < 10  # settling drops a loose piece or so
    assert air_under_the_ground(generate_world(WorldSpec(7)), chunks) == (0, 0)
    use_options("hills", "none")
    carved, dropped = air_under_the_ground(generate_world(SMALL), chunks)
    assert carved == 0 and dropped < 40


def test_worms_still_dig_caves_when_asked():
    use_options("salt_flat", "worms")
    carved, _ = air_under_the_ground(generate_world(SMALL), chunks_around((0, 0), 1))
    assert carved > 1000


def test_caves_reach_as_far_as_worms_go():
    assert W.feature_reach() == 1
    use_options("salt_flat", "worms")
    assert W.feature_reach() == math.ceil(W.worm_reach() / CHUNK) >= 3


# endregion
# region players and their starts


def test_you_are_one_of_the_players():
    assert peer_names() == (YOU, "player-1", "player-2")
    use_config_file(None, {"plans": {"players": 1}})
    assert peer_names() == (YOU,) and player_names() == ()
    with pytest.raises(ConfigError, match="players is at least 1"):
        use_config_file(None, {"plans": {"players": 0}})


@pytest.mark.parametrize(
    "name, number",
    [
        ("you", 0),
        ("player-1", 1),
        ("player-12", 12),
        ("player-0", None),
        ("player-", None),
        ("player-x", None),
        ("player--1", None),
        ("bob", None),
        ("", None),
    ],
)
def test_each_player_has_a_number_in_the_order_starts_are_picked(name, number):
    assert player_number(name) == number


def test_starts_are_from_the_seed_and_apart():
    world = generate_world(WorldSpec(7))
    starts = spawn_columns(world, 8)
    assert starts == spawn_columns(generate_world(WorldSpec(7)), 8)
    assert starts != spawn_columns(generate_world(WorldSpec(8)), 8)
    least = WORLD.spawn.min_distance
    assert all(
        math.dist(a, b) >= least for i, a in enumerate(starts) for b in starts[i + 1 :]
    )


def test_a_players_start_does_not_depend_on_how_many_follow():
    few = spawn_columns(generate_world(WorldSpec(5)), 2)
    many = spawn_columns(generate_world(WorldSpec(5)), 9)
    assert many[:2] == few
    assert start_column(generate_world(WorldSpec(5)), "player-1") == few[1]


def test_starts_are_on_level_land_when_they_can_be():
    spec = WorldSpec(7)
    for start in spawn_columns(generate_world(spec), 6):
        assert W.is_level_land(spec, start, WORLD.spawn.flat_within)


def test_starts_settle_for_any_land_when_none_is_level():
    use_config_file(None, {"world": {"terrain": "hills", "sea_level": 2}})
    world = generate_world(WorldSpec(7))
    starts = spawn_columns(world, 4)
    assert len(set(starts)) == 4


def test_starts_too_far_apart_to_fit_are_refused():
    use_config_file(None, {"world": {"spawn": {"min_distance": 1e9, "tries": 2}}})
    world = generate_world(WorldSpec(7))
    assert spawn_columns(world, 1)  # the first has nothing to keep from
    with pytest.raises(ValueError, match="world.spawn is too tight"):
        spawn_columns(world, 2)


def test_a_peer_not_a_player_starts_somewhere_of_its_own():
    world = generate_world(WorldSpec(7))
    assert start_column(world, "visitor") == start_column(world, "visitor")
    assert start_column(world, "visitor") != start_column(world, "guest")


def test_each_ship_faces_a_rival():
    world = generate_world(WorldSpec(7))
    you, first = spawn_columns(world, 2)
    assert rival_column(world, YOU) == first and rival_column(world, "player-2") == you
    assert yaw_toward((0, 0, 0), (0, -10)) == 0
    assert yaw_toward((0, 0, 0), (10, 0)) == 90
    assert yaw_toward((0, 0, 0), (-1, 10)) == 180


def test_a_lone_player_plays():
    use_config_file(None, {"plans": {"players": 1}})
    session = start_session(SMALL)
    assert list(session.peers) == [YOU]
    for _ in range(30):
        step_session(session)
    state = session.peers[YOU].ledger.state
    assert list(state["towers"]) == [YOU] and state["ships"]


def test_every_colony_starts_on_the_land_at_its_start():
    session = start_session(SMALL)
    state = session.peers[YOU].ledger.state
    world = session.world
    for name in peer_names():
        tower = state["towers"][name]
        column = start_column(world, name)
        assert (
            math.dist((tower["x"], tower["z"]), column) <= RUNTIME.load_radius * CHUNK
        )
        assert tower["y"] == height_at(world, 2 * tower["x"] + 1, 2 * tower["z"] + 1)


# endregion
# region the far land and loading


def test_far_samples_are_coarse_and_meet_their_neighbours():
    spec = WorldSpec(7)
    n = CHUNK // FAR_STEP + 1
    here, east, south = (W.far_samples(spec, c) for c in ((2, -3), (3, -3), (2, -2)))
    assert len(here) == n * n and all(isinstance(h, int) for h in here)
    assert [here[(n - 1) * n + j] for j in range(n)] == [east[j] for j in range(n)]
    assert [here[i * n + n - 1] for i in range(n)] == [south[i * n] for i in range(n)]


def test_chunks_load_nearest_first_round_every_centre():
    near = chunks_near([(0.0, 0.0), (100.0, 100.0)], 1)
    assert near[:2] == [(0, 0), (6, 6)]
    assert set(near) == set(chunks_around((0, 0), 1)) | set(chunks_around((6, 6), 1))
    assert len(near) == len(set(near))
    assert chunks_near([], 3) == []


def test_a_few_chunks_load_a_frame_and_the_rest_wait():
    surfaces = Surfaces(generate_world(SMALL))
    wanted = chunks_near([(8.0, 8.0)], 1)
    assert refresh_surfaces(surfaces, {}, wanted, budget=2) == set(wanted[:2])
    assert refresh_surfaces(surfaces, {}, wanted, budget=2) == set(wanted[2:4])
    assert surfaces.loaded == set(wanted[:4])
    assert refresh_surfaces(surfaces, {}, [], budget=2) == set()


def test_a_chunk_loaded_after_its_digging_shows_it():
    world = generate_world(SMALL)
    marks = {}
    from star_seed.fractal import blast_sphere, carved_of_root, surface_of_root

    blast_sphere(world, marks, (40.0, 3.5, 40.0), 2.6)  # deep: under the visible floor
    surfaces = Surfaces(world)
    refresh_surfaces(surfaces, marks, [(2, 2)], budget=1)
    shown = json.loads(surfaces.carved[(2, 2)])
    full = [
        piece
        for root in level0_cells_of_chunk(world, (2, 2))
        for piece in carved_of_root(world, marks, root)
    ]
    assert shown and sorted(
        tuple(shown[i : i + 4]) for i in range(0, len(shown), 4)
    ) == sorted(full)
    cells = json.loads(surfaces.cells[(2, 2)])
    whole = [
        p
        for r in level0_cells_of_chunk(world, (2, 2))
        for p in surface_of_root(world, marks, r)
    ]
    assert sorted(tuple(cells[i : i + 4]) for i in range(0, len(cells), 4)) == sorted(
        whole
    )


def test_far_chunks_are_sent_once_and_not_when_loaded():
    surfaces = Surfaces(generate_world(SMALL))
    refresh_surfaces(surfaces, {}, [(0, 0)], budget=1)
    refresh_far(surfaces, chunks_around((0, 0), 2), budget=100)
    assert (0, 0) not in surfaces.far and len(surfaces.far) == 24
    sent = Sent()
    first = json.loads(frame_json(surfaces, sent, "{}"))
    assert len(first["far"]) == 24 and "0,0" in first["chunks"]
    assert all(len(v) == (CHUNK // FAR_STEP + 1) ** 2 for v in first["far"].values())
    assert json.loads(frame_json(surfaces, sent, "{}"))["far"] == {}
    refresh_surfaces(surfaces, {}, [(1, 1)], budget=1)
    assert (1, 1) not in surfaces.far


def test_a_view_loads_round_what_there_is_and_the_camera():
    use_config_file(
        None, {"runtime": {"load_radius": 0, "far_radius": 1, "loads_per_frame": 50}}
    )
    session = start_session(SMALL)
    state = session.peers[YOU].ledger.state
    centres = [(500.0, -500.0)] + centres_of(state)
    surfaces = Surfaces(session.world)
    refresh_view(surfaces, state["cells"], centres)
    homes = {W.chunk_of_column(*c) for c in centres}
    assert surfaces.loaded == homes
    assert len(surfaces.far) == 9 * len(homes) - len(homes)


def test_the_frame_tells_the_page_the_worlds_shape():
    from star_seed.peer import make_peer, start_peer
    from star_seed.render import entity_frame

    peer = make_peer(YOU, generate_world(SMALL), flies_ship=True)
    start_peer(peer)
    frame = entity_frame(peer, (0, ""), False)
    assert (frame["height"], frame["sea"], frame["chunk"], frame["far_step"]) == (
        24,
        8,
        CHUNK,
        FAR_STEP,
    )
    assert "size" not in frame


# endregion
# region world gen's look


def test_the_map_marks_each_start_and_fits_its_width():
    spec = WorldSpec(7)
    starts = spawn_columns(generate_world(spec), 3)
    rows = land_map(spec, starts, 160, 50)
    assert all(len(row) <= 50 for row in rows)
    assert all(mark in "".join(rows) for mark in "012")
    x0, z0, x1, z1 = map_bounds(starts, 10)  # too small for the starts: widened
    assert all(x0 <= x < x1 and z0 <= z < z1 for x, z in starts)


def test_world_gen_reports_the_options_in_use():
    use_options("hills", "worms")
    report = world_gen_report(3, span=60, width=30)
    assert "terrain   hills" in report and "caves     worms" in report
    assert "worms     {" in report and '"continent_scale"' in report


# endregion
# region performance


@pytest.mark.performance
def test_how_long_a_chunk_takes_to_make_and_load():
    world = generate_world(WorldSpec(7))
    chunks = chunks_around((0, 0), 3)
    start = time.perf_counter()
    for chunk in chunks:
        W.fill_chunk(world, chunk) if chunk not in world.filled else None
    made = (time.perf_counter() - start) / len(chunks)
    surfaces = Surfaces(generate_world(WorldSpec(7)))
    start = time.perf_counter()
    refresh_surfaces(surfaces, {}, chunks, budget=len(chunks))
    loaded = (time.perf_counter() - start) / len(chunks)
    start = time.perf_counter()
    refresh_far(surfaces, chunks_around((0, 0), 14), budget=10**4)
    far = (time.perf_counter() - start) / len(surfaces.far)
    print(
        f"\n  a chunk is made in {made * 1000:.0f} ms, loaded (made and drawn) in "
        f"{loaded * 1000:.0f} ms; a far chunk sampled in {far * 1000:.2f} ms"
    )
    assert made < 0.2 and loaded < 0.4 and far < 0.01


@pytest.mark.performance
def test_how_long_the_starts_take_to_pick():
    start = time.perf_counter()
    spawn_columns(generate_world(WorldSpec(11)), 16)
    took = time.perf_counter() - start
    print(f"\n  16 starts picked in {took * 1000:.1f} ms")
    assert took < 1.0


# endregion
