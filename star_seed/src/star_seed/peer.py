"""Peer: one headless game instance.

A peer holds its own replica of the shared log (a Ledger), and writes to
it only what it is the authority for: its player's control inputs, its
colony's pulse (its clock, once a second), and what its colony's tower
and workers decide on. Everything else arrives by sync. Every peer runs a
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
    decide_worker_effect,
    is_wandering,
    note_progress,
    roam,
    find_start_cube,
)
from .controls import ship_effects
from .effects import (
    drones_of,
    found_effect,
    launch_effect,
    pulse_effect,
    spawn_effect,
)
from .honeycomb import Point
from .ledger import Journal, Ledger
from .motion import position_of
from .plans import DEFAULT_STRATEGY, Strategy, decide_colony_effects, strategy_of_text
from .plans import wanted_resources
from .store import make_ledger
from .world import World, WorldSpec, start_column

PeerName = str
Message = dict[str, Any]
"""A player's control input (see controls.py)."""
TICKS_PER_SECOND = 10
DRONE_STEP_EVERY = 2
"""Ticks between workers' actions."""
PULSE_EVERY = TICKS_PER_SECOND
"""Ticks between a colony's pulses: one a second."""
SHIP_ALTITUDE = 6
"""How far above its tower a ship starts."""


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
    strategy: str = DEFAULT_STRATEGY,
) -> Peer:
    rng = random.Random(f"{world.spec.seed}:{name}")
    ledger = make_ledger(world, name, journal)
    return Peer(name, world, ledger, rng, flies_ship, strategy_of_text(strategy))


def next_drone_name(peer: Peer) -> str:
    """A name no worker of this peer has had: one past the highest."""
    numbers = [
        int(d.rsplit(".", 1)[1]) for d in drones_of(peer.ledger.state, peer.name)
    ]
    return f"{peer.name}.{max(numbers, default=-1) + 1}"


def yaw_toward_centre(spec: WorldSpec, cube: Point) -> int:
    """The heading (15 degree steps) from a cube to the world's middle."""
    dx, dz = spec.width / 2 - cube[0], spec.depth / 2 - cube[2]
    return int(round(math.degrees(math.atan2(dx, -dz)) / 15) * 15) % 360


def start_peer(peer: Peer) -> None:
    """Its tower, its first worker, and its ship, unless it has them (a
    resumed game)."""
    world, column = peer.world, start_column(peer.world.spec, peer.name)
    if peer.name not in peer.ledger.state["towers"]:
        base = find_start_cube(world, peer.ledger.state, column)
        peer.ledger.write(found_effect(peer.name, base))
    tower = peer.ledger.state["towers"][peer.name]
    if not drones_of(peer.ledger.state, peer.name):
        x, y, z = find_start_cube(world, peer.ledger.state, column)
        point = (x + 0.5, y + 0.5, z + 0.5)
        peer.ledger.write(spawn_effect(next_drone_name(peer), peer.name, point))
    if peer.flies_ship and peer.name not in peer.ledger.state["ships"]:
        x, y, z = tower["x"], tower["y"], tower["z"]
        above = (x + 0.5, y + 1.5 + SHIP_ALTITUDE, z + 0.5)
        yaw = yaw_toward_centre(world.spec, (x, y, z))
        peer.ledger.write(launch_effect(peer.name, above, yaw))


def queue_input(peer: Peer, message: Message) -> None:
    peer.inputs.append(message)


def step_workers(peer: Peer) -> None:
    """Each worker's next action, by the jobs its colony hands out."""
    state, name = peer.ledger.state, peer.name
    jobs = assign_jobs(peer.world, state, name, peer.strategy, peer.memory)
    wanted = wanted_resources(state, name, peer.strategy)
    for drone in drones_of(state, name):
        headings = peer.memory.headings
        heading = choose_heading(peer.rng, headings.get(drone))
        state = peer.ledger.state
        here = position_of(state["drones"][drone])
        if is_wandering(peer.memory, drone):
            effect = roam(peer.world, state, peer.memory.paths, drone, here, heading)
        else:
            job = jobs.get(drone, GATHERING)
            effect = decide_worker_effect(
                peer.world, state, peer.memory.paths, drone, job, wanted, heading
            )
        note_progress(peer.memory, drone, here, effect)
        if effect is None:
            heading = choose_heading(peer.rng, None)  # blocked: turn
        headings[drone] = heading
        if effect is not None:
            peer.ledger.write(effect)


def step_peer(peer: Peer) -> None:
    """One tick: the queued inputs as effects (read against the state as
    it is now); each second its colony's pulse; and every DRONE_STEP_EVERY
    ticks its workers act, then its tower."""
    peer.tick += 1
    for message in peer.inputs:
        state = peer.ledger.state
        for effect in ship_effects(peer.world, state, peer.name, message, peer.tick):
            peer.ledger.write(effect)
    peer.inputs.clear()
    if peer.tick % PULSE_EVERY == 0:
        peer.ledger.write(pulse_effect(peer.name))
    if peer.tick % DRONE_STEP_EVERY:
        return
    step_workers(peer)
    for effect in decide_colony_effects(
        peer.world, peer.ledger.state, peer.name, peer.strategy, next_drone_name(peer)
    ):
        peer.ledger.write(effect)
