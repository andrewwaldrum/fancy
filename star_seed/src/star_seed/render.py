"""Frames: what the webview draws, as JSON-ready data, from one peer.

Two kinds of data, at two rates:

    surfaces   per chunk, the visible pieces of the world: flat lists of
               [code, x, y, z, ...] (see fractal.surface_code). Sent when
               a chunk changes; the page keeps them.
    entities   every tick: drones, ships, towers, blasts, the camera, and
               how the peer's replica stands (changes, rollbacks, digest)

Surfaces update incrementally. A mark on a cell changes only what's in
its level-0 cell (its root): which pieces there are, and which of their
faces are exposed. It can also expose faces in the roots across the
root's faces, and no further. So only those roots are recomputed; a
chunk is re-sent if any of its roots changed.

Each peer renders its own replica, never a shared truth: the panes show
replicas, alike when synced and apart when cut off.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .bots import CARRY
from .economy import (
    BUILDINGS,
    GOODS,
    PART_RECIPES,
    RESOURCES,
    TOWER_CAPACITY,
    TOWER_GOAL,
    WORKER_EVERY,
    level_cost,
    level_power,
    worker_capacity,
)
from .effects import buildings_of, drones_of, holder_centre, holder_of, pulses_of
from .plans import current_step
from .fractal import Marks, surface_of_root
from .honeycomb import Cell, cell_of_key, face_neighbours_of, root_of
from .peer import Peer
from .world import Chunk, World, chunk_of, level0_cells_of_chunk

Frame = dict[str, Any]


@dataclass
class Surfaces:
    """Each chunk's surface, kept per root, and a revision per chunk."""

    world: World
    marks: dict[str, str] = field(default_factory=dict)
    roots: dict[Chunk, dict[Cell, str]] = field(default_factory=dict)
    """Chunk -> root -> its surface cells, as JSON numbers ("c,x,y,z,...")."""
    cells: dict[Chunk, str] = field(default_factory=dict)
    """Chunk -> its surface as a JSON list, ready to send."""
    revisions: dict[Chunk, int] = field(default_factory=dict)


def roots_touched_by(key: str) -> set[Cell]:
    """The roots whose surfaces a mark on `key` can change (see above)."""
    root = root_of(cell_of_key(key))
    return {root, *face_neighbours_of(root)}


def changed_keys(old: Marks, new: Marks) -> set[str]:
    return {k for k in old.keys() | new.keys() if old.get(k) != new.get(k)}


def refresh_root(surfaces: Surfaces, marks: Marks, root: Cell) -> Chunk:
    """Recomputes one root's surface; returns its chunk."""
    chunk = chunk_of(root)
    found = surface_of_root(surfaces.world, marks, root)
    table = surfaces.roots.setdefault(chunk, {})
    if found:
        table[root] = ",".join(str(n) for cell in found for n in cell)
    else:
        table.pop(root, None)
    return chunk


def refresh_surfaces(surfaces: Surfaces, marks: Marks) -> set[Chunk]:
    """Recomputes the roots whose marks changed (all, the first time).
    Returns the chunks that changed."""
    chunks = set(surfaces.world.chunks)
    first = not surfaces.cells
    if first:
        roots = {
            root
            for chunk in chunks
            for root in level0_cells_of_chunk(surfaces.world, chunk)
        }
    else:
        roots = set()
        for key in changed_keys(surfaces.marks, marks):
            roots |= roots_touched_by(key)
    stale = {refresh_root(surfaces, marks, root) for root in roots} & chunks
    if first:
        stale = chunks  # even those with nothing to see
    for chunk in stale:
        surfaces.cells[chunk] = (
            "[" + ",".join(surfaces.roots.get(chunk, {}).values()) + "]"
        )
        surfaces.revisions[chunk] = surfaces.revisions.get(chunk, 0) + 1
    surfaces.marks = dict(marks)
    return stale


def chunk_name(chunk: Chunk) -> str:
    return f"{chunk[0]},{chunk[1]}"


def chunks_json(surfaces: Surfaces, sent: dict[Chunk, int]) -> str:
    """The chunks newer than `sent` (which is updated), as a JSON object."""
    parts = []
    for chunk, revision in surfaces.revisions.items():
        if sent.get(chunk) != revision:
            parts.append(f'"{chunk_name(chunk)}":{surfaces.cells[chunk]}')
            sent[chunk] = revision
    return "{" + ",".join(parts) + "}"


