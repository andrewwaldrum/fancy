"""Fractal cells: the generated world, as the log has broken it down.

The log records only two marks on a cell, by its key:

    "split"   it has broken into its children (honeycomb.children_of)
    "gone"    it, and everything in it, has been removed

A cell's presence follows from its own mark and its ancestors':

    LEAF     solid, and whole: drawn, struck, and blasted as one piece
    INSIDE   part of a whole, solid ancestor: solid, but not a piece itself
    SPLIT    broken into finer pieces, some maybe gone
    EMPTY    air, or gone

Striking a crystal leaf splits it, until pieces are MAX_LEVEL fine; a
finest piece is gathered (gone). Bloom splits once (BREAKING.bloom_level), and
plain rock and soil come away whole (BREAKING.rock_level), so digging a tunnel is
quick and gathering is slow. Bedrock never breaks: it's the world's
floor. A blast removes the pieces inside its sphere and splits the
ones its edge crosses, down to MAX_LEVEL, so craters have fractal edges.

Each level is the same honeycomb on a lattice twice as fine, so the piece
at a point is found by looking it up level by level (`solid_leaf_at`):
that's what moving bodies bump into (motion.py).
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, MutableMapping

from .honeycomb import (
    CUBE_CORNERS,
    HALVES,
    INV,
    KINDS,
    OCT,
    PYR,
    TET,
    Cell,
    Point,
    cell_key,
    centre_of,
    children_of,
    face_neighbours_of,
    is_even,
    lineage_keys_of,
    pyramid,
    root_of,
    tet,
    volume_of,
)
from .world import (
    AIR,
    BEDROCK,
    BLOOM,
    CRYSTAL,
    Chunk,
    Material,
    World,
    base_material,
    level0_cells_of_chunk,
)
from . import native
from .config import BREAKING

Mark = str
SPLIT_MARK: Mark = "split"
GONE_MARK: Mark = "gone"
Marks = Mapping[str, Mark]
"""Cell key -> mark: the log's changes to the world."""

Presence = str
LEAF: Presence = "leaf"
INSIDE: Presence = "inside"
SPLIT: Presence = "split"
EMPTY: Presence = "empty"
SOLID_PRESENCES = frozenset({LEAF, INSIDE})

MAX_LEVEL = 2
"""The finest pieces: a level-0 cell breaks down twice."""
UNBREAKABLE: frozenset[Material] = frozenset({BEDROCK})


def finest_level(material: Material) -> int:
    """The level a material's struck pieces come away at: crystal at the
    finest, bloom and the rest as BREAKING says."""
    if material == CRYSTAL:
        return MAX_LEVEL
    if material == BLOOM:
        return BREAKING.bloom_level
    return BREAKING.rock_level


CIRCUMRADII = {
    TET: math.sqrt(3) / 2,
    OCT: 1.0,
    **{h: math.hypot(1, 0.25) for h in HALVES},
}
"""From a cell's centre to its farthest corner, at level 0 (a pyramid's
centre is a quarter of the way up, so its square's corners are farthest)."""


def presence_of(world: World, marks: Marks, cell: Cell) -> Presence:
    """Whether a cell is solid, whole, broken, or empty, under the marks."""
    if base_material(world, cell) == AIR:
        return EMPTY
    if not marks:
        return LEAF if cell.level == 0 else INSIDE
    keys = lineage_keys_of(cell)  # the level-0 one first, the cell's last
    last = len(keys) - 1
    for i, key in enumerate(keys):
        mark = marks.get(key)
        if mark == GONE_MARK:
            return EMPTY
        if i == last:
            return SPLIT if mark == SPLIT_MARK else LEAF
        if mark != SPLIT_MARK:
            return INSIDE  # a whole ancestor holds it
    raise AssertionError("unreachable")


def is_solid(world: World, marks: Marks, cell: Cell) -> bool:
    return presence_of(world, marks, cell) in SOLID_PRESENCES


def leaves_of(world: World, marks: Marks, cell: Cell) -> Iterator[Cell]:
    """The solid pieces a cell is made of now (itself, if it's whole)."""
    if base_material(world, cell) == AIR:
        return
    mark = marks.get(cell_key(cell))
    if mark == GONE_MARK:
        return
    if mark == SPLIT_MARK:
        for child in children_of(cell):
            yield from leaves_of(world, marks, child)
    else:
        yield cell


# ===================================================================
# Breaking things
# ===================================================================


def mark_cell(marks: MutableMapping[str, Mark], cell: Cell, mark: Mark) -> None:
    """Marks a cell: the only way the marks change in place (so the native
    mirror, if there's one, hears of it)."""
    key = cell_key(cell)
    was_new = key not in marks
    marks[key] = mark
    if native.LIB is not None:
        native.note_mark(marks, cell, mark, was_new)  # type: ignore[arg-type]


