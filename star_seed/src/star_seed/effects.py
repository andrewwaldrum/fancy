"""Effects: everything that goes into the shared log, and the rules that
apply it.

An effect is a JSON list naming what was tried, never the result:
`["strike", "bot-1.0", "T1:40,22,17", "mine"]`, not "the piece broke into
five". Every peer replays the same effects in the same order, and one
that isn't legal any more when it applies (the piece was already
gathered) changes nothing. So the world, and who gathered what, comes out
the same everywhere: the seed plus the log is the whole game.

    control inputs   launch, fly, blast, deposit, charge   (a player's ship)
    a colony         found, spawn, pulse, build, order, fit, raise
    its workers      move, strike, deposit, erect, wire, charge, share

The economy (economy.py): carriers gather crystal and bloom and take them
home to their tower's bank. Everything spends power, and holds a finite
amount of it. A colony's tower builds workers (one per WORKER_EVERY
pulses, of resources and its own power); its workers erect solar panels
(power) and factories (parts) and string power lines between them; its
factories make tower segments, solar cells and worker add-ons; its tower
spends segments, crystal and power on each level. The first tower to
TOWER_GOAL levels wins.

A colony's clock is its pulse, one a second, written by its own peer. A
pulse is when its tower and panels generate, its lines even out, its
factories work, and its ship charges a little.

    GameState  {"cells": marks (see fractal.py), "drones": {...},
                "ships": {...}, "towers": {...}, "buildings": {...},
                "lines": [[a, b], ...], "pulses": {owner: n},
                "blasts": [...], "gathered": {...}, "winner": owner | None}
    drone      {"x", "y", "z", "owner", "crystal", "bloom", "power",
                "addons": [...], "task"}
    ship       {"x", "y", "z", "yaw", "crystal", "bloom", "power"}
    tower      {"x", "y", "z", "levels", "power", "built_at", every good}
    building   {"kind", "owner", "x", "y", "z", "power"} (a cube), and a
               factory's {"making": part | None, "progress": pulses}
    gathered   owner -> {"crystal": n, "bloom": n}

Power holders are named: a drone by its id ("bot-1.0"), a ship by its
owner ("you"), a tower as "<owner>.tower", a building by its id
("bot-1.solar0"). Lines join two of an owner's towers or buildings.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .economy import (
    ADDONS,
    BLAST_POWER,
    BUILDINGS,
    DRILL,
    DRILL_YIELD,
    FACTORY,
    FACTORY_POWER,
    FLY_POWER,
    LINE_COST,
    LINE_POWER,
    LINE_RATE,
    LINE_REACH,
    WORKER_TRICKLE,
    MAX_WORKERS,
    MOVE_POWER,
    PART_RECIPES,
    RESOURCES,
    SHIP_CAPACITY,
    SHIP_GENERATION,
    SOLAR,
    STRIKE_POWER,
    TOWER_CAPACITY,
    TOWER_GENERATION,
    TOWER_GOAL,
    TOWER_START_POWER,
    WORKER_CAPACITY,
    WORKER_COST,
    WORKER_EVERY,
    WORKER_POWER,
    BuildingKind,
    Good,
    Power,
    add_power,
    cargo_of,
    empty_cargo,
    empty_goods,
    even_out,
    is_covered,
    level_cost,
    level_power,
    spend,
    worker_capacity,
)
from .fractal import blast_sphere, solid_leaf_at, strike_leaf
from .honeycomb import Point, cell_of_key, centre_of
from .motion import (
    DRONE_RADIUS,
    SHIP_RADIUS,
    Position,
    is_free,
    is_in_box,
    is_step_free,
    position_of,
    quantize,
    is_walk_legal,
)
from .world import BLOOM, CRYSTAL, Material, World

RULES_VERSION = 5
"""Which rules these are: a log replays the same only under its own."""

Effect = list
"""[kind, *args], as JSON."""

GameState = dict[str, Any]

DroneId = str
ShipName = str
BuildingId = str
HolderId = str
"""A power holder's name (see above)."""
Owner = str
"""The peer a colony belongs to (the one that decides what it does); a
ship is named for its owner."""
Task = str
"""What a drone is up to, for its status: seek and mine (crystal),
forage and pick (bloom), dig, home, roam, charge, courier, build."""
RESOURCE_OF: dict[Material, Good] = {CRYSTAL: "crystal", BLOOM: "bloom"}

