"""The native geometry (native/, through native.py) against the Python:
the same answers to the last bit, on many points, worlds and games, and
how much quicker."""

from __future__ import annotations

import contextlib
import math
import random
import time

import pytest

from star_seed import native
from star_seed.effects import empty_state
from star_seed.fractal import (
    cell_at,
    mark_cell,
    presence_of,
    python_solid_leaf_at,
    remove_cell,
    solid_leaf_at,
    split_cell,
)
from star_seed.honeycomb import cell_key, children_of
from star_seed.motion import (
    climb,
    drop,
    is_free,
    is_supported,
    landing,
    lifts,
    walk,
)
from star_seed.paths import cube_solids
from star_seed.session import start_session, step_session
from star_seed.world import WorldSpec, generate_world

pytestmark = pytest.mark.skipif(
    native.LIB is None, reason="the native library isn't built (scripts/build_native)"
)

SMALL = WorldSpec(7, height=24, sea_level=8)
CODES = ("EMPTY", "LEAF", "INSIDE", "SPLIT")


@contextlib.contextmanager
def python_only():
    """Everything in Python while it's open."""
    kept, native.LIB = native.LIB, None
    try:
        yield
    finally:
        native.LIB = kept


def both(ask):
    """`ask()` natively, then in Python."""
    found = ask()
    with python_only():
        return found, ask()


@pytest.fixture(scope="module")
def played():
    """A small world after a while of play: carved, split and dug."""
    session = start_session(SMALL)
    for _ in range(500):
        step_session(session)
    return session.world, session.peers["you"].ledger.state


SPAN = 24
"""Columns either side of the origin the points are over: across chunk
borders, on both sides of zero (the world has no edge)."""
FAR = (10_007.0, -20_011.0)
"""A place far out, where chunks are made fresh."""


def points_about(rng: random.Random, spec: WorldSpec, count: int) -> list:
    """Points over the world and under and over it, with many on the
    lattice's planes and corners (where rounding would show), and some far
    out."""
    points = []
    for i in range(count):
        if i % 3 == 0:  # on eighths: faces, edges and corners of pieces
            p = (
                rng.randrange(-8 * SPAN, 8 * SPAN) / 8,
                rng.randrange(-16, 8 * spec.height + 16) / 8,
                rng.randrange(-8 * SPAN, 8 * SPAN) / 8,
            )
        else:
            p = (
                rng.uniform(-SPAN, SPAN),
                rng.uniform(-1, spec.height + 2),
                rng.uniform(-SPAN, SPAN),
            )
        if i % 50 == 1:
            p = (FAR[0] + p[0] / 4, p[1], FAR[1] + p[2] / 4)
        points.append(p)
    return points


# region cells


def test_cell_at_agrees_on_every_level_and_awkward_points():
    rng = random.Random(1)
    awkward = [
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 1.0),
        (0.5, 0.5, 0.5),
        (-0.5, -1.25, 3.75),
        (1e-12, 1 - 1e-12, 0.5),
        (-1e-12, 2.0, -3.0),
        (31.999999999, 23.5, 0.0),
        (1 / 3, 2 / 3, 1 / 7),
    ]
    points = awkward + [
        tuple(rng.randrange(-64, 64) / 8 for _ in range(3)) for _ in range(3000)
    ]
    points += [tuple(rng.uniform(-40, 40) for _ in range(3)) for _ in range(3000)]
    for point in points:
        for level in range(3):
            assert native.cell_at(point, level) == cell_at(point, level), (point, level)


def test_a_fresh_world_agrees_everywhere():
    world = generate_world(SMALL)
    marks: dict = {}
    for point in points_about(random.Random(2), SMALL, 4000):
        assert (
            both(lambda: solid_leaf_at(world, marks, point))
            == (python_solid_leaf_at(world, marks, point),) * 2
        )


def test_a_played_world_agrees_everywhere(played):
    world, state = played
    marks = state["cells"]
    assert len(marks) > 50
    for point in points_about(random.Random(3), SMALL, 6000):
        native_leaf = solid_leaf_at(world, marks, point)
        assert native_leaf == python_solid_leaf_at(world, marks, point), point


def test_presences_agree_on_every_marked_piece_and_its_children(played):
    world, state = played
    marks = state["cells"]
    from star_seed.honeycomb import cell_of_key

    for key in list(marks)[:400]:
        cell = cell_of_key(key)
        for piece in (cell, *(children_of(cell) if cell.level < 2 else ())):
            code = native.presence_code(world, marks, piece)
            assert CODES[code].lower() == presence_of(world, marks, piece), piece


