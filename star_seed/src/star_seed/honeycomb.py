"""The tetrahedral-octahedral honeycomb, at every scale, in level slabs.

Space is filled exactly by regular tetrahedra and octahedra:

    a tetrahedron   in each unit cube: the cube's four "even" corners
                    (x + y + z even), edge sqrt(2)
    an octahedron   at each "odd" point (x + y + z odd): its six
                    neighbours along the axes are its corners

Each cube is its tetrahedron plus a corner piece of the four octahedra at
its odd corners (1/3 + 4 * 1/6 of its volume).

It is self-similar. Halve the cube size and the same rule tiles space
again, and every cell is exactly a set of the finer ones:

    tetrahedron  -> 4 tetrahedra (at its corners) + 1 octahedron (middle)
    octahedron   -> 6 octahedra (at its corners) + 8 tetrahedra (one per
                    face, meeting at its centre)

Level ground needs a level face, and neither has one. But an octahedron
is two square pyramids, base to base, and its middle square is level:

    an upright pyramid    (PYR) its upper half: apex up, square below
    an inverted pyramid   (INV) its lower half: apex down, square on top

At a whole-number height y, the octahedra centred there have their
middle squares on the plane, and those squares tile it. So every
octahedron centred on a whole-number height (in level-0 units) is
halved: at level 0 that's all of them, and space is level slabs, one
unit high, of tetrahedra and pyramids. Level ground is the tops of
inverted pyramids. The slabs hold at every scale, since a pyramid splits
into finer pieces on the same plane:

    pyramid      -> 4 pyramids (at its square's corners, the same way up)
                    + 1 octahedron (toward its apex) + 4 tetrahedra
                    (2/3 = 4 * 1/12 + 1/6 + 4 * 1/24 of a cube)

An octahedron between the planes splits as above, and never into one
that's on a plane, so tetrahedra, octahedra and pyramids are closed
under splitting.

So a cell is named (kind, level, x, y, z), on the lattice whose cubes are
1 / 2**level wide: a tetrahedron by its cube, an octahedron or pyramid by
its (whole octahedron's) centre.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache
from typing import NamedTuple

CACHE_SIZE = 1 << 20
"""Cells remembered by the pure functions below (they're hot in meshing)."""

TET = "T"
OCT = "O"
PYR = "P"
INV = "V"
HALVES: tuple[str, ...] = (PYR, INV)
KINDS: tuple[str, ...] = (TET, OCT, PYR, INV)

Kind = str
"""One of KINDS."""

Point = tuple[int, int, int]
"""A lattice point (or a cube, by its lowest corner) at some level."""

AXES: tuple[Point, ...] = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
UNIT_STEPS: tuple[Point, ...] = (
    (1, 0, 0),
    (-1, 0, 0),
    (0, 1, 0),
    (0, -1, 0),
    (0, 0, 1),
    (0, 0, -1),
)
CUBE_CORNERS: tuple[Point, ...] = tuple(
    (dx, dy, dz) for dx in (0, 1) for dy in (0, 1) for dz in (0, 1)
)


class Cell(NamedTuple):
    """One tetrahedron or octahedron of the honeycomb at `level`."""

    kind: Kind
    level: int
    x: int
    y: int
    z: int

    @property
    def point(self) -> Point:
        return self.x, self.y, self.z


CellKey = str
"""A cell as a JSON key: "T0:3,4,5"."""


@lru_cache(maxsize=CACHE_SIZE)
def cell_key(cell: Cell) -> CellKey:
    return f"{cell.kind}{cell.level}:{cell.x},{cell.y},{cell.z}"


def cell_of_key(key: CellKey) -> Cell:
    head, _, coords = key.partition(":")
    x, y, z = (int(c) for c in coords.split(","))
    return Cell(head[0], int(head[1:]), x, y, z)


def is_even(point: Point) -> bool:
    return sum(point) % 2 == 0


def tet(level: int, cube: Point) -> Cell:
    return Cell(TET, level, *cube)


def is_halved(level: int, centre: Point) -> bool:
    """Whether the octahedron at `centre` lies on a level-0 plane (a
    whole-number height), and so is two pyramids."""
    return centre[1] % (1 << level) == 0


def octa(level: int, centre: Point) -> Cell:
    """A whole octahedron.

    Raises:
        ValueError: At an even point, or one on a level-0 plane (that's two
            pyramids: see `oct_piece`).
    """
    if is_even(centre):
        raise ValueError(f"an octahedron is centred on an odd point: {centre}")
    if is_halved(level, centre):
        raise ValueError(f"an octahedron on a level plane is two pyramids: {centre}")
    return Cell(OCT, level, *centre)


def pyramid(level: int, centre: Point, kind: Kind) -> Cell:
    """A half of the octahedron at `centre`: PYR (upper) or INV (lower).

    Raises:
        ValueError: If that octahedron isn't halved.
    """
    if is_even(centre) or not is_halved(level, centre) or kind not in HALVES:
        raise ValueError(f"no {kind} pyramid at level {level}: {centre}")
    return Cell(kind, level, *centre)


def oct_piece(level: int, centre: Point, upper: bool) -> Cell:
    """What's at the octahedron at `centre`, on its upper or lower side:
    the whole octahedron, or the half pyramid on that side."""
    if is_halved(level, centre):
        return Cell(PYR if upper else INV, level, *centre)
    return octa(level, centre)


def is_upper(kind: Kind) -> bool:
    return kind == PYR


def add(a: Point, b: Point) -> Point:
    return a[0] + b[0], a[1] + b[1], a[2] + b[2]


# ===================================================================
# Shape
# ===================================================================


LEVEL_STEPS: tuple[Point, ...] = ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1))
"""The steps that stay on a level plane: a pyramid's square's corners."""
SQUARE_OCTANTS: tuple[tuple[int, int], ...] = ((0, 0), (0, 1), (1, 0), (1, 1))
"""(dx, dz) of the four octants on one side of a level plane."""


