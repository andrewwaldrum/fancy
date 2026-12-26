"""Session: the peers of one game, linked in one process.

The same peers as `play` runs as separate processes, linked by direct
calls instead of HTTP: for the tests, and for `headless` runs. Each peer
pulls from the others through `net.Remote`, exactly as over the network;
only the fetch differs.
"""

from __future__ import annotations

from dataclasses import dataclass

from .net import (
    Remote,
    SyncError,
    Marked,
    batch_since,
    certified_clock,
    certified_point,
    keep_keyframes,
    pull_from,
)
from .peer import Peer, PeerName, make_peer, start_peer, step_peer
from .world import World, WorldSpec, generate_world

YOU: PeerName = "you"
COLONIES: tuple[PeerName, ...] = ("bot-1", "bot-2")
STRATEGY_OF: dict[PeerName, str] = {YOU: "grid", "bot-1": "couriers", "bot-2": "drills"}
"""Each peer's strategy (plans.py): three ways to the same tower."""
SYNC_EVERY = 5
"""Ticks between syncs (at 10 ticks a second: twice a second)."""
TICKS_PER_SECOND = 10


@dataclass
class Session:
    world: World
    peers: dict[PeerName, Peer]
    remotes: dict[PeerName, list[Remote]]
    """What each peer pulls from."""
    isolated: bool = False
    """You're cut off: you don't pull, and nobody can pull from you."""


def local_fetch(peer: Peer):
    def fetch(cursor: int, marked: Marked = ()):
        return batch_since(peer.ledger, "local", cursor, marked)

    return fetch


def start_session(spec: WorldSpec) -> Session:
    """A new world: a colony for each peer, and your ship."""
    world = generate_world(spec)
    peers = {
        name: make_peer(name, world, name == YOU, strategy=STRATEGY_OF[name])
        for name in (YOU, *COLONIES)
    }
    for peer in peers.values():
        start_peer(peer)
    remotes = {
        name: [
            Remote(other, local_fetch(peers[other])) for other in peers if other != name
        ]
        for name in peers
    }
    session = Session(world, peers, remotes)
    sync_session(session)
    return session


def is_linked(session: Session, a: PeerName, b: PeerName) -> bool:
    return not (session.isolated and YOU in (a, b))


def sync_session(session: Session) -> None:
    """Every peer pulls from every peer it can reach, then keeps its
    keyframes (forgetting history every peer agrees on) before the next
    peer pulls, as a peer process does: others may not have caught up."""
    for name, peer in session.peers.items():
        for remote in session.remotes[name]:
            if is_linked(session, name, remote.name):
                try:
                    pull_from(peer.ledger, remote)
                except SyncError:
                    pass
        keep_keyframes(peer.ledger, session.remotes[name])


def step_session(session: Session) -> None:
    for peer in session.peers.values():
        step_peer(peer)
    if session.peers[YOU].tick % SYNC_EVERY == 0:
        sync_session(session)


def certified_digest(session: Session, name: PeerName) -> tuple[int, str]:
    """A peer's certified point and its state's digest there."""
    ledger = session.peers[name].ledger
    point = certified_point(certified_clock(ledger, session.remotes[name]))
    point = max(point, ledger.base_clock)
    return point, ledger.digest_at_clock(point)
