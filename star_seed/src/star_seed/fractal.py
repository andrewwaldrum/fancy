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
finest piece is gathered (gone). Struck rock crumbles sooner, at
ROCK_LEVEL. A blast removes the pieces inside its sphere and splits the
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
    OCT,
    TET,
    Cell,
    add,
    ancestors_of,
    cell_key,
    centre_of,
    children_of,
    face_neighbours_of,
    is_even,
    octa,
    tet,
    volume_of,
)
from .world import (
    AIR,
    CRYSTAL,
    Chunk,
    Material,
    World,
    base_material,
    level0_cells_of_chunk,
)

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
ROCK_LEVEL = 1
"""Struck rock crumbles away sooner: once split, its pieces go whole."""

SQRT3_HALF = math.sqrt(3) / 2


def presence_of(world: World, marks: Marks, cell: Cell) -> Presence:
    """Whether a cell is solid, whole, broken, or empty, under the marks."""
    if base_material(world, cell) == AIR:
        return EMPTY
    if not marks:
        return LEAF if cell.level == 0 else INSIDE
    for ancestor in reversed(ancestors_of(cell)):  # the level-0 one first
        mark = marks.get(cell_key(ancestor))
        if mark == GONE_MARK:
            return EMPTY
        if ancestor == cell:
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


def split_cell(marks: MutableMapping[str, Mark], cell: Cell) -> None:
    marks[cell_key(cell)] = SPLIT_MARK


def remove_cell(marks: MutableMapping[str, Mark], cell: Cell) -> None:
    marks[cell_key(cell)] = GONE_MARK


def strike_leaf(
    world: World, marks: MutableMapping[str, Mark], cell: Cell
) -> Material | None:
    """Breaks a leaf: it splits, or, at its material's finest level
    (MAX_LEVEL for crystal, ROCK_LEVEL for the rest), it's removed.
    Returns the removed piece's material; None if it only split or
    wasn't a leaf."""
    if presence_of(world, marks, cell) != LEAF:
        return None
    material = base_material(world, cell)
    finest = MAX_LEVEL if material == CRYSTAL else ROCK_LEVEL
    if cell.level < finest:
        split_cell(marks, cell)
        return None
    remove_cell(marks, cell)
    return material


def circumradius_of(cell: Cell) -> float:
    """The distance from its centre to its corners, in level-0 units."""
    scale = 1 / (1 << cell.level)
    return (SQRT3_HALF if cell.kind == TET else 1.0) * scale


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
    if presence == EMPTY:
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
                    blast_cell(world, marks, octa(0, (x, y, z)), centre, radius, taken)
    return taken


# ===================================================================
# Points and cubes
# ===================================================================


def level0_cell_at(point: tuple[float, float, float]) -> Cell:
    """The level-0 cell a point is in: its cube's tetrahedron, or the
    corner piece of an octahedron (within L1 distance 1 of its centre)."""
    cube = tuple(math.floor(c) for c in point)
    for corner in CUBE_CORNERS:
        odd = add(cube, corner)
        if not is_even(odd) and sum(abs(p - o) for p, o in zip(point, odd)) < 1:
            return octa(0, odd)
    return tet(0, cube)


def cell_at(point: tuple[float, float, float], level: int) -> Cell:
    """The level-`level` cell a point is in. Each level is the same
    honeycomb on a lattice twice as fine, so it's the level-0 cell at the
    point scaled up."""
    scale = 1 << level
    found = level0_cell_at(tuple(c * scale for c in point))
    return found._replace(level=level)


def solid_leaf_at(
    world: World, marks: Marks, point: tuple[float, float, float]
) -> Cell | None:
    """The solid piece a point is in, or None in air (or gone pieces)."""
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
"""(code, x, y, z): code = kind (bit 0: 1 for octahedra) | level << 1 |
material << 3 | exposed faces << 6. What the webview draws.

Face i is the one against face_neighbours_of(cell)[i]: for a
tetrahedron, the octahedron at its cube's i-th odd corner (in
CUBE_CORNERS order); for an octahedron, the tetrahedron in the octant
CUBE_CORNERS[i] (0 toward -, 1 toward +, per axis)."""


def surface_code(cell: Cell, material: Material, faces: int) -> int:
    return (cell.kind == OCT) | cell.level << 1 | material << 3 | faces << 6


def exposed_faces_of(world: World, marks: Marks, cell: Cell) -> int:
    """A bit per face that's against air, gone, or broken cells."""
    faces = 0
    for i, neighbour in enumerate(face_neighbours_of(cell)):
        if not is_solid(world, marks, neighbour):
            faces |= 1 << i
    return faces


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


def surface_of_chunk(world: World, marks: Marks, chunk: Chunk) -> list[SurfaceCell]:
    """The leaves in a chunk that can be seen from somewhere."""
    return [
        cell
        for root in level0_cells_of_chunk(world, chunk)
        for cell in surface_of_root(world, marks, root)
    ]
