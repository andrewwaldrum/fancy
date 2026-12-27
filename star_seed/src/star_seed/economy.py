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

from .config import ECONOMY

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


def add_power(holder: dict, amount: Power, capacity: Power) -> Power:
    """Adds up to `amount`, to capacity; returns what was added."""
    added = max(0, min(amount, capacity - holder["power"]))
    holder["power"] += added
    return added


def worker_capacity(drone: dict) -> Power:
    return ECONOMY.worker_capacity + (
        ECONOMY.battery_capacity if BATTERY in drone["addons"] else 0
    )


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


# endregion
# region workers and towers


def level_cost(levels: int) -> Cost:
    """The goods the next level takes, on a tower `levels` high."""
    first_segments, every = ECONOMY.level_segments
    first_crystal, more_crystal = ECONOMY.level_crystal
    return {
        SEGMENT: first_segments + levels // every,
        CRYSTAL_SHARDS: first_crystal + more_crystal * levels,
    }


def level_power(levels: int) -> Power:
    """The power the next level takes, from the tower."""
    first, more = ECONOMY.level_power
    return first + more * levels


def expand_parts(cost: Cost) -> Cost:
    """A cost with each part replaced by what a factory makes it of: the
    resources a colony must gather for it."""
    resources: Cost = {}
    for good, count in cost.items():
        recipe = ECONOMY.part_recipes.get(good)
        for r, n in (recipe.cost.items() if recipe else [(good, 1)]):
            resources[r] = resources.get(r, 0) + n * count
    return resources


# endregion
