"""Effects: everything that goes into the shared log, and the rules that
apply it.

An effect is a JSON list: a control input from a player (`fly`, `blast`),
a world effect from a bot (`spawn`, `move`, `mine`, `build`), or the
world's own (`grow`: ore crystallizing in rock, so mining never ends). It names
what it wants, not the result: `["mine", "bot-1.0", 12, 7]`, not "ore +1".
Every peer replays the same effects in the same order, and an effect that
isn't legal any more when it applies (the tile was mined first, the cell
is taken) changes nothing. So two bots mining one tile at once agree on
who got it, on every peer.

    GameState    {"tiles": {...}, "bots": {...}, "ships": {...},
                  "blasts": [...], "mined": {...}}
    apply_effect(world, state, effect)   the rules; changes `state`
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

from .world import (
    DIGGABLE,
    EMPTY,
    ORE,
    ROCK,
    Cell,
    WorldMap,
    cell_key,
    is_adjacent,
    tile_at,
)

Effect = list
"""[kind, *args], as JSON."""

GameState = dict[str, Any]
"""tiles: {"x,y": tile} overrides of the map; bots: {id: {x, y, owner,
ore}}; ships: {name: {x, y}}; blasts: the latest [x, y, tick]; mined:
{owner: ore mined}."""

BotId = str
ShipName = str
Owner = str
"""The peer a bot belongs to: the one that decides what it does."""

BUILD_COST = 5
"""Ore a bot spends to build another bot."""
BLAST_RADIUS = 2
BLAST_REACH = 8
"""How far from its ship a blast can land."""
BLASTS_KEPT = 8


def empty_state() -> GameState:
    return {"tiles": {}, "bots": {}, "ships": {}, "blasts": [], "mined": {}}


# ===================================================================
# Making effects
# ===================================================================


def spawn_effect(bot: BotId, owner: Owner, cell: Cell) -> Effect:
    return ["spawn", bot, owner, *cell]


def move_effect(bot: BotId, cell: Cell) -> Effect:
    return ["move", bot, *cell]


def mine_effect(bot: BotId, cell: Cell) -> Effect:
    return ["mine", bot, *cell]


def build_effect(bot: BotId, new_bot: BotId, cell: Cell) -> Effect:
    return ["build", bot, new_bot, *cell]


def launch_effect(ship: ShipName, cell: Cell) -> Effect:
    return ["launch", ship, *cell]


def fly_effect(ship: ShipName, cell: Cell) -> Effect:
    return ["fly", ship, *cell]


def blast_effect(ship: ShipName, cell: Cell, tick: int) -> Effect:
    return ["blast", ship, *cell, tick]


def grow_effect(cell: Cell) -> Effect:
    return ["grow", *cell]


# ===================================================================
# Reading the state
# ===================================================================


def cell_of_thing(thing: dict) -> Cell:
    return thing["x"], thing["y"]


def occupied_cells(state: GameState) -> set[Cell]:
    """The cells bots stand on."""
    return {cell_of_thing(b) for b in state["bots"].values()}


def is_bot_at(state: GameState, cell: Cell) -> bool:
    return any(cell_of_thing(b) == cell for b in state["bots"].values())


def is_open(world: WorldMap, state: GameState, cell: Cell) -> bool:
    """Empty ground with no bot on it."""
    return tile_at(world, state["tiles"], cell) == EMPTY and not is_bot_at(state, cell)


def bots_of(state: GameState, owner: Owner) -> list[BotId]:
    return sorted(b for b, bot in state["bots"].items() if bot["owner"] == owner)


# ===================================================================
# The rules
# ===================================================================


def apply_spawn(world, state, bot, owner, x, y) -> None:
    if bot not in state["bots"] and is_open(world, state, (x, y)):
        state["bots"][bot] = {"x": x, "y": y, "owner": owner, "ore": 0}


def apply_move(world, state, bot, x, y) -> None:
    found = state["bots"].get(bot)
    if found and is_adjacent(cell_of_thing(found), (x, y)):
        if is_open(world, state, (x, y)):
            found["x"], found["y"] = x, y


def apply_mine(world, state, bot, x, y) -> None:
    found = state["bots"].get(bot)
    if not found or not is_adjacent(cell_of_thing(found), (x, y)):
        return
    tile = tile_at(world, state["tiles"], (x, y))
    if tile not in DIGGABLE:
        return
    state["tiles"][cell_key((x, y))] = EMPTY
    if tile == ORE:
        found["ore"] += 1
        owner = found["owner"]
        state["mined"][owner] = state["mined"].get(owner, 0) + 1


def apply_build(world, state, bot, new_bot, x, y) -> None:
    found = state["bots"].get(bot)
    if not found or found["ore"] < BUILD_COST or new_bot in state["bots"]:
        return
    if is_adjacent(cell_of_thing(found), (x, y)) and is_open(world, state, (x, y)):
        found["ore"] -= BUILD_COST
        state["bots"][new_bot] = {"x": x, "y": y, "owner": found["owner"], "ore": 0}


def apply_launch(world, state, ship, x, y) -> None:
    if ship not in state["ships"]:
        state["ships"][ship] = {"x": x, "y": y}


def apply_fly(world, state, ship, x, y) -> None:
    """Ships fly over everything, one cell a step, inside the map."""
    found = state["ships"].get(ship)
    inside = 0 < x < world.width - 1 and 0 < y < world.height - 1
    if found and inside and is_adjacent(cell_of_thing(found), (x, y)):
        found["x"], found["y"] = x, y


def apply_blast(world, state, ship, x, y, tick) -> None:
    """Clears every diggable tile within BLAST_RADIUS of (x, y)."""
    found = state["ships"].get(ship)
    if not found:
        return
    sx, sy = cell_of_thing(found)
    if (sx - x) ** 2 + (sy - y) ** 2 > BLAST_REACH**2:
        return
    for dy in range(-BLAST_RADIUS, BLAST_RADIUS + 1):
        for dx in range(-BLAST_RADIUS, BLAST_RADIUS + 1):
            cell = (x + dx, y + dy)
            if dx * dx + dy * dy > BLAST_RADIUS**2:
                continue
            if tile_at(world, state["tiles"], cell) in DIGGABLE:
                state["tiles"][cell_key(cell)] = EMPTY
    state["blasts"] = [*state["blasts"], [x, y, tick]][-BLASTS_KEPT:]


def apply_grow(world, state, x, y) -> None:
    """Ore crystallizes in rock: the world's own effect."""
    if tile_at(world, state["tiles"], (x, y)) == ROCK:
        state["tiles"][cell_key((x, y))] = ORE


RULES: dict[str, Callable[..., None]] = {
    "spawn": apply_spawn,
    "move": apply_move,
    "mine": apply_mine,
    "build": apply_build,
    "launch": apply_launch,
    "fly": apply_fly,
    "blast": apply_blast,
    "grow": apply_grow,
}


def apply_effect(world: WorldMap, state: GameState, effect: Effect) -> GameState:
    """Applies one effect to `state`, in place, and returns it. An unknown
    or illegal effect changes nothing (a newer peer's effect, say)."""
    kind, *args = effect
    rule = RULES.get(kind)
    if rule is not None:
        rule(world, state, *args)
    return state


def apply_effect_to_copy(
    world: WorldMap, state: GameState, effect: Effect
) -> GameState:
    """`apply_effect` without changing `state`: what Versioned expects."""
    return apply_effect(world, copy.deepcopy(state), effect)
