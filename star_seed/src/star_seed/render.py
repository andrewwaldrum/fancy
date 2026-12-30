"""Frames: what the webview draws, as JSON-ready data, from one peer.

Three kinds of data, at their own rates:

    surfaces   per loaded chunk, the visible pieces of the world: flat lists of
               [code, x, y, z, ...] (see fractal.surface_code); and, the
               same way, what's been carved out of it (the changes from
               the seed: fractal.carved_of_root), which the page shows
               through the land. Sent when a chunk changes; the page
               keeps them.
    far        per chunk past the loaded ones, out to RUNTIME.far_radius, a
               coarse sample of its land (world.far_samples), which the page
               draws as the liminal grid. Sent once; the page keeps them.
    entities   every tick: bots, ships, towers, blasts, the camera, and
               how the peer's replica stands (changes, rollbacks, hash)

Surfaces update incrementally. A mark on a cell changes only what's in
its level-0 cell (its root): which pieces there are, and which of their
faces are exposed. It can also expose faces in the roots across the
root's faces, and no further. So only those roots are recomputed; a
chunk is re-sent if any of its roots changed.

The world has no edge, so only chunks near something are loaded: within
RUNTIME.load_radius of a tower, body or view (where the page's camera
is), the nearest first, a few a frame. A loaded chunk stays loaded.

Each peer renders its own replica, never a shared truth: the panes show
replicas, alike when synced and apart when cut off.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fancy_types.hashing import short_of

from .economy import (
    GOODS,
    RESOURCES,
    level_cost,
    level_power,
    bot_capacity,
)
from .effects import buildings_of, bots_of, holder_centre, holder_of, pulses_of
from .plans import current_step
from .fractal import Marks, SurfaceCell, carved_of_root, surface_of_root
from .honeycomb import Cell, cell_of_key, face_neighbours_of, root_of
from .peer import Peer
from .world import (
    CHUNK,
    FAR_STEP,
    Chunk,
    World,
    chunk_of,
    chunk_of_column,
    chunks_around,
    far_samples,
    level0_cells_of_chunk,
    visible_floor,
)
from .config import BOTS, ECONOMY, RUNTIME

Frame = dict[str, Any]


@dataclass
class Surfaces:
    """Each chunk's surface and what's carved out of it, kept per root,
    and a revision per chunk."""

    world: World
    marks: dict[str, str] = field(default_factory=dict)
    roots: dict[Chunk, dict[Cell, str]] = field(default_factory=dict)
    """Chunk -> root -> its surface cells, as JSON numbers ("c,x,y,z,...")."""
    carved_roots: dict[Chunk, dict[Cell, str]] = field(default_factory=dict)
    """Chunk -> root -> what's carved out of it, the same way."""
    cells: dict[Chunk, str] = field(default_factory=dict)
    """Chunk -> its surface as a JSON list, ready to send."""
    carved: dict[Chunk, str] = field(default_factory=dict)
    """Chunk -> what's carved out of it as a JSON list, ready to send."""
    revisions: dict[Chunk, int] = field(default_factory=dict)
    loaded: set[Chunk] = field(default_factory=set)
    far: dict[Chunk, str] = field(default_factory=dict)
    """Chunk -> its far samples as a JSON list, for chunks past the loaded."""


@dataclass
class Sent:
    """What one stream of frames has sent: each chunk's revision, and the
    far chunks."""

    chunks: dict[Chunk, int] = field(default_factory=dict)
    far: set[Chunk] = field(default_factory=set)


def roots_touched_by(key: str) -> set[Cell]:
    """The roots whose surfaces a mark on `key` can change (see above)."""
    root = root_of(cell_of_key(key))
    return {root, *face_neighbours_of(root)}


def changed_keys(old: Marks, new: Marks) -> set[str]:
    return {k for k in old.keys() | new.keys() if old.get(k) != new.get(k)}


def keep_root(
    tables: dict[Chunk, dict[Cell, str]], root: Cell, found: list[SurfaceCell]
) -> None:
    table = tables.setdefault(chunk_of(root), {})
    if found:
        table[root] = ",".join(str(n) for cell in found for n in cell)
    else:
        table.pop(root, None)


def refresh_root(surfaces: Surfaces, marks: Marks, root: Cell) -> Chunk:
    """Recomputes one root's surface and carving; returns its chunk."""
    world = surfaces.world
    keep_root(surfaces.roots, root, surface_of_root(world, marks, root))
    keep_root(surfaces.carved_roots, root, carved_of_root(world, marks, root))
    return chunk_of(root)


def json_list(table: dict[Cell, str]) -> str:
    return "[" + ",".join(table.values()) + "]"