REACH = 2.5
"""How far from a worker's centre it can strike a piece's centre."""
BUILD_REACH = 2.5
"""How near a worker must be to the middle of what it builds, wires,
charges from, or shares with (and a tower's column)."""
SHIP_REACH = 5.0
"""The same, for a ship."""
DRONE_MOVE = 1.2
"""The longest legal worker step: a walking step and a CLIMB of a slab."""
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
TOWER_SUFFIX = ".tower"
BUILD_SPOTS: tuple[Position, ...] = (
    (1.0, 0.0, 0.0),
    (-1.0, 0.0, 0.0),
    (0.0, 0.0, 1.0),
    (0.0, 0.0, -1.0),
    (0.0, 1.0, 0.0),
)
"""Where a new worker appears, from the middle of its tower's top
level: the first spot that's free."""
CUBE_RADIUS = 0.45
"""How much room a building's cube needs (just under half a cube)."""


def empty_state() -> GameState:
    return {
        "cells": {},
        "drones": {},
        "ships": {},
        "towers": {},
        "buildings": {},
        "lines": [],
        "pulses": {},
        "blasts": [],
        "gathered": {},
        "winner": None,
    }


# region making effects


def found_effect(owner: Owner, cube: Point) -> Effect:
    return ["found", owner, *cube]


def spawn_effect(drone: DroneId, owner: Owner, point: Position) -> Effect:
    return ["spawn", drone, owner, *quantize(point)]


def pulse_effect(owner: Owner) -> Effect:
    return ["pulse", owner]


def move_effect(drone: DroneId, point: Position, task: Task) -> Effect:
    return ["move", drone, *quantize(point), task]


def strike_effect(drone: DroneId, key: str, task: Task) -> Effect:
    return ["strike", drone, key, task]


def build_effect(owner: Owner, new_drone: DroneId) -> Effect:
    return ["build", owner, new_drone]


def deposit_effect(carrier: DroneId | ShipName) -> Effect:
    return ["deposit", carrier]


def erect_effect(
    drone: DroneId, kind: BuildingKind, building: BuildingId, cube: Point
) -> Effect:
    return ["erect", drone, kind, building, *cube]


def wire_effect(drone: DroneId, a: HolderId, b: HolderId) -> Effect:
    return ["wire", drone, a, b]


def charge_effect(
    carrier: DroneId | ShipName, source: HolderId, amount: Power
) -> Effect:
    return ["charge", carrier, source, amount]


def share_effect(drone: DroneId, target: HolderId, amount: Power) -> Effect:
    return ["share", drone, target, amount]


def order_effect(owner: Owner, factory: BuildingId, part: Good) -> Effect:
    return ["order", owner, factory, part]


def fit_effect(owner: Owner, drone: DroneId, addon: Good) -> Effect:
    return ["fit", owner, drone, addon]


def raise_effect(owner: Owner) -> Effect:
    return ["raise", owner]


def launch_effect(ship: ShipName, point: Position, yaw: int) -> Effect:
    return ["launch", ship, *quantize(point), yaw]


def fly_effect(ship: ShipName, point: Position, yaw: int) -> Effect:
    return ["fly", ship, *quantize(point), yaw]


def blast_effect(ship: ShipName, point: Position, tick: int) -> Effect:
    return ["blast", ship, *quantize(point), tick]


# endregion
# region reading the state


def drones_of(state: GameState, owner: Owner) -> list[DroneId]:
    return sorted(d for d, drone in state["drones"].items() if drone["owner"] == owner)


def buildings_of(
    state: GameState, owner: Owner, kind: BuildingKind | None = None
) -> list[BuildingId]:
    return sorted(
        b
        for b, building in state["buildings"].items()
        if building["owner"] == owner and kind in (None, building["kind"])
    )


def pulses_of(state: GameState, owner: Owner) -> int:
    return state["pulses"].get(owner, 0)


def tower_id(owner: Owner) -> HolderId:
    return owner + TOWER_SUFFIX


def drone_top(world: World) -> float:
    return world.spec.height


def ship_top(world: World) -> float:
    return world.spec.height + CEILING


def is_drone_free(world: World, state: GameState, point: Position) -> bool:
    return is_free(world, state, point, DRONE_RADIUS, drone_top(world))


def tower_centre(tower: dict) -> Position:
    return tower["x"] + 0.5, tower["y"] + 0.5, tower["z"] + 0.5


def tower_top(tower: dict) -> float:
    return tower["y"] + 1 + tower["levels"]


