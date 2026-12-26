"""Economy: the goods, parts, buildings and power the rules trade in.

Pure data and the arithmetic on it; the rules that use it are in
effects.py.

    goods      what a colony's bank (at its tower) holds: the resources
               its carriers gather (crystal, bloom), and the parts its
               factories make (segments, cells, and the add-ons batteries
               and drills)
    power      what every worker, ship, tower and building holds, up to
               its capacity. Doing anything spends it: a worker's move or
               strike, a ship's flight or blast, a building's erection, a
               factory's work. Towers and solar panels generate it, once a
               pulse; ships charge themselves slowly. Workers carry it
               (charge at one holder, share with another), and power lines
               even it out between the buildings they join, once a pulse.
    pulse      a colony's clock: one a second, written by its peer

The steps to a tower level: gather crystal and bloom; a factory makes
segments of them (and power); the tower spends segments, crystal and
power on the level.
"""

from __future__ import annotations

from dataclasses import dataclass

# region goods

Good = str
CRYSTAL_SHARDS: Good = "crystal"
BLOOM_SHARDS: Good = "bloom"
RESOURCES: tuple[Good, ...] = (CRYSTAL_SHARDS, BLOOM_SHARDS)
"""What carriers gather, and carry home."""
SEGMENT: Good = "segment"
"""A tower part: levels are built of them."""
CELL: Good = "cell"
"""A solar part: a panel is built of one."""
BATTERY: Good = "battery"
"""A worker add-on: doubles what it holds."""
DRILL: Good = "drill"
"""A worker add-on: each piece it gathers counts twice."""
ADDONS: tuple[Good, ...] = (BATTERY, DRILL)
PARTS: tuple[Good, ...] = (SEGMENT, CELL, *ADDONS)
GOODS: tuple[Good, ...] = (*RESOURCES, *PARTS)
Cost = dict[Good, int]
"""Goods of each kind (any left out: none)."""


def empty_goods() -> dict[Good, int]:
    return {g: 0 for g in GOODS}


def empty_cargo() -> dict[Good, int]:
    return {r: 0 for r in RESOURCES}


def is_covered(holder: dict, cost: Cost) -> bool:
    """Whether a bank (or a carrier) holds at least `cost`."""
    return all(holder.get(g, 0) >= n for g, n in cost.items())


def spend(holder: dict, cost: Cost) -> None:
    for g, n in cost.items():
        holder[g] -= n


def lacking(holder: dict, cost: Cost) -> Cost:
    """What a holder lacks of `cost` (only what it lacks)."""
    return {g: n - holder.get(g, 0) for g, n in cost.items() if holder.get(g, 0) < n}


def cargo_of(carrier: dict) -> int:
    """All the shards a carrier holds."""
    return sum(carrier[r] for r in RESOURCES)


# endregion
# region power

Power = int
MOVE_POWER: Power = 1
STRIKE_POWER: Power = 1
FLY_POWER: Power = 1
BLAST_POWER: Power = 40

WORKER_CAPACITY: Power = 600
WORKER_TRICKLE: Power = 1
"""What a worker's own small cell gives it a pulse: enough to crawl home."""
BATTERY_CAPACITY: Power = 600
"""What a battery adds to a worker's capacity."""
SHIP_CAPACITY: Power = 1500
SHIP_GENERATION: Power = 2
TOWER_CAPACITY: Power = 1000
TOWER_GENERATION: Power = 10
"""About what two busy workers spend."""
TOWER_START_POWER: Power = 500

LINE_COST: Cost = {CRYSTAL_SHARDS: 4}
LINE_POWER: Power = 10
"""What a worker spends stringing a line."""
LINE_REACH = 10.0
"""The longest line, between the middles of what it joins."""
LINE_RATE: Power = 12
"""The most power a line moves in a pulse."""


