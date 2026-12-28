"""Motion: workers walk the honeycomb's floors; ships fly through it.

Entities aren't cells. Each has a position anywhere in space and a
radius, and moves in small steps through what's empty: the honeycomb is
what they bump into, not where they live. A body is free where its
centre and ten probes at its radius (six along the axes, four between
them across) are all out of solid pieces (at the finest level they're
broken to), inside the world, and out of every tower and building. So a
worker, nearly a slab high and wide, needs a hole about that big to pass.

Workers walk. One is held up when there's something solid (or a tower
or building) just under its feet; one that isn't falls. A walking step
is horizontal, an axis at a time, and an axis that's blocked is dropped,
so a worker slides along walls. A blocked axis tries to MOTION.climb one slab
first, onto what blocked it. A worker that's walked off an edge falls
next, straight down, as far as MOTION.fall a step, to where it lands. Space is level slabs
one unit high (honeycomb.py), so floors are level and a tunnel one slab
high, with steps of one slab, can be walked both ways.

Ships fly: a step slides on all three axes, and a blocked horizontal one
tries a MOTION.step_up.

Positions are rounded to 1/QUANTUM of a cube (an exact binary fraction),
so the effects that carry them are short and replay exactly.
"""

from __future__ import annotations

import math
from typing import Any

from .fractal import solid_leaf_at
from .world import World
from . import native
from .config import MOTION

Position = tuple[float, float, float]
Box = tuple[Position, Position]
"""(lowest corner, highest corner)."""

QUANTUM = 64


def lifts() -> tuple[float, ...]:
    """The heights a worker's blocked step tries to climb, least first,
    to MOTION.climb."""
    return tuple(MOTION.climb * k / 4 for k in (1, 2, 3, 4))


DIAGONAL = math.sqrt(0.5)
PROBES: tuple[Position, ...] = (
    (0, 0, 0),
    (1, 0, 0),
    (-1, 0, 0),
    (0, 1, 0),
    (0, -1, 0),
    (0, 0, 1),
    (0, 0, -1),
    (DIAGONAL, 0, DIAGONAL),
    (DIAGONAL, 0, -DIAGONAL),
    (-DIAGONAL, 0, DIAGONAL),
    (-DIAGONAL, 0, -DIAGONAL),
)
FEET: tuple[tuple[float, float], ...] = (
    (0, 0),
    (0.5, 0),
    (-0.5, 0),
    (0, 0.5),
    (0, -0.5),
)
"""Where under a worker (in its radius) what holds it up is looked for."""


def quantize(point: Position) -> Position:
    return tuple(round(c * QUANTUM) / QUANTUM for c in point)  # type: ignore[return-value]


def position_of(thing: dict[str, Any]) -> Position:
    return thing["x"], thing["y"], thing["z"]


def tower_box(tower: dict[str, Any]) -> Box:
    """A tower's column: its base cube, and a cube a level on top."""
    x, y, z = tower["x"], tower["y"], tower["z"]
    return (x, y, z), (x + 1, y + 1 + tower["levels"], z + 1)


def building_box(building: dict[str, Any]) -> Box:
    """A building's cube."""
    x, y, z = building["x"], building["y"], building["z"]
    return (x, y, z), (x + 1, y + 1, z + 1)


def boxes_of(state: dict) -> tuple[Box, ...]:
    """The towers' and buildings' boxes."""
    towers = (tower_box(t) for t in state["towers"].values())
    buildings = (building_box(b) for b in state.get("buildings", {}).values())
    return (*towers, *buildings)


def is_in_box(point: Position, box: Box, margin: float) -> bool:
    low, high = box
    return all(lo - margin < p < hi + margin for p, lo, hi in zip(point, low, high))


def is_free(
    world: World, state: dict, point: Position, radius: float, top: float
) -> bool:
    """See python_is_free: native if it's built (the same answers)."""
    if native.LIB is not None:
        return native.is_free(world, state, point, radius, top)
    return python_is_free(world, state, point, radius, top)