def cube_centre(thing: dict) -> Position:
    return thing["x"] + 0.5, thing["y"] + 0.5, thing["z"] + 0.5


def is_near_tower(tower: dict, point: Position, reach: float) -> bool:
    """Within `reach` of its column: across, and above or below it."""
    x, _, z = tower_centre(tower)
    across = math.hypot(point[0] - x, point[2] - z)
    low, high = tower["y"] - reach, tower_top(tower) + reach
    return across <= reach and low <= point[1] <= high


@dataclass
class Holder:
    """Something that holds power: what it is, how much it holds at most,
    whose it is, and where."""

    thing: dict
    capacity: Power
    owner: Owner
    kind: str
    """"drone", "ship", "tower", or a building kind."""


def holder_of(state: GameState, name: HolderId) -> Holder | None:
    if name in state["drones"]:
        drone = state["drones"][name]
        return Holder(drone, worker_capacity(drone), drone["owner"], "drone")
    if name in state["ships"]:
        return Holder(state["ships"][name], SHIP_CAPACITY, name, "ship")
    if name in state["buildings"]:
        building = state["buildings"][name]
        spec = BUILDINGS[building["kind"]]
        return Holder(building, spec.capacity, building["owner"], building["kind"])
    if name.endswith(TOWER_SUFFIX):
        owner = name[: -len(TOWER_SUFFIX)]
        if owner in state["towers"]:
            return Holder(state["towers"][owner], TOWER_CAPACITY, owner, "tower")
    return None


def is_near_holder(holder: Holder, point: Position, reach: float) -> bool:
    """Whether `point` is within `reach` of a holder: a tower's column, a
    building's cube, a body's centre."""
    if holder.kind == "tower":
        return is_near_tower(holder.thing, point, reach)
    if holder.kind in ("drone", "ship"):
        return math.dist(position_of(holder.thing), point) <= reach
    return math.dist(cube_centre(holder.thing), point) <= reach


def holder_centre(holder: Holder) -> Position:
    if holder.kind in ("drone", "ship"):
        return position_of(holder.thing)
    return cube_centre(holder.thing)


def carrier_of(state: GameState, name: str) -> tuple[dict, Owner, float] | None:
    """A drone or ship that carries shards: (it, its owner, its reach)."""
    if name in state["drones"]:
        drone = state["drones"][name]
        return drone, drone["owner"], BUILD_REACH
    if name in state["ships"]:
        return state["ships"][name], name, SHIP_REACH
    return None


def is_open_spot(
    world: World, state: GameState, cube: Point, kind: BuildingKind
) -> bool:
    """Whether a building of `kind` can stand in `cube`: in the world,
    empty (of the land, towers, buildings, workers and ships), on
    something solid; and a solar panel under open sky."""
    spec = world.spec
    x, y, z = cube
    if not (0 <= x < spec.width and 1 <= y < spec.height - 1 and 0 <= z < spec.depth):
        return False
    centre = (x + 0.5, y + 0.5, z + 0.5)
    if not is_free(world, state, centre, CUBE_RADIUS, spec.height):
        return False
    box = ((x, y, z), (x + 1, y + 1, z + 1))
    bodies = [*state["drones"].values(), *state["ships"].values()]
    if any(is_in_box(position_of(b), box, SHIP_RADIUS) for b in bodies):
        return False  # nothing is built on anyone
    if solid_leaf_at(world, state["cells"], (x + 0.5, y - 0.25, z + 0.5)) is None:
        return False
    if kind == SOLAR:
        return all(
            solid_leaf_at(world, state["cells"], (x + 0.5, above + 0.5, z + 0.5))
            is None
            for above in range(y + 1, spec.height)
        )
    return True


def build_spot(world: World, state: GameState, tower: dict) -> Position | None:
    """Where a tower's new worker would appear (see BUILD_SPOTS), if any
    spot is free."""
    x, _, z = tower_centre(tower)
    top = tower_top(tower) - 0.5
    for dx, dy, dz in BUILD_SPOTS:
        spot = quantize((x + dx, top + dy, z + dz))
        if is_drone_free(world, state, spot):
            return spot
    return None


def can_build_worker(state: GameState, owner: Owner) -> bool:
    """Whether a tower may build a worker now (but for room beside it)."""
    tower = state["towers"].get(owner)
    if tower is None or len(drones_of(state, owner)) >= MAX_WORKERS:
        return False
    if pulses_of(state, owner) - tower["built_at"] < WORKER_EVERY:
        return False
    return is_covered(tower, WORKER_COST) and tower["power"] >= WORKER_POWER


