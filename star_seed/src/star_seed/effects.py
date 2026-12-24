"""Effects: everything that goes into the shared log, and the rules that
apply it.

An effect is a JSON list naming what was tried, never the result:
`["strike", "bot-1.0", "T1:40,22,17", "mine"]`, not "the piece broke into
five". Every peer replays the same effects in the same order, and one
that isn't legal any more when it applies (the piece was already
gathered) changes nothing. So the world, and who gathered what, comes out
the same everywhere: the seed plus the log is the whole game.

    control inputs   launch, fly, blast, deposit         (a player's ship)
    world effects    found, spawn, move, strike, build,  (a peer's drones)
                     deposit

There are two resources, gathered as shards: crystal, mostly
underground, and bloom, only in the land's top layer. Carriers (drones,
and ships) take what they gather home to their owner's tower, into its
bank. A colony grows first: its tower builds a drone from DRONE_COST of
its banked crystal, up to MAX_DRONES, and doesn't rise. Then it rises:
the tower gains a level whenever its bank covers the next one's cost,
in crystal and bloom both, which grows with height. (A ship's tower has
no colony: it only rises.) The first tower to TOWER_GOAL levels wins.

    GameState  {"cells": marks (see fractal.py), "drones": {...},
                "ships": {...}, "towers": {...}, "blasts": [...],
                "gathered": {...}, "winner": owner | None}
    drone      {"x", "y", "z", "owner", "crystal", "bloom", "task"}
    ship       {"x", "y", "z", "yaw", "crystal", "bloom"}
    tower      {"x", "y", "z", "levels", "crystal", "bloom"}  (its bank)
    gathered   owner -> {"crystal": n, "bloom": n}
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable
from typing import Any

from .fractal import blast_sphere, strike_leaf
from .honeycomb import Point, cell_of_key, centre_of
from .motion import (
    DRONE_RADIUS,
    SHIP_RADIUS,
    Position,
    is_free,
    is_step_free,
    position_of,
    quantize,
)
from .world import BLOOM, CRYSTAL, Material, World

RULES_VERSION = 2
"""Which rules these are: a log replays the same only under its own."""

Effect = list
"""[kind, *args], as JSON."""

GameState = dict[str, Any]

DroneId = str
ShipName = str
Owner = str
"""The peer a drone belongs to (the one that decides what it does), or a
ship's name: its tower's owner."""
Task = str
"""What a drone is up to, for its status: seek and mine (crystal),
forage and pick (bloom), dig, home, roam."""
Resource = str
CRYSTAL_SHARDS: Resource = "crystal"
BLOOM_SHARDS: Resource = "bloom"
RESOURCES: tuple[Resource, ...] = (CRYSTAL_SHARDS, BLOOM_SHARDS)
RESOURCE_OF: dict[Material, Resource] = {
    CRYSTAL: CRYSTAL_SHARDS,
    BLOOM: BLOOM_SHARDS,
}
Cost = dict[Resource, int]
"""Shards of each resource (any left out: none)."""

MAX_DRONES = 4
"""The most drones a colony has."""
DRONE_COST: Cost = {CRYSTAL_SHARDS: 48}
"""What a tower spends on a drone."""
REACH = 2.0
"""How far from a drone's centre it can strike a piece's centre."""
DRONE_MOVE = 0.8
"""The longest legal drone step (a move and a STEP_UP)."""
SHIP_MOVE = 1.0
BLAST_RADIUS = 2.6
BLAST_REACH = 24.0
"""How far from its ship a blast can land."""
BLAST_YIELD = 50
"""Shards a blast gathers per cube of ore it takes (striking crystal
gets ~100, bloom ~10)."""
BLASTS_KEPT = 8
CEILING = 12
"""How far above the world ships may fly."""
TOWER_GOAL = 12
TOWER_BASE_COST: Cost = {CRYSTAL_SHARDS: 24, BLOOM_SHARDS: 10}
TOWER_COST_STEP: Cost = {CRYSTAL_SHARDS: 12, BLOOM_SHARDS: 4}
"""How much more each level costs than the one below it."""
BUILD_SPOTS: tuple[Position, ...] = (
    (1.0, 0.0, 0.0),
    (-1.0, 0.0, 0.0),
    (0.0, 0.0, 1.0),
    (0.0, 0.0, -1.0),
    (0.0, 1.0, 0.0),
)
"""Where a new drone appears, from the middle of its tower's top
level: the first spot that's free."""
DRONE_DEPOSIT_REACH = 2.0
SHIP_DEPOSIT_REACH = 5.0
"""How near (across) a carrier must be to its tower to deposit."""


def empty_state() -> GameState:
    return {
        "cells": {},
        "drones": {},
        "ships": {},
        "towers": {},
        "blasts": [],
        "gathered": {},
        "winner": None,
    }


# ===================================================================
# Making effects
# ===================================================================


def found_effect(owner: Owner, cube: Point) -> Effect:
    return ["found", owner, *cube]


