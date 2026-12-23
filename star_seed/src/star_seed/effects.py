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

The goal: gather crystal and raise your tower. Shards are carried (by a
drone, or a ship) and deposited at the owner's tower, into its bank; the
tower rises a level whenever the bank covers the next one's cost, which
grows with height. The first tower to TOWER_GOAL levels wins.

    GameState  {"cells": marks (see fractal.py), "drones": {...},
                "ships": {...}, "towers": {...}, "blasts": [...],
                "gathered": {...}, "winner": owner | None}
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
from .world import CRYSTAL, World

Effect = list
"""[kind, *args], as JSON."""

GameState = dict[str, Any]

DroneId = str
ShipName = str
Owner = str
"""The peer a drone belongs to (the one that decides what it does), or a
ship's name: its tower's owner."""
Task = str
"""What a drone is up to, for its status: seek, mine, dig, home, build,
roam."""

BUILD_COST = 24
"""Crystal shards a drone spends to build another."""
REACH = 2.0
"""How far from a drone's centre it can strike a piece's centre."""
DRONE_MOVE = 0.8
"""The longest legal drone step (a move and a STEP_UP)."""
SHIP_MOVE = 1.0
BLAST_RADIUS = 2.6
BLAST_REACH = 24.0
"""How far from its ship a blast can land."""
BLAST_YIELD = 50
"""Shards a blast gathers per cube of crystal it takes (striking gets ~100)."""
BLASTS_KEPT = 8
CEILING = 12
"""How far above the world ships may fly."""
TOWER_GOAL = 20
TOWER_BASE_COST = 24
TOWER_COST_STEP = 16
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


def build_effect(drone: DroneId, new_drone: DroneId, point: Position) -> Effect:
    return ["build", drone, new_drone, *quantize(point)]


def deposit_effect(carrier: DroneId | ShipName) -> Effect:
    return ["deposit", carrier]


def launch_effect(ship: ShipName, point: Position, yaw: int) -> Effect:
    return ["launch", ship, *quantize(point), yaw]


def fly_effect(ship: ShipName, point: Position, yaw: int) -> Effect:
    return ["fly", ship, *quantize(point), yaw]


def blast_effect(ship: ShipName, point: Position, tick: int) -> Effect:
    return ["blast", ship, *(round(c, 2) for c in point), tick]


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


def tower_cost(levels: int) -> int:
    """Shards the next level costs, on a tower `levels` high."""
    return TOWER_BASE_COST + TOWER_COST_STEP * levels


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


def gather(state: GameState, carrier: dict, owner: Owner, shards: int) -> None:
    carrier["shards"] += shards
    state["gathered"][owner] = state["gathered"].get(owner, 0) + shards


# ===================================================================
# The rules
# ===================================================================


def apply_found(world, state, owner, x, y, z) -> None:
    """A tower's base, once per owner."""
    if owner not in state["towers"]:
        state["towers"][owner] = {"x": x, "y": y, "z": z, "levels": 0, "bank": 0}


def apply_spawn(world, state, drone, owner, x, y, z) -> None:
    if drone not in state["drones"] and is_drone_free(world, state, (x, y, z)):
        state["drones"][drone] = {
            "x": x,
            "y": y,
            "z": z,
            "owner": owner,
            "shards": 0,
            "task": "roam",
        }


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
    if strike_leaf(world, state["cells"], cell) == CRYSTAL:
        gather(state, found, found["owner"], 1)


def apply_build(world, state, drone, new_drone, x, y, z) -> None:
    found = state["drones"].get(drone)
    if not found or found["shards"] < BUILD_COST or new_drone in state["drones"]:
        return
    point = (x, y, z)
    if math.dist(position_of(found), point) <= 1.5 and is_drone_free(
        world, state, point
    ):
        found["shards"] -= BUILD_COST
        found["task"] = "build"
        state["drones"][new_drone] = {
            "x": x,
            "y": y,
            "z": z,
            "owner": found["owner"],
            "shards": 0,
            "task": "roam",
        }


def apply_deposit(world, state, carrier_name) -> None:
    """A carrier's shards into its tower's bank; levels as it covers them."""
    found = carrier_of(state, carrier_name)
    if found is None:
        return
    carrier, owner, reach = found
    tower = state["towers"].get(owner)
    if tower is None or not carrier["shards"]:
        return
    if not is_near_tower(tower, position_of(carrier), reach):
        return
    tower["bank"] += carrier["shards"]
    carrier["shards"] = 0
    while tower["levels"] < TOWER_GOAL and tower["bank"] >= tower_cost(tower["levels"]):
        tower["bank"] -= tower_cost(tower["levels"])
        tower["levels"] += 1
    if tower["levels"] >= TOWER_GOAL and state["winner"] is None:
        state["winner"] = owner


def apply_launch(world, state, ship, x, y, z, yaw) -> None:
    if ship not in state["ships"] and is_free(
        world, state, (x, y, z), SHIP_RADIUS, ship_top(world)
    ):
        state["ships"][ship] = {"x": x, "y": y, "z": z, "yaw": yaw % 360, "shards": 0}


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
    """Breaks the land in a sphere; the crystal it takes is gathered."""
    found = state["ships"].get(ship)
    if not found:
        return
    if math.dist(position_of(found), (x, y, z)) > BLAST_REACH:
        return
    taken = blast_sphere(world, state["cells"], (x, y, z), BLAST_RADIUS)
    shards = int(taken.get(CRYSTAL, 0.0) * BLAST_YIELD)
    if shards:
        gather(state, found, ship, shards)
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