def lines_of(state: GameState, holder: HolderId) -> list[HolderId]:
    """What a line joins `holder` to."""
    return sorted(
        b if a == holder else a for a, b in state["lines"] if holder in (a, b)
    )


def is_drilled(drone: dict) -> bool:
    return DRILL in drone["addons"]


# endregion
# region the rules: a colony


def apply_found(world, state, owner, x, y, z) -> None:
    """A tower's base, once per owner."""
    if owner not in state["towers"]:
        tower = {"x": x, "y": y, "z": z, "levels": 0, **empty_goods()}
        tower.update(power=TOWER_START_POWER, built_at=-WORKER_EVERY)
        state["towers"][owner] = tower


def new_drone(owner: Owner, point: Position, power: Power) -> dict:
    x, y, z = point
    return {
        "x": x,
        "y": y,
        "z": z,
        "owner": owner,
        **empty_cargo(),
        "power": power,
        "addons": [],
        "task": "roam",
    }


def apply_spawn(world, state, drone, owner, x, y, z) -> None:
    """A colony's first worker, once, and full."""
    if drones_of(state, owner) or drone in state["drones"]:
        return
    if is_drone_free(world, state, (x, y, z)):
        state["drones"][drone] = new_drone(owner, (x, y, z), WORKER_CAPACITY)


def apply_pulse(world, state, owner) -> None:
    """A second of a colony's time: its tower, panels and workers
    generate, its ship charges, its lines even out, and its factories work."""
    state["pulses"][owner] = pulses_of(state, owner) + 1
    tower = state["towers"].get(owner)
    if tower is not None:
        add_power(tower, TOWER_GENERATION, TOWER_CAPACITY)
    if owner in state["ships"]:
        add_power(state["ships"][owner], SHIP_GENERATION, SHIP_CAPACITY)
    for name in drones_of(state, owner):
        found = state["drones"][name]
        add_power(found, WORKER_TRICKLE, worker_capacity(found))
    for name in buildings_of(state, owner):
        building = state["buildings"][name]
        spec = BUILDINGS[building["kind"]]
        add_power(building, spec.generation, spec.capacity)
    for a, b in state["lines"]:
        ends = holder_of(state, a), holder_of(state, b)
        if None not in ends and ends[0].owner == owner:
            even_out(
                ends[0].thing,
                ends[0].capacity,
                ends[1].thing,
                ends[1].capacity,
                LINE_RATE,
            )
    for name in buildings_of(state, owner, FACTORY):
        work_factory(state, owner, state["buildings"][name])


def work_factory(state: GameState, owner: Owner, factory: dict) -> None:
    """A pulse of work on what a factory makes, if it has the power; the
    part goes into its colony's bank when it's done."""
    part = factory["making"]
    if part is None or factory["power"] < FACTORY_POWER:
        return
    factory["power"] -= FACTORY_POWER
    factory["progress"] += 1
    if factory["progress"] >= PART_RECIPES[part].pulses:
        state["towers"][owner][part] += 1
        factory.update(making=None, progress=0)


def apply_build(world, state, owner, drone) -> None:
    """A tower builds a worker beside its top: resources from its bank,
    power from itself, and not sooner than WORKER_EVERY pulses after the
    last."""
    if drone in state["drones"] or not str(drone).startswith(owner + "."):
        return
    if not can_build_worker(state, owner):
        return
    tower = state["towers"][owner]
    spot = build_spot(world, state, tower)
    if spot is not None:
        spend(tower, WORKER_COST)
        tower["power"] -= WORKER_POWER
        tower["built_at"] = pulses_of(state, owner)
        state["drones"][drone] = new_drone(owner, spot, WORKER_POWER)


def apply_order(world, state, owner, factory_name, part) -> None:
    """An idle factory starts on a part, taking its goods from the bank."""
    factory = state["buildings"].get(factory_name)
    tower = state["towers"].get(owner)
    recipe = PART_RECIPES.get(part)
    if factory is None or tower is None or recipe is None:
        return
    if factory["owner"] != owner or factory["kind"] != FACTORY or factory["making"]:
        return
    if is_covered(tower, recipe.cost):
        spend(tower, recipe.cost)
        factory.update(making=part, progress=0)


