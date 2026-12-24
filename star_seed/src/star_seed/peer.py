"""Peer: one headless game instance.

A peer holds its own replica of the shared log (a Ledger), and writes to
it only what it is the authority for: its player's control inputs, and
the effects its own drones decide on. Everything else arrives by sync.
Nothing here draws or talks to the network: a view is rendered from a
peer's state (render.py), and peers are linked in one process
(session.py) or over HTTP (net.py, process.py).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any

from .bots import (
    Heading,
    choose_heading,
    decide_colony_effect,
    decide_drone_effect,
    find_start_cube,
)
from .controls import ship_effects
from .effects import (
    drones_of,
    found_effect,
    launch_effect,
    spawn_effect,
)
from .honeycomb import Point
from .ledger import Journal, Ledger
from .store import make_ledger
from .world import World, WorldSpec, start_column

PeerName = str
Message = dict[str, Any]
"""A player's control input (see controls.py)."""
DRONE_STEP_EVERY = 2
"""Ticks between drone actions."""
SHIP_ALTITUDE = 6
"""How far above its tower a ship starts."""


@dataclass
class Peer:
    name: PeerName
    world: World
    ledger: Ledger
    rng: random.Random
    flies_ship: bool
    """It has a ship (a player); otherwise it runs a drone colony."""
    inputs: list[Message] = field(default_factory=list)
    """Control inputs waiting for the next tick."""
    headings: dict[str, Heading] = field(default_factory=dict)
    """Where each of this peer's drones roams: its memory, never synced."""
    tick: int = 0


def make_peer(
    name: PeerName, world: World, flies_ship: bool, journal: Journal | None = None
) -> Peer:
    rng = random.Random(f"{world.spec.seed}:{name}")
    return Peer(name, world, make_ledger(world, name, journal), rng, flies_ship)


def next_drone_name(peer: Peer) -> str:
    """A name no drone of this peer has had: one past the highest."""
    numbers = [
        int(d.rsplit(".", 1)[1]) for d in drones_of(peer.ledger.state, peer.name)
    ]
    return f"{peer.name}.{max(numbers, default=-1) + 1}"


def yaw_toward_centre(spec: WorldSpec, cube: Point) -> int:
    """The heading (15 degree steps) from a cube to the world's middle."""
    dx, dz = spec.width / 2 - cube[0], spec.depth / 2 - cube[2]
    return int(round(math.degrees(math.atan2(dx, -dz)) / 15) * 15) % 360


def start_peer(peer: Peer) -> None:
    """Its tower, and its ship or first drone, unless it has them (a
    resumed game)."""
    world, column = peer.world, start_column(peer.world.spec, peer.name)
    if peer.name not in peer.ledger.state["towers"]:
        base = find_start_cube(world, peer.ledger.state, column)
        peer.ledger.write(found_effect(peer.name, base))
    tower = peer.ledger.state["towers"][peer.name]
    if peer.flies_ship:
        if peer.name not in peer.ledger.state["ships"]:
            x, y, z = tower["x"], tower["y"], tower["z"]
            above = (x + 0.5, y + 1.5 + SHIP_ALTITUDE, z + 0.5)
            yaw = yaw_toward_centre(world.spec, (x, y, z))
            peer.ledger.write(launch_effect(peer.name, above, yaw))
    elif not drones_of(peer.ledger.state, peer.name):
        x, y, z = find_start_cube(world, peer.ledger.state, column)
        point = (x + 0.5, y + 0.5, z + 0.5)
        peer.ledger.write(spawn_effect(next_drone_name(peer), peer.name, point))


def queue_input(peer: Peer, message: Message) -> None:
    peer.inputs.append(message)


def step_peer(peer: Peer) -> None:
    """One tick: the queued inputs as effects (read against the state as
    it is now), then this peer's drones act, then its tower."""
    peer.tick += 1
    for message in peer.inputs:
        state = peer.ledger.state
        for effect in ship_effects(peer.world, state, peer.name, message, peer.tick):
            peer.ledger.write(effect)
    peer.inputs.clear()
    if peer.tick % DRONE_STEP_EVERY:
        return
    for drone in drones_of(peer.ledger.state, peer.name):
        heading = choose_heading(peer.rng, peer.headings.get(drone))
        effect = decide_drone_effect(peer.world, peer.ledger.state, drone, heading)
        if effect is None:
            heading = choose_heading(peer.rng, None)  # blocked: turn
        peer.headings[drone] = heading
        if effect is not None:
            peer.ledger.write(effect)
    if not peer.flies_ship:
        built = decide_colony_effect(
            peer.ledger.state, peer.name, next_drone_name(peer)
        )
        if built is not None:
            peer.ledger.write(built)
