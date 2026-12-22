"""Bots: what a bot wants to do next, decided by the peer that owns it.

A bot's brain runs only on its owner; the others just replay the effects
it writes. It reads the owner's replica, so it may act on news that is a
little old; the rules (effects.py) drop whatever isn't legal any more.

Each step a bot does one thing, the first that applies:

    build   with BUILD_COST ore, and room beside it: a new bot
    mine    ore beside it
    seek    the nearest ore within SIGHT, digging through rock to it
    roam    on along its heading through open ground, turning now and
            then, and at rock: bots dig only for ore, so the caves last

A bot's heading is its owner's memory, not part of the game state: no
other peer needs it.
"""

from __future__ import annotations

import random
from collections import deque

from .effects import (
    BUILD_COST,
    BotId,
    Effect,
    GameState,
    bots_of,
    build_effect,
    cell_of_thing,
    is_open,
    mine_effect,
    move_effect,
    occupied_cells,
)
from .world import (
    BEDROCK,
    DIGGABLE,
    EMPTY,
    ORE,
    STEPS,
    Cell,
    WorldMap,
    neighbours_of,
    tile_at,
)

SIGHT = 10
"""How many steps away a bot looks for ore."""
MAX_BOTS_PER_OWNER = 16
TURN_CHANCE = 0.08
"""Each roaming step, the chance of picking a new heading."""

Heading = Cell
"""A unit step: (1, 0), (0, -1), ..."""


def choose_heading(rng: random.Random, heading: Heading | None) -> Heading:
    """The same heading, mostly; now and then (or with none) a new one."""
    if heading is None or rng.random() < TURN_CHANCE:
        return rng.choice(STEPS)
    return heading


def step_toward(world: WorldMap, state: GameState, bot: BotId, cell: Cell) -> Effect:
    """Move onto the cell, or dig it first."""
    if tile_at(world, state["tiles"], cell) in DIGGABLE:
        return mine_effect(bot, cell)
    return move_effect(bot, cell)


def find_first_step_to_ore(
    world: WorldMap, state: GameState, start: Cell, occupied: set[Cell]
) -> Cell | None:
    """The first step on a shortest path to the nearest ore within SIGHT.
    Paths go through rock (a bot digs) but not bedrock or other bots."""
    first: dict[Cell, Cell | None] = {start: None}
    queue = deque([(start, 0)])
    while queue:
        cell, distance = queue.popleft()
        if cell != start and tile_at(world, state["tiles"], cell) == ORE:
            return first[cell]
        if distance == SIGHT:
            continue
        for near in neighbours_of(cell):
            if near in first or tile_at(world, state["tiles"], near) == BEDROCK:
                continue
            if near in occupied:
                continue
            first[near] = near if cell == start else first[cell]
            queue.append((near, distance + 1))
    return None


def decide_bot_effect(
    world: WorldMap,
    state: GameState,
    bot: BotId,
    new_bot: BotId,
    heading: Heading,
) -> Effect | None:
    """What `bot` does next. `new_bot` names a bot it would build, and
    `heading` is where it roams when no ore is in sight."""
    found = state["bots"].get(bot)
    if found is None:
        return None
    here = cell_of_thing(found)
    around = list(neighbours_of(here))
    can_build = len(bots_of(state, found["owner"])) < MAX_BOTS_PER_OWNER
    if found["ore"] >= BUILD_COST and can_build:
        room = [c for c in around if is_open(world, state, c)]
        if room:
            return build_effect(bot, new_bot, room[0])
    for cell in around:
        if tile_at(world, state["tiles"], cell) == ORE:
            return mine_effect(bot, cell)
    occupied = occupied_cells(state)
    step = find_first_step_to_ore(world, state, here, occupied)
    if step is not None:
        return step_toward(world, state, bot, step)
    ahead = (here[0] + heading[0], here[1] + heading[1])
    if tile_at(world, state["tiles"], ahead) != EMPTY or ahead in occupied:
        return None
    return move_effect(bot, ahead)