def python_is_free(
    world: World, state: dict, point: Position, radius: float, top: float
) -> bool:
    """Room for a body of `radius` at `point`, below `top`."""
    spec = world.spec
    x, y, z = point
    if not (
        radius <= x <= spec.width - radius
        and radius <= y <= top - radius
        and radius <= z <= spec.depth - radius
    ):
        return False
    for (lx, ly, lz), (hx, hy, hz) in boxes_of(state):  # is_in_box, inline
        if lx - radius < x < hx + radius and ly - radius < y < hy + radius:
            if lz - radius < z < hz + radius:
                return False
    marks = state["cells"]
    return all(
        solid_leaf_at(world, marks, (x + dx * radius, y + dy * radius, z + dz * radius))
        is None
        for dx, dy, dz in PROBES
    )


def slide(
    world: World,
    state: dict,
    here: Position,
    delta: Position,
    radius: float,
    top: float,
) -> Position:
    """Where a step of `delta` from `here` ends (see above). If sliding
    gets nowhere but the whole step is free, the whole step."""
    point = quantize(here)
    climbed = False
    for axis in (0, 2, 1):
        if not delta[axis]:
            continue
        trial = list(point)
        trial[axis] += delta[axis]
        moved = quantize(tuple(trial))  # type: ignore[arg-type]
        if is_free(world, state, moved, radius, top):
            point = moved
        elif axis != 1 and not climbed:
            raised = quantize((point[0], point[1] + MOTION.step_up, point[2]))
            lifted = quantize((moved[0], moved[1] + MOTION.step_up, moved[2]))
            if is_free(world, state, raised, radius, top) and is_free(
                world, state, lifted, radius, top
            ):
                point, climbed = lifted, True
    if point == quantize(here):
        direct = quantize(tuple(h + d for h, d in zip(here, delta)))  # type: ignore[arg-type]
        if is_free(world, state, direct, radius, top):
            return direct
    return point


def is_supported(world: World, state: dict, point: Position, radius: float) -> bool:
    """See python_is_supported: native if it's built (the same answers)."""
    if native.LIB is not None:
        return native.is_supported(world, state, point, radius)
    return python_is_supported(world, state, point, radius)


def python_is_supported(
    world: World, state: dict, point: Position, radius: float
) -> bool:
    """Whether something holds a worker up at `point`: it can't sink
    MOTION.support lower, or there's a solid piece, a tower or a building just
    under its feet."""
    x, y, z = point
    if not is_free(world, state, (x, y - MOTION.support, z), radius, math.inf):
        return True  # it can't go down: it's resting on something
    foot_y = y - radius - MOTION.support
    boxes = boxes_of(state)
    for fx, fz in FEET:
        foot = (x + fx * radius, foot_y, z + fz * radius)
        if solid_leaf_at(world, state["cells"], foot) is not None:
            return True
        if any(is_in_box(foot, box, 0.0) for box in boxes):
            return True
    return False


def drop(
    world: World, state: dict, here: Position, radius: float, top: float, depth: float
) -> Position:
    """See python_drop: native if it's built (the same answers)."""
    if native.LIB is not None:
        return native.drop(world, state, here, radius, top, depth)
    return python_drop(world, state, here, radius, top, depth)


def python_drop(
    world: World, state: dict, here: Position, radius: float, top: float, depth: float
) -> Position:
    """The lowest free spot straight under `here`, as much as `depth`
    lower, the body can sink to (to 1/64 of a slab)."""
    x, y, z = here
    low = quantize((x, y - depth, z))
    if is_free(world, state, low, radius, top):
        return low
    free_y, blocked_y = y, low[1]
    while free_y - blocked_y > 1 / QUANTUM:
        middle = quantize((x, (free_y + blocked_y) / 2, z))[1]
        if middle in (free_y, blocked_y):
            break
        if is_free(world, state, (x, middle, z), radius, top):
            free_y = middle
        else:
            blocked_y = middle
    return (x, free_y, z)