def apply_fit(world, state, owner, drone_name, addon) -> None:
    """A tower fits an add-on from its bank to a worker beside it."""
    drone = state["drones"].get(drone_name)
    tower = state["towers"].get(owner)
    if drone is None or tower is None or drone["owner"] != owner:
        return
    if addon not in ADDONS or addon in drone["addons"] or tower[addon] < 1:
        return
    if is_near_tower(tower, position_of(drone), BUILD_REACH):
        tower[addon] -= 1
        drone["addons"] = sorted([*drone["addons"], addon])


def apply_raise(world, state, owner) -> None:
    """A tower gains a level, of segments and crystal from its bank and
    its own power; the first to TOWER_GOAL wins."""
    tower = state["towers"].get(owner)
    if tower is None or tower["levels"] >= TOWER_GOAL:
        return
    levels = tower["levels"]
    if not is_covered(tower, level_cost(levels)) or tower["power"] < level_power(
        levels
    ):
        return
    spend(tower, level_cost(levels))
    tower["power"] -= level_power(levels)
    tower["levels"] += 1
    if tower["levels"] >= TOWER_GOAL and state["winner"] is None:
        state["winner"] = owner


# endregion
# region the rules: workers


def apply_move(world, state, drone, x, y, z, task) -> None:
    found = state["drones"].get(drone)
    if not found or found["power"] < MOVE_POWER:
        return
    here = position_of(found)
    if is_walk_legal(
        world, state, here, (x, y, z), DRONE_RADIUS, drone_top(world), DRONE_MOVE
    ):
        found.update(x=x, y=y, z=z, task=str(task))
        found["power"] -= MOVE_POWER


def apply_strike(world, state, drone, key, task) -> None:
    """Breaks the piece if it's in reach: split, or gathered."""
    found = state["drones"].get(drone)
    if not found or found["power"] < STRIKE_POWER:
        return
    cell = cell_of_key(key)
    if math.dist(position_of(found), centre_of(cell)) > REACH:
        return
    found["task"] = str(task)
    found["power"] -= STRIKE_POWER
    resource = RESOURCE_OF.get(strike_leaf(world, state["cells"], cell))
    if resource is not None:
        shards = DRILL_YIELD if is_drilled(found) else 1
        gather(state, found, found["owner"], resource, shards)


def gather(
    state: GameState, carrier: dict, owner: Owner, resource: Good, shards: int
) -> None:
    carrier[resource] += shards
    totals = state["gathered"].setdefault(owner, empty_cargo())
    totals[resource] += shards


def apply_deposit(world, state, carrier_name) -> None:
    """A carrier's shards into its tower's bank."""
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


def apply_erect(world, state, drone, kind, building, x, y, z) -> None:
    """A worker raises a building beside it: goods from its colony's
    bank, power from itself."""
    found = state["drones"].get(drone)
    spec = BUILDINGS.get(kind)
    if found is None or spec is None:
        return
    owner = found["owner"]
    tower = state["towers"].get(owner)
    if tower is None or building in state["buildings"]:
        return
    if not str(building).startswith(owner + "."):
        return
    cube = (int(x), int(y), int(z))
    centre = (cube[0] + 0.5, cube[1] + 0.5, cube[2] + 0.5)
    if math.dist(position_of(found), centre) > BUILD_REACH:
        return
    if not is_covered(tower, spec.cost) or found["power"] < spec.power:
        return
    if not is_open_spot(world, state, cube, kind):
        return
    spend(tower, spec.cost)
    found["power"] -= spec.power
    found["task"] = "build"
    made = {"kind": kind, "owner": owner, "x": cube[0], "y": cube[1], "z": cube[2]}
    made["power"] = 0
    if kind == FACTORY:
        made.update(making=None, progress=0)
    state["buildings"][building] = made


def apply_wire(world, state, drone, a, b) -> None:
    """A worker strings a power line between two of its colony's towers
    or buildings, near enough each other, standing by one of them."""
    found = state["drones"].get(drone)
    if found is None or a == b:
        return
    ends = holder_of(state, a), holder_of(state, b)
    owner = found["owner"]
    if None in ends or any(
        e.owner != owner or e.kind in ("drone", "ship") for e in ends
    ):
        return
    pair = sorted([a, b])
    if pair in state["lines"]:
        return
    if math.dist(holder_centre(ends[0]), holder_centre(ends[1])) > LINE_REACH:
        return
    here = position_of(found)
    if not any(is_near_holder(e, here, BUILD_REACH) for e in ends):
        return
    tower = state["towers"].get(owner)
    if tower is None or not is_covered(tower, LINE_COST) or found["power"] < LINE_POWER:
        return
    spend(tower, LINE_COST)
    found["power"] -= LINE_POWER
    found["task"] = "build"
    state["lines"] = sorted([*state["lines"], pair])