def test_cube_samples_agree(played):
    from star_seed.config import PATHS

    world, state = played
    rng = random.Random(4)
    for _ in range(1500):
        cube = (rng.randrange(-1, 33), rng.randrange(-1, 25), rng.randrange(-1, 33))
        found, expected = both(lambda: cube_solids(world, state["cells"], cube))
        assert found == expected, cube
    assert native.cube_solids(world, {}, (0, 0, 0), PATHS.samples) is not None


# endregion
# region the mirror


def test_the_mirror_hears_of_each_mark():
    world = generate_world(SMALL)
    state = empty_state()
    marks = state["cells"]
    point = next(
        p
        for p in points_about(random.Random(5), SMALL, 500)
        if solid_leaf_at(world, marks, p)
    )
    piece = solid_leaf_at(world, marks, point)
    split_cell(marks, piece)
    assert solid_leaf_at(world, marks, point) == python_solid_leaf_at(
        world, marks, point
    )
    assert solid_leaf_at(world, marks, point).level == piece.level + 1
    child = solid_leaf_at(world, marks, point)
    remove_cell(marks, child)
    assert solid_leaf_at(world, marks, point) is None
    assert python_solid_leaf_at(world, marks, point) is None


def test_a_mark_changed_in_place_is_heard():
    """split -> gone keeps the dict's size: mark_cell tells the mirror."""
    world = generate_world(SMALL)
    marks: dict = {}
    point = next(
        p
        for p in points_about(random.Random(6), SMALL, 500)
        if solid_leaf_at(world, marks, p)
    )
    piece = solid_leaf_at(world, marks, point)
    split_cell(marks, piece)
    assert solid_leaf_at(world, marks, point) is not None
    mark_cell(marks, piece, "gone")
    assert solid_leaf_at(world, marks, point) is None


def test_a_dict_changed_behind_its_back_is_mirrored_afresh():
    world = generate_world(SMALL)
    marks: dict = {}
    point = next(
        p
        for p in points_about(random.Random(7), SMALL, 500)
        if solid_leaf_at(world, marks, p)
    )
    piece = solid_leaf_at(world, marks, point)
    marks[cell_key(piece)] = "gone"  # not through mark_cell: its size changed
    assert solid_leaf_at(world, marks, point) is None


def test_copies_get_their_own_mirrors():
    world = generate_world(SMALL)
    marks: dict = {}
    point = next(
        p
        for p in points_about(random.Random(8), SMALL, 500)
        if solid_leaf_at(world, marks, p)
    )
    piece = solid_leaf_at(world, marks, point)
    copy = dict(marks)
    remove_cell(copy, piece)
    assert solid_leaf_at(world, copy, point) is None
    assert solid_leaf_at(world, marks, point) == piece


def test_old_mirrors_are_let_go():
    world = generate_world(SMALL)
    many = [{} for _ in range(native.MIRRORS_KEPT * 2)]
    for marks in many:
        solid_leaf_at(world, marks, (5.5, 5.5, 5.5))
    assert len(native.MIRRORS) <= native.MIRRORS_KEPT


def test_marks_it_cant_read_are_refused():
    world = generate_world(SMALL)
    with pytest.raises(ValueError, match="can't read"):
        solid_leaf_at(world, {"T0:1,2,3": "melted"}, (1.5, 2.5, 3.5))
    with pytest.raises(ValueError, match="can't read"):
        solid_leaf_at(world, {"not a key": "gone"}, (1.5, 2.5, 3.5))


def test_an_empty_world_is_air_and_beyond_it_too():
    world = generate_world(SMALL)
    for point in [
        (-50.0, 5.0, 5.0),
        (5.0, 500.0, 5.0),
        (5.0, -0.5, 5.0),
        (1e6, 1e6, 1e6),
    ]:
        assert (
            both(lambda: solid_leaf_at(world, {}, point))
            == (python_solid_leaf_at(world, {}, point),) * 2
        )


# endregion
# region bodies


def bodies(world, rng: random.Random, count: int) -> list:
    spec = world.spec
    return [
        (
            (
                rng.uniform(-SPAN, SPAN),
                rng.uniform(0.3, spec.height),
                rng.uniform(-SPAN, SPAN),
            ),
            rng.choice([0.42, 0.45, 0.3, 0.05]),
        )
        for _ in range(count)
    ]


