"""Frames: what the webview draws, as JSON-ready data.

Each view is rendered from one peer's own replica, never from a shared
truth: the three panes show three replicas, alike when synced and apart
when partitioned. Rendering is data only; drawing is the browser's.
"""

from __future__ import annotations

from typing import Any

from .bots import MAX_BOTS_PER_OWNER
from .effects import BUILD_COST, GameState, bots_of
from .session import BOT_PEERS, YOU, Session, camera_of
from .world import WorldMap, cell_of

Frame = dict[str, Any]
SHORT_DIGEST = 8


def rows_with_overrides(world: WorldMap, state: GameState) -> list[str]:
    """The map as a peer sees it now: one string per row."""
    grid = [list(row) for row in world.rows]
    for key, tile in state["tiles"].items():
        x, y = cell_of(key)
        grid[y][x] = tile
    return ["".join(row) for row in grid]


def view_of_peer(session: Session, name: str) -> Frame:
    peer = session.peers[name]
    state = peer.ledger.state
    return {
        "name": name,
        "camera": camera_of(session, name),
        "rows": rows_with_overrides(session.world, state),
        "bots": [
            [bot, b["x"], b["y"], b["owner"], b["ore"]]
            for bot, b in sorted(state["bots"].items())
        ],
        "ships": [[ship, s["x"], s["y"]] for ship, s in sorted(state["ships"].items())],
        "blasts": state["blasts"],
        "mined": state["mined"],
        "colonies": {owner: len(bots_of(state, owner)) for owner in BOT_PEERS},
        "changes": peer.ledger.change_count(),
        "rollbacks": peer.ledger.rollbacks,
        "digest": session.digests.get(name, "")[:SHORT_DIGEST],
    }


def frame_of_session(session: Session) -> Frame:
    """Everything the page needs for one tick: your view, then each colony's."""
    return {
        "tick": session.tick,
        "partitioned": session.partitioned,
        "width": session.world.width,
        "height": session.world.height,
        "build_cost": BUILD_COST,
        "max_bots": MAX_BOTS_PER_OWNER,
        "views": [view_of_peer(session, name) for name in (YOU, *BOT_PEERS)],
    }