def landing(
    world: World, state: dict, here: Position, radius: float, top: float
) -> Position | None:
    """See python_landing: native if it's built (the same answers)."""
    if native.LIB is not None:
        return native.landing(world, state, here, radius, top)
    return python_landing(world, state, here, radius, top)


def python_landing(
    world: World, state: dict, here: Position, radius: float, top: float
) -> Position | None:
    """Where a worker that isn't held up falls to in a step (MOTION.fall, or
    less if it lands first); None if it's held up, or can't fall."""
    if is_supported(world, state, here, radius):
        return None
    fallen = drop(world, state, here, radius, top, MOTION.fall)
    return fallen if fallen[1] < here[1] else None


def climb(
    world: World,
    state: dict,
    point: Position,
    moved: Position,
    radius: float,
    top: float,
) -> Position | None:
    """See python_climb: native if it's built (the same answers)."""
    if native.LIB is not None:
        return native.climb(world, state, point, moved, radius, top)
    return python_climb(world, state, point, moved, radius, top)


def python_climb(
    world: World,
    state: dict,
    point: Position,
    moved: Position,
    radius: float,
    top: float,
) -> Position | None:
    """Up onto what blocks a step from `point` to `moved`: lifted the
    least of lifts() (to MOTION.climb) that has room there and over it, and
    landed on it; None if none has room and footing."""
    for lift in lifts():
        raised = quantize((point[0], point[1] + lift, point[2]))
        lifted = quantize((moved[0], moved[1] + lift, moved[2]))
        if not (
            is_free(world, state, raised, radius, top)
            and is_free(world, state, lifted, radius, top)
        ):
            continue
        landed = drop(world, state, lifted, radius, top, lift)
        if landed[1] > point[1] and is_supported(world, state, landed, radius):
            return landed
    return None


def walk(
    world: World,
    state: dict,
    here: Position,
    delta: tuple[float, float],
    radius: float,
    top: float,
) -> Position:
    """See python_walk: native if it's built (the same answers)."""
    if native.LIB is not None:
        return native.walk(world, state, here, delta, radius, top)
    return python_walk(world, state, here, delta, radius, top)


def python_walk(
    world: World,
    state: dict,
    here: Position,
    delta: tuple[float, float],
    radius: float,
    top: float,
) -> Position:
    """Where a worker's walking step of (dx, dz) from `here` ends (see
    above): an axis at a time (the longer first), climbing once; a worker held up by nothing
    falls instead, and one that steps off an edge stops there to fall."""
    point = quantize(here)
    if (fallen := landing(world, state, point, radius, top)) is not None:
        return fallen
    climbed = False
    axes = sorted(((0, delta[0]), (2, delta[1])), key=lambda a: -abs(a[1]))
    for axis, d in axes:
        if not d:
            continue
        trial = list(point)
        trial[axis] += d
        moved = quantize(tuple(trial))  # type: ignore[arg-type]
        if is_free(world, state, moved, radius, top):
            point = moved
            if not is_supported(world, state, moved, radius):
                break  # off an edge: next, it falls
        elif not climbed and (up := climb(world, state, point, moved, radius, top)):
            point, climbed = up, True
    return point


def is_walk_legal(
    world: World,
    state: dict,
    here: Position,
    there: Position,
    radius: float,
    top: float,
    longest: float,
) -> bool:
    """A legal worker step (workers don't fly): a legal step that ends
    held up; or, from footing, one that goes no higher (off an edge); or,
    from none, a fall straight down."""
    if not is_step_free(world, state, here, there, radius, top, longest):
        return False
    if is_supported(world, state, there, radius):
        return True
    if is_supported(world, state, here, radius):
        return there[1] <= here[1]
    return there[0] == here[0] and there[2] == here[2] and there[1] < here[1]


def is_step_free(
    world: World,
    state: dict,
    here: Position,
    there: Position,
    radius: float,
    top: float,
    longest: float,
) -> bool:
    """A legal step: no longer than `longest`, and ending somewhere free."""
    if math.dist(here, there) > longest + 1e-9:
        return False
    return is_free(world, state, there, radius, top)
