"""Session: the peers of one game, and the network between them.

Three headless peers: "you" (a ship a person flies from the webview) and
two bot colonies, "bot-1" and "bot-2", each starting from one bot. Every
SYNC_EVERY ticks each linked pair syncs their Ledgers (conflux's
Versioned.sync: each pulls the changes it lacks). That's a stand-in for a
network: the peers could as well be processes on different machines
exchanging the same changes.

`toggle_partition` cuts "you" off from the bots: the replicas diverge
(you see your own blasts, not their digging) until it's healed, when
they merge and converge again.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from conflux.change import Hash

from .effects import (
    Effect,
    blast_effect,
    bots_of,
    cell_of_thing,
    fly_effect,
    grow_effect,
    launch_effect,
    spawn_effect,
)
from .peer import Peer, PeerName, make_peer, name_next_bot, queue_input, step_peer
from .world import Cell, WorldMap, find_open_cell, generate_map

YOU: PeerName = "you"
BOT_PEERS: tuple[PeerName, ...] = ("bot-1", "bot-2")
SYNC_EVERY = 5
"""Ticks between syncs (at 10 ticks a second: twice a second)."""
HOST: PeerName = YOU
"""The peer that writes the world's own effects (ore growing back)."""
GROW_EVERY = 3
"""Ticks between tries at growing ore (on a random cell; only rock grows)."""
TICKS_PER_SECOND = 10


@dataclass
class Session:
    world: WorldMap
    peers: dict[PeerName, Peer]
    tick: int = 0
    partitioned: bool = False
    digests: dict[PeerName, Hash] = field(default_factory=dict)
    """Each peer's state hash right after the last sync: all equal when
    they converged."""


def start_session(seed: int) -> Session:
    """A new world, your ship in the middle, a bot at each side."""
    world = generate_map(seed)
    peers = {name: make_peer(name, world) for name in (YOU, *BOT_PEERS)}
    middle = find_open_cell(world, (world.width // 2, world.height // 2))
    peers[YOU].ledger.write(launch_effect(YOU, middle))
    for name, x in zip(BOT_PEERS, (world.width // 5, world.width * 4 // 5)):
        start = find_open_cell(world, (x, world.height // 2))
        peers[name].ledger.write(spawn_effect(name_next_bot(peers[name]), name, start))
    session = Session(world, peers)
    sync_peers(session)
    return session


def links_of(session: Session) -> list[tuple[PeerName, PeerName]]:
    """Which pairs can reach each other now. Synced in this order, one
    round leaves every connected peer holding every change."""
    links = [(BOT_PEERS[0], BOT_PEERS[1])]
    if not session.partitioned:
        links += [(YOU, name) for name in BOT_PEERS]
    return links


def sync_peers(session: Session) -> None:
    for a, b in links_of(session):
        session.peers[a].ledger.sync(session.peers[b].ledger)
    session.digests = {n: p.ledger.digest() for n, p in session.peers.items()}


def grow_ore(session: Session) -> None:
    host = session.peers[HOST]
    world = session.world
    cell = (
        host.rng.randrange(1, world.width - 1),
        host.rng.randrange(1, world.height - 1),
    )
    host.ledger.write(grow_effect(cell))


def step_session(session: Session) -> None:
    session.tick += 1
    if session.tick % GROW_EVERY == 0:
        grow_ore(session)
    for peer in session.peers.values():
        step_peer(peer, session.tick)
    if session.tick % SYNC_EVERY == 0:
        sync_peers(session)


def toggle_partition(session: Session) -> None:
    session.partitioned = not session.partitioned


# ===================================================================
# Your controls
# ===================================================================


def your_ship_cell(session: Session) -> Cell | None:
    ship = session.peers[YOU].ledger.state["ships"].get(YOU)
    return cell_of_thing(ship) if ship else None


def queue_your_input(session: Session, effect: Effect) -> None:
    queue_input(session.peers[YOU], effect)


def steer_your_ship(session: Session, dx: int, dy: int) -> None:
    """One step; the rules keep it inside the map."""
    here = your_ship_cell(session)
    if here is not None and abs(dx) + abs(dy) == 1:
        queue_your_input(session, fly_effect(YOU, (here[0] + dx, here[1] + dy)))


def blast_at(session: Session, cell: Cell) -> None:
    queue_your_input(session, blast_effect(YOU, cell, session.tick))


def camera_of(session: Session, name: PeerName) -> Cell:
    """What a peer's view follows: your ship, or a colony's first bot."""
    state = session.peers[name].ledger.state
    if name == YOU:
        ship = state["ships"].get(YOU)
        return cell_of_thing(ship) if ship else (0, 0)
    bots = bots_of(state, name)
    if bots:
        return cell_of_thing(state["bots"][bots[0]])
    return session.world.width // 2, session.world.height // 2