def add_power(holder: dict, amount: Power, capacity: Power) -> Power:
    """Adds up to `amount`, to capacity; returns what was added."""
    added = max(0, min(amount, capacity - holder["power"]))
    holder["power"] += added
    return added


def worker_capacity(drone: dict) -> Power:
    return WORKER_CAPACITY + (BATTERY_CAPACITY if BATTERY in drone["addons"] else 0)


def even_out(a: dict, cap_a: Power, b: dict, cap_b: Power, rate: Power) -> Power:
    """Moves power along a line toward the same share of capacity at both
    ends, at most `rate`. Returns what moved from `a` to `b` (negative:
    from `b` to `a`)."""
    total = a["power"] + b["power"]
    target_a = total * cap_a // (cap_a + cap_b)
    moved = max(-rate, min(rate, a["power"] - target_a))
    moved = min(moved, cap_b - b["power"]) if moved > 0 else moved
    moved = max(moved, -(cap_a - a["power"])) if moved < 0 else moved
    a["power"] -= moved
    b["power"] += moved
    return moved


# endregion
# region buildings and parts

BuildingKind = str
SOLAR: BuildingKind = "solar"
FACTORY: BuildingKind = "factory"


@dataclass(frozen=True)
class BuildingSpec:
    """What a kind of building costs, holds, and makes.

    Attributes:
        cost: Goods from its colony's bank.
        power: Power its builder spends.
        capacity: The most power it holds.
        generation: Power it makes each pulse.
    """

    cost: Cost
    power: Power
    capacity: Power
    generation: Power


BUILDINGS: dict[BuildingKind, BuildingSpec] = {
    SOLAR: BuildingSpec({CELL: 1, CRYSTAL_SHARDS: 6}, 30, 120, 8),
    FACTORY: BuildingSpec({CRYSTAL_SHARDS: 40, BLOOM_SHARDS: 20}, 60, 240, 0),
}


@dataclass(frozen=True)
class PartRecipe:
    """What a factory takes to make a part: goods, then `pulses` of work
    at FACTORY_POWER a pulse."""

    cost: Cost
    pulses: int


PART_RECIPES: dict[Good, PartRecipe] = {
    SEGMENT: PartRecipe({CRYSTAL_SHARDS: 12, BLOOM_SHARDS: 6}, 4),
    CELL: PartRecipe({CRYSTAL_SHARDS: 8, BLOOM_SHARDS: 4}, 3),
    BATTERY: PartRecipe({CRYSTAL_SHARDS: 16, BLOOM_SHARDS: 4}, 5),
    DRILL: PartRecipe({CRYSTAL_SHARDS: 20, BLOOM_SHARDS: 6}, 5),
}
FACTORY_POWER: Power = 4
"""What a factory spends on each pulse of work."""

# endregion
# region workers and towers

WORKER_COST: Cost = {CRYSTAL_SHARDS: 30, BLOOM_SHARDS: 10}
WORKER_POWER: Power = 200
"""What a tower gives a new worker, from its own power."""
WORKER_EVERY = 25
"""Pulses (seconds) between a tower's workers."""
MAX_WORKERS = 8
DRILL_YIELD = 2
"""Shards a drilled piece gathers."""
TOWER_GOAL = 12


def level_cost(levels: int) -> Cost:
    """The goods the next level takes, on a tower `levels` high."""
    return {SEGMENT: 1 + levels // 3, CRYSTAL_SHARDS: 10 + 4 * levels}


def level_power(levels: int) -> Power:
    """The power the next level takes, from the tower."""
    return 40 + 10 * levels


def expand_parts(cost: Cost) -> Cost:
    """A cost with each part replaced by what a factory makes it of: the
    resources a colony must gather for it."""
    resources: Cost = {}
    for good, count in cost.items():
        recipe = PART_RECIPES.get(good)
        for r, n in (recipe.cost.items() if recipe else [(good, 1)]):
            resources[r] = resources.get(r, 0) + n * count
    return resources


# endregion