def spawn_effect(drone: DroneId, owner: Owner, point: Position) -> Effect:
    return ["spawn", drone, owner, *quantize(point)]


def move_effect(drone: DroneId, point: Position, task: Task) -> Effect:
    return ["move", drone, *quantize(point), task]


def strike_effect(drone: DroneId, key: str, task: Task) -> Effect:
    return ["strike", drone, key, task]


def build_effect(owner: Owner, new_drone: DroneId) -> Effect:
    return ["build", owner, new_drone]


def deposit_effect(carrier: DroneId | ShipName) -> Effect:
    return ["deposit", carrier]


def launch_effect(ship: ShipName, point: Position, yaw: int) -> Effect:
    return ["launch", ship, *quantize(point), yaw]


def fly_effect(ship: ShipName, point: Position, yaw: int) -> Effect:
    return ["fly", ship, *quantize(point), yaw]


def blast_effect(ship: ShipName, point: Position, tick: int) -> Effect:
    return ["blast", ship, *quantize(point), tick]


# ===================================================================
# Reading the state
# ===================================================================


def drones_of(state: GameState, owner: Owner) -> list[DroneId]:
    return sorted(d for d, drone in state["drones"].items() if drone["owner"] == owner)


def drone_top(world: World) -> float:
    return world.spec.height


def ship_top(world: World) -> float:
    return world.spec.height + CEILING


def is_drone_free(world: World, state: GameState, point: Position) -> bool:
    return is_free(world, state, point, DRONE_RADIUS, drone_top(world))


def tower_cost(levels: int) -> Cost:
    """What the next level costs, on a tower `levels` high."""
    return {
        r: TOWER_BASE_COST.get(r, 0) + TOWER_COST_STEP.get(r, 0) * levels
        for r in RESOURCES
    }


def is_covered(bank: dict, cost: Cost) -> bool:
    """Whether a bank (or a carrier) holds at least `cost`."""
    return all(bank[r] >= cost.get(r, 0) for r in RESOURCES)


def spend(bank: dict, cost: Cost) -> None:
    for r in RESOURCES:
        bank[r] -= cost.get(r, 0)


def cargo_of(carrier: dict) -> int:
    """All the shards a carrier holds."""
    return sum(carrier[r] for r in RESOURCES)


def is_growing(state: GameState, owner: Owner) -> bool:
    """Whether an owner's colony is still growing: its tower builds
    drones, and doesn't rise. A ship's owner has no colony."""
    return 0 < len(drones_of(state, owner)) < MAX_DRONES


def build_spot(world: World, state: GameState, tower: dict) -> Position | None:
    """Where a tower's new drone would appear (see BUILD_SPOTS), if any
    spot is free."""
    x, _, z = tower_centre(tower)
    top = tower_top(tower) - 0.5
    for dx, dy, dz in BUILD_SPOTS:
        spot = quantize((x + dx, top + dy, z + dz))
        if is_drone_free(world, state, spot):
            return spot
    return None


def tower_centre(tower: dict) -> Position:
    return tower["x"] + 0.5, tower["y"] + 0.5, tower["z"] + 0.5


def tower_top(tower: dict) -> float:
    return tower["y"] + 1 + tower["levels"]


def is_near_tower(tower: dict, point: Position, reach: float) -> bool:
    """Within `reach` of its column: across, and above or below it."""
    x, _, z = tower_centre(tower)
    across = math.hypot(point[0] - x, point[2] - z)
    low, high = tower["y"] - reach, tower_top(tower) + reach
    return across <= reach and low <= point[1] <= high


def carrier_of(state: GameState, name: str) -> tuple[dict, Owner, float] | None:
    """A drone or ship that carries shards: (it, its owner, its reach)."""
    if name in state["drones"]:
        drone = state["drones"][name]
        return drone, drone["owner"], DRONE_DEPOSIT_REACH
    if name in state["ships"]:
        return state["ships"][name], name, SHIP_DEPOSIT_REACH
    return None


def empty_cargo() -> dict[Resource, int]:
    return {r: 0 for r in RESOURCES}


def gather(
    state: GameState, carrier: dict, owner: Owner, resource: Resource, shards: int
) -> None:
    carrier[resource] += shards
    totals = state["gathered"].setdefault(owner, empty_cargo())
    totals[resource] += shards


# ===================================================================
# The rules
# ===================================================================


def apply_found(world, state, owner, x, y, z) -> None:
    """A tower's base, once per owner."""
    if owner not in state["towers"]:
        state["towers"][owner] = {"x": x, "y": y, "z": z, "levels": 0}
        state["towers"][owner].update(empty_cargo())


def new_drone(owner: Owner, point: Position) -> dict:
    x, y, z = point
    return {"x": x, "y": y, "z": z, "owner": owner, **empty_cargo(), "task": "roam"}


