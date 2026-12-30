"""Players: who's in a game, and each one's place in it.

A game has PLANS.players players: you, then player-1 to player-(N-1),
automated. Each is a colony and a peer of its own. Their order is the
order their starts are picked in (world.spawn_columns), so player-k
starts in the same place however many players follow it.
"""

from __future__ import annotations

from .config import PLANS

PeerName = str
YOU: PeerName = "you"
PLAYER_PREFIX = "player-"


def player_names() -> tuple[PeerName, ...]:
    """The automated players: player-1 to player-(N-1), N from PLANS.players."""
    return tuple(f"{PLAYER_PREFIX}{number}" for number in range(1, PLANS.players))


def peer_names() -> tuple[PeerName, ...]:
    """Every peer of a game: you, then the players."""
    return (YOU, *player_names())


def player_number(name: PeerName) -> int | None:
    """A peer's place in the order starts are picked in: you 0, player-k k;
    None for any other name."""
    if name == YOU:
        return 0
    digits = name.removeprefix(PLAYER_PREFIX)
    if name.startswith(PLAYER_PREFIX) and digits.isdigit() and int(digits) > 0:
        return int(digits)
    return None
