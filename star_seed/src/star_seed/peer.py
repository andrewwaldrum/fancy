"""Peer: one headless game instance.

A peer holds its own replica of the shared log (a Ledger), and writes to
it only what it is the authority for: its player's control inputs, and
the effects its own bots decide on. Everything else arrives by sync.
Nothing here draws anything; a view is rendered from a peer's state.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from functools import partial

from .bots import Heading, choose_heading, decide_bot_effect
from .effects import Effect, apply_effect, bots_of, empty_state
from .ledger import Ledger
from .world import WorldMap

PeerName = str

BOT_STEP_EVERY = 2
"""Ticks between bot actions."""


@dataclass
class Peer:
    name: PeerName
    world: WorldMap
    ledger: Ledger
    rng: random.Random
    inputs: list[Effect] = field(default_factory=list)
    """Control inputs waiting for the next tick."""
    bots_named: int = 0
    """Bot names this peer has handed out: "<peer>.<n>"."""
    headings: dict[str, Heading] = field(default_factory=dict)
    """Where each of this peer's bots roams: its memory, never synced."""


def make_peer(name: PeerName, world: WorldMap) -> Peer:
    ledger = Ledger(
        empty_state(), replica=name, apply_in_place=partial(apply_effect, world)
    )
    return Peer(name, world, ledger, random.Random(f"{world.seed}:{name}"))


def peek_next_bot_name(peer: Peer) -> str:
    return f"{peer.name}.{peer.bots_named}"


def name_next_bot(peer: Peer) -> str:
    name = peek_next_bot_name(peer)
    peer.bots_named += 1
    return name


def queue_input(peer: Peer, effect: Effect) -> None:
    peer.inputs.append(effect)


def step_peer(peer: Peer, tick: int) -> None:
    """One tick: write the queued inputs, then let this peer's bots act."""
    for effect in peer.inputs:
        peer.ledger.write(effect)
    peer.inputs.clear()
    if tick % BOT_STEP_EVERY:
        return
    for bot in bots_of(peer.ledger.state, peer.name):
        new_bot = peek_next_bot_name(peer)
        heading = choose_heading(peer.rng, peer.headings.get(bot))
        effect = decide_bot_effect(peer.world, peer.ledger.state, bot, new_bot, heading)
        if effect is None:
            heading = choose_heading(peer.rng, None)  # blocked: turn
        peer.headings[bot] = heading
        if effect is None:
            continue
        if effect[0] == "build":
            name_next_bot(peer)  # used now, even if the build fails
        peer.ledger.write(effect)