def apply_spawn(world, state, drone, owner, x, y, z) -> None:
    """A colony's first drone, once."""
    if drones_of(state, owner) or drone in state["drones"]:
        return
    if is_drone_free(world, state, (x, y, z)):
        state["drones"][drone] = new_drone(owner, (x, y, z))


def apply_move(world, state, drone, x, y, z, task) -> None:
    found = state["drones"].get(drone)
    if not found:
        return
    here = position_of(found)
    if is_step_free(
        world, state, here, (x, y, z), DRONE_RADIUS, drone_top(world), DRONE_MOVE
    ):
        found.update(x=x, y=y, z=z, task=str(task))


def apply_strike(world, state, drone, key, task) -> None:
    """Breaks the piece if it's in reach: split, or gathered."""
    found = state["drones"].get(drone)
    if not found:
        return
    cell = cell_of_key(key)
    if math.dist(position_of(found), centre_of(cell)) > REACH:
        return
    found["task"] = str(task)
    resource = RESOURCE_OF.get(strike_leaf(world, state["cells"], cell))
    if resource is not None:
        gather(state, found, found["owner"], resource, 1)


def apply_build(world, state, owner, drone) -> None:
    """A tower builds a drone beside its top, from its bank."""
    tower = state["towers"].get(owner)
    if tower is None or drone in state["drones"] or not is_growing(state, owner):
        return
    if not is_covered(tower, DRONE_COST):
        return
    spot = build_spot(world, state, tower)
    if spot is not None:
        spend(tower, DRONE_COST)
        state["drones"][drone] = new_drone(owner, spot)
        raise_tower(state, owner)


def raise_tower(state: GameState, owner: Owner) -> None:
    """Levels as the bank covers them, unless the colony grows; the
    first tower to TOWER_GOAL wins."""
    tower = state["towers"][owner]
    if is_growing(state, owner):
        return
    while tower["levels"] < TOWER_GOAL and is_covered(
        tower, tower_cost(tower["levels"])
    ):
        spend(tower, tower_cost(tower["levels"]))
        tower["levels"] += 1
    if tower["levels"] >= TOWER_GOAL and state["winner"] is None:
        state["winner"] = owner


def apply_deposit(world, state, carrier_name) -> None:
    """A carrier's shards into its tower's bank; levels as it covers them."""
    found = carrier_of(state, carrier_name)
    if found is None:
        return
    carrier, owner, reach = found
    tower = state["towers"].get(owner)
    if tower is None or not cargo_of(carrier):
        return
    if not is_near_tower(tower, position_of(carrier), reach):
        return
    for r in RESOURCES:
        tower[r] += carrier[r]
        carrier[r] = 0
    raise_tower(state, owner)


def apply_launch(world, state, ship, x, y, z, yaw) -> None:
    if ship not in state["ships"] and is_free(
        world, state, (x, y, z), SHIP_RADIUS, ship_top(world)
    ):
        state["ships"][ship] = {"x": x, "y": y, "z": z, "yaw": yaw % 360}
        state["ships"][ship].update(empty_cargo())


def apply_fly(world, state, ship, x, y, z, yaw) -> None:
    found = state["ships"].get(ship)
    if not found:
        return
    here = position_of(found)
    if is_step_free(
        world, state, here, (x, y, z), SHIP_RADIUS, ship_top(world), SHIP_MOVE
    ):
        found.update(x=x, y=y, z=z, yaw=yaw % 360)


def apply_blast(world, state, ship, x, y, z, tick) -> None:
    """Breaks the land in a sphere; the ore it takes is gathered."""
    found = state["ships"].get(ship)
    if not found:
        return
    if math.dist(position_of(found), (x, y, z)) > BLAST_REACH:
        return
    taken = blast_sphere(world, state["cells"], (x, y, z), BLAST_RADIUS)
    for material, resource in RESOURCE_OF.items():
        shards = int(taken.get(material, 0.0) * BLAST_YIELD)
        if shards:
            gather(state, found, ship, resource, shards)
    state["blasts"] = [*state["blasts"], [x, y, z, tick]][-BLASTS_KEPT:]


RULES: dict[str, Callable[..., None]] = {
    "found": apply_found,
    "spawn": apply_spawn,
    "move": apply_move,
    "strike": apply_strike,
    "build": apply_build,
    "deposit": apply_deposit,
    "launch": apply_launch,
    "fly": apply_fly,
    "blast": apply_blast,
}


def apply_effect(world: World, state: GameState, effect: Effect) -> GameState:
    """Applies one effect to `state`, in place, and returns it. An unknown,
    illegal, or malformed effect changes nothing."""
    kind, *args = effect
    rule = RULES.get(kind)
    if rule is not None:
        try:
            rule(world, state, *args)
        except (TypeError, ValueError, KeyError):
            pass  # malformed: from a newer peer, or a broken one
    return state


def apply_effect_to_copy(world: World, state: GameState, effect: Effect) -> GameState:
    """`apply_effect` without changing `state`: what Versioned expects."""
    return apply_effect(world, copy.deepcopy(state), effect)