def apply_charge(world, state, carrier_name, source_name, amount) -> None:
    """A carrier takes up to `amount` from one of its colony's towers or
    buildings beside it, as far as that holds and it has room for."""
    carrier = holder_of(state, carrier_name)
    source = holder_of(state, source_name)
    if carrier is None or source is None or carrier.kind not in ("drone", "ship"):
        return
    if source.kind in ("drone", "ship") or source.owner != carrier.owner:
        return
    reach = SHIP_REACH if carrier.kind == "ship" else BUILD_REACH
    if not isinstance(amount, int) or not is_near_holder(
        source, position_of(carrier.thing), reach
    ):
        return
    room = carrier.capacity - carrier.thing["power"]
    amount = min(amount, source.thing["power"], room)
    if amount > 0:
        source.thing["power"] -= amount
        carrier.thing["power"] += amount
        if carrier.kind == "drone":
            carrier.thing["task"] = "charge"


def apply_share(world, state, drone, target_name, amount) -> None:
    """A worker gives some of its power to anything of its colony's
    beside it: another worker, its ship, its tower, a building."""
    giver = state["drones"].get(drone)
    target = holder_of(state, target_name)
    if giver is None or target is None or target_name == drone:
        return
    if target.owner != giver["owner"] or not isinstance(amount, int):
        return
    if not is_near_holder(target, position_of(giver), BUILD_REACH):
        return
    amount = min(amount, giver["power"], target.capacity - target.thing["power"])
    if amount > 0:
        giver["power"] -= amount
        target.thing["power"] += amount
        giver["task"] = "courier"


# endregion
# region the rules: ships


def apply_launch(world, state, ship, x, y, z, yaw) -> None:
    if ship not in state["ships"] and is_free(
        world, state, (x, y, z), SHIP_RADIUS, ship_top(world)
    ):
        state["ships"][ship] = {"x": x, "y": y, "z": z, "yaw": yaw % 360}
        state["ships"][ship].update(empty_cargo(), power=SHIP_CAPACITY)


def apply_fly(world, state, ship, x, y, z, yaw) -> None:
    found = state["ships"].get(ship)
    if not found or found["power"] < FLY_POWER:
        return
    here = position_of(found)
    if is_step_free(
        world, state, here, (x, y, z), SHIP_RADIUS, ship_top(world), SHIP_MOVE
    ):
        found.update(x=x, y=y, z=z, yaw=yaw % 360)
        found["power"] -= FLY_POWER


def apply_blast(world, state, ship, x, y, z, tick) -> None:
    """Breaks the land in a sphere; the ore it takes is gathered."""
    found = state["ships"].get(ship)
    if not found or found["power"] < BLAST_POWER:
        return
    if math.dist(position_of(found), (x, y, z)) > BLAST_REACH:
        return
    found["power"] -= BLAST_POWER
    taken = blast_sphere(world, state["cells"], (x, y, z), BLAST_RADIUS)
    for material, resource in RESOURCE_OF.items():
        shards = int(taken.get(material, 0.0) * BLAST_YIELD)
        if shards:
            gather(state, found, ship, resource, shards)
    state["blasts"] = [*state["blasts"], [x, y, z, tick]][-BLASTS_KEPT:]


# endregion
# region applying


RULES: dict[str, Callable[..., None]] = {
    "found": apply_found,
    "spawn": apply_spawn,
    "pulse": apply_pulse,
    "move": apply_move,
    "strike": apply_strike,
    "build": apply_build,
    "deposit": apply_deposit,
    "erect": apply_erect,
    "wire": apply_wire,
    "charge": apply_charge,
    "share": apply_share,
    "order": apply_order,
    "fit": apply_fit,
    "raise": apply_raise,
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
        except (TypeError, ValueError, KeyError, AttributeError):
            pass  # malformed: from a newer peer, or a broken one
    return state


def apply_effect_to_copy(world: World, state: GameState, effect: Effect) -> GameState:
    """`apply_effect` without changing `state`: what Versioned expects."""
    return apply_effect(world, copy.deepcopy(state), effect)


# endregion