def roots_marked_by_chunk(marks: Marks) -> dict[Chunk, set[Cell]]:
    """Chunk -> the roots there that the marks touch."""
    touched: dict[Chunk, set[Cell]] = {}
    for key in marks:
        for root in roots_touched_by(key):
            touched.setdefault(chunk_of(root), set()).add(root)
    return touched


def roots_of_chunk(world: World, chunk: Chunk, marked: set[Cell]) -> set[Cell]:
    """The roots of a chunk loaded afresh that can show: those over its
    visible floor, and those the marks touch (dug out of the floor)."""
    return (
        set(level0_cells_of_chunk(world, chunk, visible_floor(world, chunk))) | marked
    )


def refresh_surfaces(
    surfaces: Surfaces,
    marks: Marks,
    wanted: list[Chunk],
    budget: int | None = None,
) -> set[Chunk]:
    """Recomputes the loaded roots whose marks changed, and loads the
    first `budget` of the wanted chunks not loaded yet (RUNTIME.loads_per_frame
    if not given). Returns the chunks that changed."""
    budget = RUNTIME.loads_per_frame if budget is None else budget
    roots = set()
    for key in changed_keys(surfaces.marks, marks):
        roots |= roots_touched_by(key)
    stale = {
        refresh_root(surfaces, marks, r)
        for r in roots
        if chunk_of(r) in surfaces.loaded
    }
    fresh = [c for c in dict.fromkeys(wanted) if c not in surfaces.loaded][:budget]
    marked = roots_marked_by_chunk(marks) if fresh else {}
    for chunk in fresh:
        for root in roots_of_chunk(surfaces.world, chunk, marked.get(chunk, set())):
            refresh_root(surfaces, marks, root)
        surfaces.loaded.add(chunk)
        surfaces.far.pop(chunk, None)
    stale = (stale & surfaces.loaded) | set(fresh)  # fresh even with nothing to see
    for chunk in stale:
        surfaces.cells[chunk] = json_list(surfaces.roots.get(chunk, {}))
        surfaces.carved[chunk] = json_list(surfaces.carved_roots.get(chunk, {}))
        surfaces.revisions[chunk] = surfaces.revisions.get(chunk, 0) + 1
    surfaces.marks = dict(marks)
    return stale


def refresh_far(
    surfaces: Surfaces, wanted: list[Chunk], budget: int | None = None
) -> None:
    """Samples the first `budget` wanted far chunks not loaded or sampled yet
    (RUNTIME.far_per_frame if not given)."""
    budget = RUNTIME.far_per_frame if budget is None else budget
    fresh = [c for c in wanted if c not in surfaces.loaded and c not in surfaces.far]
    for chunk in fresh[:budget]:
        samples = far_samples(surfaces.world.spec, chunk)
        surfaces.far[chunk] = "[" + ",".join(map(str, samples)) + "]"


Centre = tuple[float, float]
"""(x, z) of something chunks load round."""


def centres_of(state: dict) -> list[Centre]:
    """Where chunks load round: every tower, bot and ship."""
    things = [
        *state["towers"].values(),
        *state["bots"].values(),
        *state["ships"].values(),
    ]
    return [(t["x"], t["z"]) for t in things]


def chunks_near(centres: list[Centre], radius: int) -> list[Chunk]:
    """The chunks within `radius` of any centre, the nearest to one first
    (and, as near, the earlier centre's first)."""
    distance: dict[Chunk, tuple[int, int]] = {}
    for rank, (x, z) in enumerate(centres):
        home = chunk_of_column(x, z)
        for chunk in chunks_around(home, radius):
            away = (max(abs(chunk[0] - home[0]), abs(chunk[1] - home[1])), rank)
            if chunk not in distance or away < distance[chunk]:
                distance[chunk] = away
    return sorted(distance, key=lambda c: (distance[c], c))


def refresh_view(surfaces: Surfaces, marks: Marks, centres: list[Centre]) -> set[Chunk]:
    """A frame's world: the loaded chunks' changes, a few more loaded, and
    a few more far ones sampled, all round the centres given. Returns the
    chunks that changed."""
    stale = refresh_surfaces(surfaces, marks, chunks_near(centres, RUNTIME.load_radius))
    refresh_far(surfaces, chunks_near(centres, RUNTIME.far_radius))
    return stale


def chunk_name(chunk: Chunk) -> str:
    return f"{chunk[0]},{chunk[1]}"


def stale_chunks(surfaces: Surfaces, sent: Sent) -> list[Chunk]:
    """The chunks newer than `sent` (which is updated)."""
    stale = [c for c, r in surfaces.revisions.items() if sent.chunks.get(c) != r]
    sent.chunks.update((c, surfaces.revisions[c]) for c in stale)
    return stale


