"""Drones: what a colony's drones do next, decided by the peer that owns it.

A drone's brain runs only on its owner; the other peers replay the
effects it writes. It reads its owner's replica, so it may act on news a
little old; the rules (effects.py) drop whatever isn't legal any more.

A colony starts with one drone and has two goals, in turn:

    grow     until it has MAX_DRONES: gather crystal, which its tower
             builds drones of (a build, whenever the bank covers one)
    rise     then: gather what its tower's next level still lacks,
             crystal or bloom, the larger share of its cost first

Each step a drone does one thing, the first that applies:

    home     full (CARRY shards): fly to its tower, and deposit there
    mine     strike the nearest piece of crystal in reach: it splits,
             and its finest pieces are gathered as shards (bloom: pick)
    seek     glide toward the nearest crystal in SIGHT (bloom: forage)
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
    BLOOM_SHARDS,
    CRYSTAL_SHARDS,
    DRONE_COST,
    DRONE_DEPOSIT_REACH,
    DRONE_MOVE,
    REACH,
    TOWER_GOAL,
    DroneId,
    Effect,
    GameState,
    Owner,
    Resource,
    Task,
    build_effect,
    cargo_of,
    deposit_effect,
    drone_top,
    is_covered,
    is_drone_free,
    is_growing,
    is_near_tower,
    move_effect,
    strike_effect,
    tower_centre,
    tower_cost,
)
from .fractal import leaves_of, solid_leaf_at
from .honeycomb import Cell, cell_key, centre_of
from .motion import DRONE_RADIUS, Position, blocking_leaf, position_of, slide
from .world import BLOOM, CRYSTAL, Material, World, bucket_of

Goal = str
GROW: Goal = "grow"
RISE: Goal = "rise"

SIGHT = 12.0
"""How far a drone sees ore."""
CARRY = 24
"""Shards a drone gathers before it goes home."""
DRONE_SPEED = 0.4
MIN_STEP = 0.02
"""A slide shorter than this is stuck: dig instead."""
HOVER = 1.5
"""Roaming drones sink until there's land this near below them."""
TURN_CHANCE = 0.08
ORE_OF: dict[Resource, Material] = {CRYSTAL_SHARDS: CRYSTAL, BLOOM_SHARDS: BLOOM}
SEEK_TASK: dict[Resource, Task] = {CRYSTAL_SHARDS: "seek", BLOOM_SHARDS: "forage"}
STRIKE_TASK: dict[Resource, Task] = {CRYSTAL_SHARDS: "mine", BLOOM_SHARDS: "pick"}

Heading = float
"""A roaming drone's yaw, in degrees (0 toward -z, 90 toward +x)."""


def choose_heading(rng: random.Random, heading: Heading | None) -> Heading:
    """The same heading, mostly; now and then (or with none) a new one."""
    if heading is None or rng.random() < TURN_CHANCE:
        return float(rng.randrange(0, 360, 15))
    return heading


def colony_goal(state: GameState, owner: Owner) -> Goal:
    return GROW if is_growing(state, owner) else RISE


def wanted_resources(state: GameState, owner: Owner) -> list[Resource]:
    """What a colony's drones gather, most wanted first: crystal while it
    grows; then what its tower's next level still lacks, the larger share
    of its cost first (none, once the tower is done)."""
    tower = state["towers"].get(owner)
    if colony_goal(state, owner) == GROW or tower is None:
        return [CRYSTAL_SHARDS]
    cost = tower_cost(tower["levels"])
    lacking = {
        r: (cost[r] - tower[r]) / cost[r] for r in (CRYSTAL_SHARDS, BLOOM_SHARDS)
    }
    wanted = [r for r in lacking if lacking[r] > 0 and tower["levels"] < TOWER_GOAL]
    return sorted(wanted, key=lambda r: (-lacking[r], r))


def nearest_ore(
    world: World, state: GameState, here: Position, ore: Material
) -> Cell | None:
    """The nearest cell of `ore` in SIGHT with pieces left."""
    buckets = world.ore_buckets.get(ore, {})
    bx, by, bz = bucket_of(here)
    nearby = [
        cell
        for dx, dy, dz in itertools.product((-1, 0, 1), repeat=3)
        for cell in buckets.get((bx + dx, by + dy, bz + dz), ())
    ]
    nearby.sort(key=lambda c: math.dist(centre_of(c), here))
    for cell in nearby:
        if math.dist(centre_of(cell), here) > SIGHT:
            break
        if any(leaves_of(world, state["cells"], cell)):
            return cell
    return None


def strike_if_in_reach(
    world: World,
    state: GameState,
    drone: DroneId,
    root: Cell,
    here: Position,
    task: Task,
) -> Effect | None:
    leaves = leaves_of(world, state["cells"], root)
    leaf = min(leaves, key=lambda c: math.dist(centre_of(c), here), default=None)
    if leaf is not None and math.dist(centre_of(leaf), here) <= REACH:
        return strike_effect(drone, cell_key(leaf), task)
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
    if MIN_STEP < math.dist(there, here) <= DRONE_MOVE:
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


def go_home(
    world: World, state: GameState, drone: DroneId, here: Position, owner: Owner
) -> Effect | None:
    tower = state["towers"].get(owner)
    if tower is None:
        return None
    if is_near_tower(tower, here, DRONE_DEPOSIT_REACH):
        return deposit_effect(drone)
    return step_toward(world, state, drone, here, tower_centre(tower), "home")


def go_gather(
    world: World, state: GameState, drone: DroneId, here: Position, owner: Owner
) -> Effect | None:
    """Toward the nearest of what the colony wants most that's in sight."""
    for resource in wanted_resources(state, owner):
        target = nearest_ore(world, state, here, ORE_OF[resource])
        if target is not None:
            struck = strike_if_in_reach(
                world, state, drone, target, here, STRIKE_TASK[resource]
            )
            return struck or step_toward(
                world, state, drone, here, centre_of(target), SEEK_TASK[resource]
            )
    return None


def decide_drone_effect(
    world: World, state: GameState, drone: DroneId, heading: Heading
) -> Effect | None:
    """What `drone` does next; `heading` is where it roams when nothing
    it wants is in sight."""
    found = state["drones"].get(drone)
    if found is None:
        return None
    here = position_of(found)
    owner = found["owner"]
    if cargo_of(found) >= CARRY:
        home = go_home(world, state, drone, here, owner)
        if home is not None:
            return home
    gathered = go_gather(world, state, drone, here, owner)
    return gathered or roam(world, state, drone, here, heading)


def decide_colony_effect(
    state: GameState, owner: Owner, new_drone: DroneId
) -> Effect | None:
    """A build at the colony's tower, named `new_drone`, while it grows
    and its bank covers one."""
    tower = state["towers"].get(owner)
    if tower is None or colony_goal(state, owner) != GROW:
        return None
    if is_covered(tower, DRONE_COST):
        return build_effect(owner, new_drone)
    return None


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