def split_cell(marks: MutableMapping[str, Mark], cell: Cell) -> None:
    mark_cell(marks, cell, SPLIT_MARK)


def remove_cell(marks: MutableMapping[str, Mark], cell: Cell) -> None:
    mark_cell(marks, cell, GONE_MARK)


def strike_leaf(
    world: World, marks: MutableMapping[str, Mark], cell: Cell
) -> Material | None:
    """Breaks a leaf: it splits, or, at its material's finest level
    (see finest_level), it's removed. Returns the removed piece's material;
    None if it only split, wasn't a leaf, or can't break."""
    if presence_of(world, marks, cell) != LEAF:
        return None
    material = base_material(world, cell)
    if material in UNBREAKABLE:
        return None
    finest = finest_level(material)
    if cell.level < finest:
        split_cell(marks, cell)
        return None
    remove_cell(marks, cell)
    return material


def circumradius_of(cell: Cell) -> float:
    """The distance from its centre to its corners, in level-0 units."""
    return CIRCUMRADII[cell.kind] / (1 << cell.level)


def solid_volume_of(world: World, marks: Marks, cell: Cell) -> float:
    """How much of a cell is still solid, in level-0 cubes."""
    return sum(volume_of(leaf) for leaf in leaves_of(world, marks, cell))


Taken = dict[Material, float]
"""Material -> volume removed, in level-0 cubes."""


def take_cell(
    world: World, marks: MutableMapping[str, Mark], cell: Cell, taken: Taken
) -> None:
    """Removes a cell, noting how much solid went with it."""
    volume = solid_volume_of(world, marks, cell)
    if volume:
        material = base_material(world, cell)
        taken[material] = taken.get(material, 0.0) + volume
    remove_cell(marks, cell)


def blast_cell(
    world: World,
    marks: MutableMapping[str, Mark],
    cell: Cell,
    centre: tuple[float, float, float],
    radius: float,
    taken: Taken,
) -> None:
    presence = presence_of(world, marks, cell)
    if presence == EMPTY or base_material(world, cell) in UNBREAKABLE:
        return
    distance = math.dist(centre_of(cell), centre)
    reach = circumradius_of(cell)
    if distance - reach >= radius:
        return
    if distance + reach <= radius:
        take_cell(world, marks, cell, taken)
        return
    if cell.level == MAX_LEVEL:
        if distance <= radius:
            take_cell(world, marks, cell, taken)
        return
    if presence == LEAF:
        split_cell(marks, cell)
    for child in children_of(cell):
        blast_cell(world, marks, child, centre, radius, taken)


def blast_sphere(
    world: World,
    marks: MutableMapping[str, Mark],
    centre: tuple[float, float, float],
    radius: float,
) -> Taken:
    """Removes what's inside the sphere; splits what its edge crosses.
    Returns how much of each material it took."""
    taken: Taken = {}
    cx, cy, cz = centre
    r = math.ceil(radius) + 1
    for x in range(math.floor(cx) - r, math.floor(cx) + r + 1):
        for y in range(max(0, math.floor(cy) - r), math.floor(cy) + r + 1):
            for z in range(math.floor(cz) - r, math.floor(cz) + r + 1):
                blast_cell(world, marks, tet(0, (x, y, z)), centre, radius, taken)
                if not is_even((x, y, z)):
                    for half in HALVES:
                        cell = pyramid(0, (x, y, z), half)
                        blast_cell(world, marks, cell, centre, radius, taken)
    return taken


# ===================================================================
# Points and cubes
# ===================================================================


def level0_cell_at(point: tuple[float, float, float]) -> Cell:
    return cell_at(point, 0)


ODD_CORNERS: tuple[tuple[Point, ...], ...] = tuple(
    tuple(c for c in CUBE_CORNERS if (parity + sum(c)) % 2) for parity in (0, 1)
)
"""The corners of a cube that are odd lattice points, by the parity of
its low corner (in CUBE_CORNERS order)."""


def cell_at(point: tuple[float, float, float], level: int) -> Cell:
    """The level-`level` cell a point is in. Each level is the same
    honeycomb on a lattice twice as fine: on it, the point is in its
    cube's tetrahedron, or in the octahedron (within L1 distance 1 of the
    centre) at one of its cube's odd corners, or the half of it on the
    point's side, if it's halved. (The hottest code in the game: plain
    arithmetic, the same as native.rs's.)"""
    scale = 1 << level
    sx, sy, sz = point[0] * scale, point[1] * scale, point[2] * scale
    x, y, z = math.floor(sx), math.floor(sy), math.floor(sz)
    for dx, dy, dz in ODD_CORNERS[(x + y + z) & 1]:
        ox, oy, oz = x + dx, y + dy, z + dz
        if abs(sx - ox) + abs(sy - oy) + abs(sz - oz) < 1:
            if oy % scale == 0:  # on a level-0 plane: a pyramid
                return Cell(PYR if sy >= oy else INV, level, ox, oy, oz)
            return Cell(OCT, level, ox, oy, oz)
    return Cell(TET, level, x, y, z)