def apex_step(kind: Kind) -> int:
    """+1 for an upright pyramid, -1 for an inverted one."""
    return 1 if kind == PYR else -1


def corners_of(cell: Cell) -> list[Point]:
    """Its corners, on its own level's lattice."""
    if cell.kind == TET:
        return [p for c in CUBE_CORNERS if is_even(p := add(cell.point, c))]
    if cell.kind == OCT:
        return [add(cell.point, s) for s in UNIT_STEPS]
    apex = add(cell.point, (0, apex_step(cell.kind), 0))
    return [apex, *(add(cell.point, s) for s in LEVEL_STEPS)]


def centre_of(cell: Cell) -> tuple[float, float, float]:
    """Its centre (a pyramid's: a quarter of the way up from its square),
    in level-0 units."""
    scale = 1 / (1 << cell.level)
    x, y, z = cell.point
    if cell.kind == TET:
        return (x + 0.5) * scale, (y + 0.5) * scale, (z + 0.5) * scale
    if cell.kind == OCT:
        return x * scale, y * scale, z * scale
    return x * scale, (y + 0.25 * apex_step(cell.kind)) * scale, z * scale


VOLUMES = {TET: 1 / 3, OCT: 4 / 3, PYR: 2 / 3, INV: 2 / 3}


def volume_of(cell: Cell) -> float:
    """In level-0 cubes: a tetrahedron 1/3, an octahedron 4/3, a pyramid
    2/3; each level 1/8."""
    return VOLUMES[cell.kind] / 8**cell.level


# ===================================================================
# Self-similarity
# ===================================================================


@lru_cache(maxsize=CACHE_SIZE)
def children_of(cell: Cell) -> tuple[Cell, ...]:
    """The finer cells it is made of, one level down."""
    level = cell.level + 1
    double = tuple(2 * c for c in cell.point)
    if cell.kind == TET:
        corners = [
            tet(level, add(double, c))
            for c in CUBE_CORNERS
            if is_even(add(cell.point, c))
        ]
        return (*corners, octa(level, add(double, (1, 1, 1))))
    if cell.kind == OCT:
        octahedra = [octa(level, add(double, s)) for s in UNIT_STEPS]
        faces = [
            tet(level, add(double, (dx - 1, dy - 1, dz - 1)))
            for dx, dy, dz in CUBE_CORNERS
        ]
        return (*octahedra, *faces)
    up = apex_step(cell.kind)
    square = [pyramid(level, add(double, s), cell.kind) for s in LEVEL_STEPS]
    middle = octa(level, add(double, (0, up, 0)))
    side = 0 if up > 0 else -1  # the octants on its side of the plane
    faces = [
        tet(level, add(double, (dx - 1, side, dz - 1))) for dx, dz in SQUARE_OCTANTS
    ]
    return (*square, middle, *faces)


