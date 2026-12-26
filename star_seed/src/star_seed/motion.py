"""Motion: drones and ships move through the honeycomb, not on it.

Entities aren't cells. Each has a position anywhere in space and a
radius, and moves in small steps through what's empty, the way
Minecraft's mobs move among its blocks: the honeycomb is what they bump
into, not where they live. A body is free where its centre and six
probes at its radius are all out of solid pieces (at the finest level
they're broken to), inside the world, and out of every tower and
building.

A step slides: it's taken an axis at a time, the horizontal ones first,
and an axis that's blocked is dropped, so a body glides along walls. A
blocked horizontal step tries a STEP_UP first, so bodies climb ledges:
once a step, so a step is never longer than its delta and one STEP_UP.

Positions are rounded to 1/QUANTUM of a cube (an exact binary fraction),
so the effects that carry them are short and replay exactly.
"""

from __future__ import annotations

import math
from typing import Any

from .fractal import solid_leaf_at
from .honeycomb import Cell, centre_of
from .world import World

Position = tuple[float, float, float]
Box = tuple[Position, Position]
"""(lowest corner, highest corner)."""

QUANTUM = 64
DRONE_RADIUS = 0.3
SHIP_RADIUS = 0.45
STEP_UP = 0.4
"""How high a blocked step may climb."""
PROBE_MARGIN = 0.05
"""How much further than a body's radius a digger looks for what blocks it."""
PROBES: tuple[Position, ...] = (
    (0, 0, 0),
    (1, 0, 0),
    (-1, 0, 0),
    (0, 1, 0),
    (0, -1, 0),
    (0, 0, 1),
    (0, 0, -1),
)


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


def is_in_box(point: Position, box: Box, margin: float) -> bool:
    low, high = box
    return all(lo - margin < p < hi + margin for p, lo, hi in zip(point, low, high))


def is_free(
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
    if any(is_in_box(point, tower_box(t), radius) for t in state["towers"].values()):
        return False
    if any(
        is_in_box(point, building_box(b), radius)
        for b in state.get("buildings", {}).values()
    ):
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
            raised = quantize((point[0], point[1] + STEP_UP, point[2]))
            lifted = quantize((moved[0], moved[1] + STEP_UP, moved[2]))
            if is_free(world, state, raised, radius, top) and is_free(
                world, state, lifted, radius, top
            ):
                point, climbed = lifted, True
    if point == quantize(here):
        direct = quantize(tuple(h + d for h, d in zip(here, delta)))  # type: ignore[arg-type]
        if is_free(world, state, direct, radius, top):
            return direct
    return point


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


def blocking_leaf(
    world: World, state: dict, here: Position, delta: Position, radius: float
) -> Cell | None:
    """The solid piece in the way of a step, nearest first: what a drone
    digs. Looks where the step, or any axis of it, would put the body."""
    steps = [delta] + [
        tuple(d if i == axis else 0.0 for i, d in enumerate(delta))
        for axis in range(3)
        if delta[axis]
    ]
    reach = radius + PROBE_MARGIN
    ends = [quantize(tuple(h + d for h, d in zip(here, step))) for step in steps]
    probes = [
        tuple(e + p * reach for e, p in zip(end, probe))
        for end in ends
        for probe in PROBES
    ]
    leaves = {solid_leaf_at(world, state["cells"], probe) for probe in probes}
    leaves.discard(None)
    return min(leaves, key=lambda c: math.dist(centre_of(c), here), default=None)