def solid_leaf_at(
    world: World, marks: Marks, point: tuple[float, float, float]
) -> Cell | None:
    """The solid piece a point is in, or None in air (or gone pieces)."""
    if native.LIB is not None:
        return native.leaf_at(world, marks, point)  # type: ignore[arg-type]
    return python_solid_leaf_at(world, marks, point)


def python_solid_leaf_at(
    world: World, marks: Marks, point: tuple[float, float, float]
) -> Cell | None:
    """solid_leaf_at, in Python (native.py's runs the same arithmetic)."""
    for level in range(MAX_LEVEL + 1):
        cell = cell_at(point, level)
        presence = presence_of(world, marks, cell)
        if presence == EMPTY:
            return None
        if presence == LEAF:
            return cell
    return None


# ===================================================================
# Surfaces
# ===================================================================

SurfaceCell = tuple[int, int, int, int]
"""(code, x, y, z): code = kind (its index in KINDS: tetrahedron,
octahedron, upright pyramid, inverted pyramid) | level << 2 | material
<< 4 | exposed faces << 7. What the webview draws.

Face i is the one against face_neighbours_of(cell)[i]: for a
tetrahedron, the octahedron (or pyramid) at its cube's i-th odd corner
(in CUBE_CORNERS order); for an octahedron, the tetrahedron in the octant
CUBE_CORNERS[i] (0 toward -, 1 toward +, per axis); for a pyramid, the
tetrahedra beside its sides (SQUARE_OCTANTS order), then its square."""


def surface_code(cell: Cell, material: Material, faces: int) -> int:
    return KINDS.index(cell.kind) | cell.level << 2 | material << 4 | faces << 7


def exposed_faces_of(world: World, marks: Marks, cell: Cell) -> int:
    """A bit per face that's against air, gone, or broken cells (not
    against what's under the world's floor: nothing sees it from below)."""
    faces = 0
    for i, neighbour in enumerate(face_neighbours_of(cell)):
        if not is_solid(world, marks, neighbour) and not is_under_floor(neighbour):
            faces |= 1 << i
    return faces


def is_under_floor(cell: Cell) -> bool:
    """Whether a cell is below the world's floor: its root is under it, or
    a pyramid on its plane."""
    root = root_of(cell) if cell.level else cell
    y = root.point[1]
    return y < 0 or (y == 0 and root.kind != TET)


def surface_of_root(world: World, marks: Marks, root: Cell) -> list[SurfaceCell]:
    """The leaves of a level-0 cell that can be seen from somewhere."""
    material = base_material(world, root)
    if material == AIR:
        return []
    found = []
    for leaf in leaves_of(world, marks, root):
        faces = exposed_faces_of(world, marks, leaf)
        if faces:
            found.append((surface_code(leaf, material, faces), *leaf.point))
    return found


def is_dug_out(world: World, marks: Marks, cell: Cell) -> bool:
    """Whether a cell was solid in the seed and is gone now: dug, mined,
    blasted. Never natural air."""
    return (
        base_material(world, cell) != AIR and presence_of(world, marks, cell) == EMPTY
    )


def carved_pieces_of(marks: Marks, cell: Cell) -> Iterator[Cell]:
    """The pieces of a cell marked gone (itself, or in its split ones)."""
    mark = marks.get(cell_key(cell))
    if mark == GONE_MARK:
        yield cell
    elif mark == SPLIT_MARK:
        for child in children_of(cell):
            yield from carved_pieces_of(marks, child)


def carved_of_root(world: World, marks: Marks, root: Cell) -> list[SurfaceCell]:
    """What's been carved out of a level-0 cell (the changes from the
    seed, shown as solids): its gone pieces, with a face bit for each
    face against what isn't carved too, so a dug tunnel shows as one
    hollow shape. Coded as surface cells, in the material taken."""
    material = base_material(world, root)
    if material == AIR:
        return []
    found = []
    for piece in carved_pieces_of(marks, root):
        faces = 0
        for i, neighbour in enumerate(face_neighbours_of(piece)):
            if not is_dug_out(world, marks, neighbour):
                faces |= 1 << i
        if faces:
            found.append((surface_code(piece, material, faces), *piece.point))
    return found


def surface_of_chunk(world: World, marks: Marks, chunk: Chunk) -> list[SurfaceCell]:
    """The leaves in a chunk that can be seen from somewhere."""
    return [
        cell
        for root in level0_cells_of_chunk(world, chunk)
        for cell in surface_of_root(world, marks, root)
    ]