def test_room_and_footing_agree(played):
    world, state = played
    for point, radius in bodies(world, random.Random(9), 3000):
        for top in (world.spec.height + 12, math.inf, point[1]):
            assert (
                both(lambda: is_free(world, state, point, radius, top))
                == (is_free(world, state, point, radius, top),) * 2
            )
        found, expected = both(lambda: is_supported(world, state, point, radius))
        assert found == expected, point


def test_falls_and_drops_agree(played):
    world, state = played
    top = world.spec.height + 12
    for point, radius in bodies(world, random.Random(10), 1500):
        for depth in (0.5, 1.0, 0.01, 7.0):
            found, expected = both(
                lambda: drop(world, state, point, radius, top, depth)
            )
            assert found == expected, (point, depth)
        found, expected = both(lambda: landing(world, state, point, radius, top))
        assert found == expected, point


def test_climbs_agree(played):
    world, state = played
    top = world.spec.height + 12
    rng = random.Random(11)
    for point, radius in bodies(world, rng, 1500):
        moved = (
            point[0] + rng.uniform(-0.6, 0.6),
            point[1],
            point[2] + rng.uniform(-0.6, 0.6),
        )
        found, expected = both(lambda: climb(world, state, point, moved, radius, top))
        assert found == expected, (point, moved)


def test_walks_agree(played):
    world, state = played
    top = world.spec.height + 12
    rng = random.Random(12)
    deltas = [
        (0.4, 0.0),
        (0.0, -0.4),
        (0.3, 0.3),
        (-0.25, 0.1),
        (0.0, 0.0),
        (0.4, -0.4),
    ]
    for point, radius in bodies(world, rng, 1500):
        for delta in deltas:
            found, expected = both(
                lambda: walk(world, state, point, delta, radius, top)
            )
            assert found == expected, (point, delta)


def test_walks_follow_the_motion_config(played, tmp_path):
    from star_seed.config import use_config_file

    world, state = played
    (tmp_path / "c.json").write_text('{"motion": {"climb": 0.5, "fall": 0.25}}')
    use_config_file(tmp_path / "c.json")
    try:
        assert lifts() == (0.125, 0.25, 0.375, 0.5)
        top = world.spec.height + 12
        for point, radius in bodies(world, random.Random(13), 600):
            found, expected = both(
                lambda: walk(world, state, point, (0.4, 0.1), radius, top)
            )
            assert found == expected, point
    finally:
        use_config_file(None)


# endregion
# region whole games


def test_a_game_plays_out_the_same_natively_and_in_python():
    """The integration test: three peers for 400 ticks, every effect's
    physics native, then all in Python: the same game, hash for hash."""

    def play() -> list:
        native.forget_mirrors()
        session = start_session(SMALL)
        hashes = []
        for tick in range(400):
            step_session(session)
            if tick % 50 == 49:
                hashes.append({n: p.ledger.hash() for n, p in session.peers.items()})
        return hashes

    natively = play()
    with python_only():
        in_python = play()
    assert natively == in_python


# endregion
# region performance


@pytest.mark.performance
def test_native_is_quicker():
    world = generate_world(SMALL)
    session = start_session(SMALL)
    for _ in range(200):
        step_session(session)
    state = session.peers["you"].ledger.state
    points = points_about(random.Random(14), SMALL, 20000)

    def time_leaves() -> float:
        start = time.perf_counter()
        for p in points:
            solid_leaf_at(world, state["cells"], p)
        return time.perf_counter() - start

    def time_walks() -> float:
        top = world.spec.height + 12
        start = time.perf_counter()
        for p, r in bodies(world, random.Random(15), 2000):
            walk(world, state, p, (0.4, 0.1), r, top)
        return time.perf_counter() - start

    time_leaves()  # materials asked once, mirrors made
    fast_leaf, fast_walk = time_leaves(), time_walks()
    with python_only():
        slow_leaf, slow_walk = time_leaves(), time_walks()
    print(
        f"\n  a solid lookup: {fast_leaf / len(points) * 1e6:.2f} us native,"
        f" {slow_leaf / len(points) * 1e6:.2f} us Python ({slow_leaf / fast_leaf:.1f}x)"
        f"\n  a walking step: {fast_walk / 2000 * 1e6:.1f} us native,"
        f" {slow_walk / 2000 * 1e6:.1f} us Python ({slow_walk / fast_walk:.1f}x)"
    )
    assert fast_leaf < slow_leaf and fast_walk < slow_walk


# endregion