def chunks_json(lists: dict[Chunk, str], chunks: list[Chunk]) -> str:
    """Some chunks' lists (surfaces.cells, or .carved), as a JSON object."""
    return "{" + ",".join(f'"{chunk_name(c)}":{lists[c]}' for c in chunks) + "}"


def frame_json(surfaces: Surfaces, sent: Sent, entities: str) -> str:
    """A frame: the chunks' surfaces and carving newer than `sent`, the far
    chunks it hasn't, and the entities (a JSON object)."""
    chunks = stale_chunks(surfaces, sent)
    cells, carved = chunks_json(surfaces.cells, chunks), chunks_json(
        surfaces.carved, chunks
    )
    far = [c for c in surfaces.far if c not in sent.far]
    sent.far.update(far)
    rest = entities[1:] if entities == "{}" else "," + entities[1:]
    return (
        '{"chunks":'
        + cells
        + ',"carved":'
        + carved
        + ',"far":'
        + chunks_json(surfaces.far, far)
        + rest
    )


def camera_of(peer: Peer) -> list[float]:
    """[x, y, z, yaw]: your ship, or the colony's first bot."""
    state = peer.ledger.state
    ship = state["ships"].get(peer.name)
    if ship:
        return [ship["x"], ship["y"], ship["z"], ship["yaw"]]
    bots = bots_of(state, peer.name)
    if bots:
        d = state["bots"][bots[0]]
        return [d["x"], d["y"], d["z"], 0]
    return [0.0, peer.world.spec.height, 0.0, 0]


def colony_frame(peer: Peer, owner: str) -> dict:
    """A colony's plan and progress: its strategy, the step it's on, its
    bots, and the pulses until its tower may build another."""
    state = peer.ledger.state
    tower = state["towers"][owner]
    wait = ECONOMY.bot_every - (pulses_of(state, owner) - tower["built_at"])
    own = owner == peer.name
    step = current_step(state, owner, peer.strategy) if own else None
    return {
        "bots": len(bots_of(state, owner)),
        "buildings": len(buildings_of(state, owner)),
        "strategy": peer.strategy.name if own else "",
        "step": str(step) if step else "",
        "next_bot": max(0, wait),
    }


def building_row(state: dict, name: str) -> list:
    b = state["buildings"][name]
    making = b.get("making")
    total = ECONOMY.part_recipes[making].pulses if making else 0
    capacity = ECONOMY.buildings[b["kind"]].capacity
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
    bot is [id, x, y, z, owner, [crystal, bloom], task, power, capacity,
    add-ons]; each tower [owner, x, y, z, levels, bank (GOODS order),
    [next level's segments, crystal, power], power, capacity]."""
    state = peer.ledger.state
    spec = peer.world.spec
    shards = lambda thing: [thing[r] for r in RESOURCES]  # noqa: E731
    return {
        "name": peer.name,
        "tick": peer.tick,
        "height": spec.height,
        "sea": spec.sea_level,
        "chunk": CHUNK,
        "far_step": FAR_STEP,
        "camera": camera_of(peer),
        "bots": [
            [d, v["x"], v["y"], v["z"], v["owner"], shards(v), v["task"]]
            + [v["power"], bot_capacity(v), v["addons"]]
            for d, v in sorted(state["bots"].items())
        ],
        "ships": [
            [s, v["x"], v["y"], v["z"], v["yaw"], shards(v), v["power"]]
            for s, v in sorted(state["ships"].items())
        ],
        "towers": [
            [o, t["x"], t["y"], t["z"], t["levels"], [t[g] for g in GOODS]]
            + [[*level_cost(t["levels"]).values(), level_power(t["levels"])]]
            + [t["power"], ECONOMY.tower_capacity]
            for o, t in sorted(state["towers"].items())
        ],
        "buildings": [building_row(state, b) for b in sorted(state["buildings"])],
        "lines": [row for a, b in state["lines"] if (row := line_row(state, a, b))],
        "goods": list(GOODS),
        "goal": ECONOMY.tower_goal,
        "carry": BOTS.carry,
        "winner": state["winner"],
        "blasts": state["blasts"],
        "gathered": state["gathered"],
        "colonies": {o: colony_frame(peer, o) for o in sorted(state["towers"])},
        "pieces": len(state["cells"]),
        "changes": peer.ledger.change_count(),
        "rollbacks": peer.ledger.rollbacks,
        "certified": [certified[0], short_of(certified[1], 8)],
        "keyframe": peer.ledger.base_clock,
        "diverged": diverged or [],
        "isolated": isolated,
    }
