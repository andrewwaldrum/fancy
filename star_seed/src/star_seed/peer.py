"""Peer: one headless game instance.

A peer holds its own replica of the shared log (a Ledger), and writes to
it only what it is the authority for: its player's control inputs, its
colony's pulse (its clock, once a second), and what its colony's tower
and bots decide on. Everything else arrives by sync. Every peer runs a
colony, playing its strategy (plans.py); a peer that flies a ship has one
too, for a player to take the controls of. Nothing here draws or talks to
the network: a view is rendered from a peer's state (render.py), and
peers are linked in one process (session.py) or over HTTP (net.py,
process.py).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any

from .bots import (
    GATHERING,
    ColonyMemory,
    assign_jobs,
    choose_heading,
    decide_bot_effect,
    is_wandering,
    note_progress,
    roam,
    find_start_cube,
)
from .controls import ship_effects
from .effects import (
    bots_of,
    found_effect,
    launch_effect,
    pulse_effect,
    spawn_effect,
)
from .honeycomb import Point
from .ledger import Journal, Ledger
from .motion import position_of
from .plans import Strategy, decide_colony_effects, strategy_of_text
from .plans import wanted_resources
from .store import make_ledger
from .noise import hash_ints
from .players import PeerName, player_number
from .world import Column, World, pick_spawn, spawn_columns
from .config import CONTROLS, PLANS, RUNTIME

Message = dict[str, Any]
"""A player's control input (see controls.py)."""


@dataclass
class Peer:
    name: PeerName
    world: World
    ledger: Ledger
    rng: random.Random
    flies_ship: bool
    """It has a ship, for a player."""
    strategy: Strategy
    inputs: list[Message] = field(default_factory=list)
    """Control inputs waiting for the next tick."""
    memory: ColonyMemory = field(default_factory=ColonyMemory)
    """Its colony's memory: headings, where it means to build."""
    tick: int = 0


def make_peer(
    name: PeerName,
    world: World,
    flies_ship: bool,
    journal: Journal | None = None,
    strategy: str | None = None,
) -> Peer:
    rng = random.Random(f"{world.spec.seed}:{name}")
    ledger = make_ledger(world, name, journal)
    return Peer(
        name,
        world,
        ledger,
        rng,
        flies_ship,
        strategy_of_text(strategy or PLANS.default_strategy),
    )


def next_bot_name(peer: Peer) -> str:
    """A name no bot of this peer has had: one past the highest."""
    numbers = [int(d.rsplit(".", 1)[1]) for d in bots_of(peer.ledger.state, peer.name)]
    return f"{peer.name}.{max(numbers, default=-1) + 1}"


def start_column(world: World, name: PeerName) -> Column:
    """Where a peer starts: its place among the players' starts (see
    world.spawn_columns), or, for a name that isn't a player's, a start of
    its own picked from its name."""
    number = player_number(name)
    if number is None:
        return pick_spawn(world.spec, 1000 + hash_ints(0, *name.encode()) % 10**6, [])
    return spawn_columns(world, number + 1)[number]


def rival_column(world: World, name: PeerName) -> Column:
    """Another player's start for a peer to face: the next player's for
    you, yours for the rest."""
    return spawn_columns(world, 2)[1 if player_number(name) == 0 else 0]


def yaw_toward(cube: Point, column: Column) -> int:
    """The heading (15 degree steps) from a cube to a column."""
    dx, dz = column[0] + 0.5 - cube[0], column[1] + 0.5 - cube[2]
    return int(round(math.degrees(math.atan2(dx, -dz)) / 15) * 15) % 360


def start_peer(peer: Peer) -> None:
    """Its tower, its first bot, and its ship, unless it has them (a
    resumed game)."""
    world, column = peer.world, start_column(peer.world, peer.name)
    if peer.name not in peer.ledger.state["towers"]:
        base = find_start_cube(world, peer.ledger.state, column)
        peer.ledger.write(found_effect(peer.name, base))
    tower = peer.ledger.state["towers"][peer.name]
    if not bots_of(peer.ledger.state, peer.name):
        x, y, z = find_start_cube(world, peer.ledger.state, column)
        point = (x + 0.5, y + 0.5, z + 0.5)
        peer.ledger.write(spawn_effect(next_bot_name(peer), peer.name, point))
    if peer.flies_ship and peer.name not in peer.ledger.state["ships"]:
        x, y, z = tower["x"], tower["y"], tower["z"]
        above = (x + 0.5, y + 1.5 + CONTROLS.ship_altitude, z + 0.5)
        yaw = yaw_toward((x, y, z), rival_column(world, peer.name))
        peer.ledger.write(launch_effect(peer.name, above, yaw))


def queue_input(peer: Peer, message: Message) -> None:
    peer.inputs.append(message)


def step_bots(peer: Peer) -> None:
    """Each bot's next action, by the jobs its colony hands out."""
    state, name = peer.ledger.state, peer.name
    jobs = assign_jobs(peer.world, state, name, peer.strategy, peer.memory)
    wanted = wanted_resources(state, name, peer.strategy)
    for bot in bots_of(state, name):
        headings = peer.memory.headings
        heading = choose_heading(peer.rng, headings.get(bot))
        state = peer.ledger.state
        here = position_of(state["bots"][bot])
        if is_wandering(peer.memory, bot):
            effect = roam(peer.world, state, peer.memory.paths, bot, here, heading)
        else:
            job = jobs.get(bot, GATHERING)
            effect = decide_bot_effect(
                peer.world, state, peer.memory.paths, bot, job, wanted, heading
            )
        note_progress(peer.memory, bot, here, effect)
        if effect is None:
            heading = choose_heading(peer.rng, None)  # blocked: turn
        headings[bot] = heading
        if effect is not None:
            peer.ledger.write(effect)


def step_peer(peer: Peer) -> None:
    """One tick: the queued inputs as effects (read against the state as
    it is now); each second its colony's pulse; and every RUNTIME.bot_step_every
    ticks its bots act, then its tower."""
    peer.tick += 1
    for message in peer.inputs:
        state = peer.ledger.state
        for effect in ship_effects(peer.world, state, peer.name, message, peer.tick):
            peer.ledger.write(effect)
    peer.inputs.clear()
    if peer.tick % RUNTIME.ticks_per_second == 0:
        peer.ledger.write(pulse_effect(peer.name))
    if peer.tick % RUNTIME.bot_step_every:
        return
    step_bots(peer)
    for effect in decide_colony_effects(
        peer.world, peer.ledger.state, peer.name, peer.strategy, next_bot_name(peer)
    ):
        peer.ledger.write(effect)
