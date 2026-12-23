"""Drones: what a drone does next, decided by the peer that owns it.

A drone's brain runs only on its owner; the other peers replay the
effects it writes. It reads its owner's replica, so it may act on news a
little old; the rules (effects.py) drop whatever isn't legal any more.

Each step a drone does one thing, the first that applies:

    build    full (CARRY shards), and the colony's small: a new drone
    home     full: fly to the tower, and deposit there
    mine     strike the nearest piece of crystal in reach: it splits,
             and its finest pieces are gathered as shards
    seek     glide toward the nearest crystal in SIGHT
    dig      strike what's in the way of a step (drones tunnel)
    roam     on along its heading, hovering over the land

Drones move freely between the cells (motion.py), DRONE_SPEED a step.
A drone's heading is its owner's memory, not part of the game state.
"""

from __future__ import annotations

import itertools
import math
import random

from .effects import (
    BUILD_COST,
    DRONE_DEPOSIT_REACH,
    REACH,
    DroneId,
    Effect,
    GameState,
    Task,
    build_effect,
    deposit_effect,
    drone_top,
    drones_of,
    is_drone_free,
    is_near_tower,
    move_effect,
    strike_effect,
    tower_centre,
)
from .fractal import leaves_of, solid_leaf_at
from .honeycomb import Cell, cell_key, centre_of
from .motion import DRONE_RADIUS, Position, blocking_leaf, position_of, slide
from .world import World, bucket_of

SIGHT = 12.0
"""How far a drone sees crystal."""
MAX_DRONES_PER_OWNER = 8
CARRY = BUILD_COST
"""Shards a drone gathers before it goes to build, or home."""
DRONE_SPEED = 0.4
MIN_STEP = 0.02
"""A slide shorter than this is stuck: dig instead."""
HOVER = 1.5
"""Roaming drones sink until there's land this near below them."""
TURN_CHANCE = 0.08
BESIDE: tuple[Position, ...] = (
    (0.9, 0, 0),
    (-0.9, 0, 0),
    (0, 0, 0.9),
    (0, 0, -0.9),
    (0, 0.9, 0),
)

Heading = float
"""A roaming drone's yaw, in degrees (0 toward -z, 90 toward +x)."""


def choose_heading(rng: random.Random, heading: Heading | None) -> Heading:
    """The same heading, mostly; now and then (or with none) a new one."""
    if heading is None or rng.random() < TURN_CHANCE:
        return float(rng.randrange(0, 360, 15))
    return heading


def nearest_crystal(world: World, state: GameState, here: Position) -> Cell | None:
    """The nearest crystal in SIGHT with pieces left."""
    bx, by, bz = bucket_of(here)
    nearby = [
        cell
        for dx, dy, dz in itertools.product((-1, 0, 1), repeat=3)
        for cell in world.crystal_buckets.get((bx + dx, by + dy, bz + dz), ())
    ]
    nearby.sort(key=lambda c: math.dist(centre_of(c), here))
    for cell in nearby:
        if math.dist(centre_of(cell), here) > SIGHT:
            break
        if any(leaves_of(world, state["cells"], cell)):
            return cell
    return None


def strike_if_in_reach(
    world: World, state: GameState, drone: DroneId, root: Cell, here: Position
) -> Effect | None:
    leaves = leaves_of(world, state["cells"], root)
    leaf = min(leaves, key=lambda c: math.dist(centre_of(c), here), default=None)
    if leaf is not None and math.dist(centre_of(leaf), here) <= REACH:
        return strike_effect(drone, cell_key(leaf), "mine")
    return None


def glide(
    world: World,
    state: GameState,
    drone: DroneId,
    here: Position,
    delta: Position,
    task: Task,
) -> Effect | None:
    """A step of `delta` (sliding as it can), or a strike at what blocks it."""
    there = slide(world, state, here, delta, DRONE_RADIUS, drone_top(world))
    if math.dist(there, here) > MIN_STEP:
        return move_effect(drone, there, task)
    leaf = blocking_leaf(world, state, here, delta, DRONE_RADIUS)
    if leaf is not None and math.dist(centre_of(leaf), here) <= REACH:
        return strike_effect(drone, cell_key(leaf), "dig")
    return None


def step_toward(
    world: World,
    state: GameState,
    drone: DroneId,
    here: Position,
    target: Position,
    task: Task,
) -> Effect | None:
    gap = [t - h for t, h in zip(target, here)]
    distance = math.sqrt(sum(g * g for g in gap))
    if distance < 1e-6:
        return None
    scale = min(DRONE_SPEED, distance) / distance
    return glide(world, state, drone, here, tuple(g * scale for g in gap), task)


def roam(
    world: World, state: GameState, drone: DroneId, here: Position, heading: Heading
) -> Effect | None:
    """On along the heading, sinking toward the land below."""
    angle = math.radians(heading)
    below = (here[0], here[1] - HOVER, here[2])
    sink = -0.2 if solid_leaf_at(world, state["cells"], below) is None else 0.0
    delta = (math.sin(angle) * DRONE_SPEED, sink, -math.cos(angle) * DRONE_SPEED)
    return glide(world, state, drone, here, delta, "roam")


def build_beside(
    world: World, state: GameState, drone: DroneId, new_drone: DroneId, here: Position
) -> Effect | None:
    for offset in BESIDE:
        spot = tuple(h + o for h, o in zip(here, offset))
        if is_drone_free(world, state, spot):  # type: ignore[arg-type]
            return build_effect(drone, new_drone, spot)  # type: ignore[arg-type]
    return None


def decide_drone_effect(
    world: World,
    state: GameState,
    drone: DroneId,
    new_drone: DroneId,
    heading: Heading,
) -> Effect | None:
    """What `drone` does next. `new_drone` names a drone it would build,
    and `heading` is where it roams when no crystal is in sight."""
    found = state["drones"].get(drone)
    if found is None:
        return None
    here = position_of(found)
    owner = found["owner"]
    if found["shards"] >= CARRY:
        if len(drones_of(state, owner)) < MAX_DRONES_PER_OWNER:
            built = build_beside(world, state, drone, new_drone, here)
            if built is not None:
                return built
        tower = state["towers"].get(owner)
        if tower is not None:
            if is_near_tower(tower, here, DRONE_DEPOSIT_REACH):
                return deposit_effect(drone)
            return step_toward(world, state, drone, here, tower_centre(tower), "home")
    target = nearest_crystal(world, state, here)
    if target is not None:
        struck = strike_if_in_reach(world, state, drone, target, here)
        return struck or step_toward(
            world, state, drone, here, centre_of(target), "seek"
        )
    return roam(world, state, drone, here, heading)


def find_start_cube(
    world: World, state: GameState, column: tuple[int, int]
) -> tuple[int, int, int]:
    """The lowest open cube resting on the land at a column, or nearby."""
    x0, z0 = column
    for radius in range(0, 8):
        for dx in range(-radius, radius + 1):
            for dz in range(-radius, radius + 1):
                x, z = x0 + dx, z0 + dz
                for y in range(world.spec.sea_level + 1, world.spec.height - 1):
                    centre = (x + 0.5, y + 0.5, z + 0.5)
                    below = (x + 0.5, y - 0.5, z + 0.5)
                    if is_drone_free(world, state, centre) and not is_drone_free(
                        world, state, below
                    ):
                        return x, y, z
    return x0, world.spec.height - 2, z0