def camera_of(peer: Peer) -> list[float]:
    """[x, y, z, yaw]: your ship, or the colony's first drone."""
    state = peer.ledger.state
    ship = state["ships"].get(peer.name)
    if ship:
        return [ship["x"], ship["y"], ship["z"], ship["yaw"]]
    drones = drones_of(state, peer.name)
    if drones:
        d = state["drones"][drones[0]]
        return [d["x"], d["y"], d["z"], 0]
    spec = peer.world.spec
    return [spec.width / 2, spec.height, spec.depth / 2, 0]


def colony_frame(peer: Peer, owner: str) -> dict:
    """A colony's plan and progress: its strategy, the step it's on, its
    workers, and the pulses until its tower may build another."""
    state = peer.ledger.state
    tower = state["towers"][owner]
    wait = WORKER_EVERY - (pulses_of(state, owner) - tower["built_at"])
    own = owner == peer.name
    step = current_step(state, owner, peer.strategy) if own else None
    return {
        "drones": len(drones_of(state, owner)),
        "buildings": len(buildings_of(state, owner)),
        "strategy": peer.strategy.name if own else "",
        "step": str(step) if step else "",
        "next_worker": max(0, wait),
    }


def building_row(state: dict, name: str) -> list:
    b = state["buildings"][name]
    making = b.get("making")
    total = PART_RECIPES[making].pulses if making else 0
    capacity = BUILDINGS[b["kind"]].capacity
    return [
        name,
        b["kind"],
        b["owner"],
        b["x"],
        b["y"],
        b["z"],
        b["power"],
        capacity,
    ] + [making, b.get("progress", 0), total]


def line_row(state: dict, a: str, b: str) -> list:
    ends = holder_of(state, a), holder_of(state, b)
    if None in ends:
        return []
    return [*holder_centre(ends[0]), *holder_centre(ends[1]), ends[0].owner]


def entity_frame(
    peer: Peer,
    certified: tuple[int, str],
    isolated: bool,
    diverged: list[int] | None = None,
) -> Frame:
    """What the page draws each tick (see the module's docstring). Each
    drone is [id, x, y, z, owner, [crystal, bloom], task, power, capacity,
    add-ons]; each tower [owner, x, y, z, levels, bank (GOODS order),
    [next level's segments, crystal, power], power, capacity]."""
    state = peer.ledger.state
    spec = peer.world.spec
    shards = lambda thing: [thing[r] for r in RESOURCES]  # noqa: E731
    return {
        "name": peer.name,
        "tick": peer.tick,
        "size": [spec.width, spec.height, spec.depth],
        "sea": spec.sea_level,
        "camera": camera_of(peer),
        "drones": [
            [d, v["x"], v["y"], v["z"], v["owner"], shards(v), v["task"]]
            + [v["power"], worker_capacity(v), v["addons"]]
            for d, v in sorted(state["drones"].items())
        ],
        "ships": [
            [s, v["x"], v["y"], v["z"], v["yaw"], shards(v), v["power"]]
            for s, v in sorted(state["ships"].items())
        ],
        "towers": [
            [o, t["x"], t["y"], t["z"], t["levels"], [t[g] for g in GOODS]]
            + [[*level_cost(t["levels"]).values(), level_power(t["levels"])]]
            + [t["power"], TOWER_CAPACITY]
            for o, t in sorted(state["towers"].items())
        ],
        "buildings": [building_row(state, b) for b in sorted(state["buildings"])],
        "lines": [row for a, b in state["lines"] if (row := line_row(state, a, b))],
        "goods": list(GOODS),
        "goal": TOWER_GOAL,
        "carry": CARRY,
        "winner": state["winner"],
        "blasts": state["blasts"],
        "gathered": state["gathered"],
        "colonies": {o: colony_frame(peer, o) for o in sorted(state["towers"])},
        "pieces": len(state["cells"]),
        "changes": peer.ledger.change_count(),
        "rollbacks": peer.ledger.rollbacks,
        "certified": [certified[0], certified[1][:8]],
        "keyframe": peer.ledger.base_clock,
        "diverged": diverged or [],
        "isolated": isolated,
    }