@lru_cache(maxsize=CACHE_SIZE)
def parent_of(cell: Cell) -> Cell:
    """The coarser cell it is part of, one level up.

    Raises:
        ValueError: For a level-0 cell.
    """
    if cell.level == 0:
        raise ValueError("a level-0 cell has no parent")
    level = cell.level - 1
    if cell.kind == TET:
        cube = tuple(c // 2 for c in cell.point)
        corner = tuple(c % 2 for c in cell.point)
        if is_even(add(cube, corner)):  # a corner piece of the coarse tetrahedron
            return tet(level, cube)
        coarse = add(cube, corner)  # a face piece of the octahedron (or half) there
        return oct_piece(level, coarse, upper=cell.y == 2 * coarse[1])
    odd = [i for i, c in enumerate(cell.point) if c % 2]
    if cell.kind == OCT and len(odd) == 3:  # a coarse cube's middle
        return tet(level, tuple((c - 1) // 2 for c in cell.point))
    axis = odd[0]
    for sign in (-1, 1):
        centre = list(cell.point)
        centre[axis] += sign
        coarse = tuple(c // 2 for c in centre)
        if is_even(coarse):
            continue
        if cell.kind in HALVES:  # a corner of the coarse pyramid's square
            return pyramid(level, coarse, cell.kind)
        return oct_piece(level, coarse, upper=cell.y > 2 * coarse[1])
    raise AssertionError(f"no parent for {cell}")


@lru_cache(maxsize=CACHE_SIZE)
def ancestors_of(cell: Cell) -> tuple[Cell, ...]:
    """The cell, its parent, and so on up to level 0."""
    if cell.level == 0:
        return (cell,)
    return (cell, *ancestors_of(parent_of(cell)))


@lru_cache(maxsize=CACHE_SIZE)
def lineage_keys_of(cell: Cell) -> tuple[CellKey, ...]:
    """The keys of a cell's ancestors and its own: the level-0 one first."""
    return tuple(cell_key(c) for c in reversed(ancestors_of(cell)))


@lru_cache(maxsize=CACHE_SIZE)
def root_of(cell: Cell) -> Cell:
    return cell if cell.level == 0 else root_of(parent_of(cell))


# ===================================================================
# Neighbours
# ===================================================================


@lru_cache(maxsize=CACHE_SIZE)
def face_neighbours_of(cell: Cell) -> tuple[Cell, ...]:
    """The cells across each face, at the same level. A tetrahedron's
    faces meet octahedra (or the pyramid on its side of each); an
    octahedron's meet tetrahedra; a pyramid's four sides meet tetrahedra
    (in SQUARE_OCTANTS order), and its square the other half."""
    if cell.kind == TET:
        return tuple(
            oct_piece(cell.level, p, upper=p[1] == cell.y)
            for c in CUBE_CORNERS
            if not is_even(p := add(cell.point, c))
        )
    if cell.kind == OCT:
        return tuple(
            tet(cell.level, add(cell.point, (dx - 1, dy - 1, dz - 1)))
            for dx, dy, dz in CUBE_CORNERS
        )
    side = 0 if cell.kind == PYR else -1
    sides = [
        tet(cell.level, add(cell.point, (dx - 1, side, dz - 1)))
        for dx, dz in SQUARE_OCTANTS
    ]
    other = INV if cell.kind == PYR else PYR
    return (*sides, Cell(other, cell.level, *cell.point))


def cells_of_cube(cube: Point) -> Iterator[Cell]:
    """The level-0 cells that hold some of a unit cube: its tetrahedron,
    and the pyramids at its odd corners on its side of their planes."""
    yield tet(0, cube)
    for c in CUBE_CORNERS:
        corner = add(cube, c)
        if not is_even(corner):
            yield oct_piece(0, corner, upper=corner[1] == cube[1])
