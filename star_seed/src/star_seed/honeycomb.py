"""The tetrahedral-octahedral honeycomb, at every scale.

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

So a cell is named (kind, level, x, y, z), on the lattice whose cubes are
1 / 2**level wide: a tetrahedron by its cube, an octahedron by its centre.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache
from typing import NamedTuple

CACHE_SIZE = 1 << 20
"""Cells remembered by the pure functions below (they're hot in meshing)."""

TET = "T"
OCT = "O"

Kind = str
"""TET or OCT."""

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


def octa(level: int, centre: Point) -> Cell:
    if is_even(centre):
        raise ValueError(f"an octahedron is centred on an odd point: {centre}")
    return Cell(OCT, level, *centre)


def add(a: Point, b: Point) -> Point:
    return a[0] + b[0], a[1] + b[1], a[2] + b[2]


# ===================================================================
# Shape
# ===================================================================


def corners_of(cell: Cell) -> list[Point]:
    """Its corners, on its own level's lattice."""
    if cell.kind == TET:
        return [p for c in CUBE_CORNERS if is_even(p := add(cell.point, c))]
    return [add(cell.point, s) for s in UNIT_STEPS]


def centre_of(cell: Cell) -> tuple[float, float, float]:
    """Its centre, in level-0 units."""
    scale = 1 / (1 << cell.level)
    if cell.kind == TET:
        return tuple((c + 0.5) * scale for c in cell.point)  # type: ignore[return-value]
    return tuple(c * scale for c in cell.point)  # type: ignore[return-value]


def volume_of(cell: Cell) -> float:
    """In level-0 cubes: a tetrahedron 1/3, an octahedron 4/3, each level 1/8."""
    return (1 / 3 if cell.kind == TET else 4 / 3) / 8**cell.level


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
    octahedra = [octa(level, add(double, s)) for s in UNIT_STEPS]
    faces = [
        tet(level, add(double, (dx - 1, dy - 1, dz - 1))) for dx, dy, dz in CUBE_CORNERS
    ]
    return (*octahedra, *faces)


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
        return octa(level, add(cube, corner))  # a face piece of the octahedron there
    odd = [i for i, c in enumerate(cell.point) if c % 2]
    if len(odd) == 3:  # a coarse cube's middle
        return tet(level, tuple((c - 1) // 2 for c in cell.point))
    axis = odd[0]
    for sign in (-1, 1):
        centre = list(cell.point)
        centre[axis] += sign
        coarse = tuple(c // 2 for c in centre)
        if not is_even(coarse):
            return octa(level, coarse)
    raise AssertionError(f"no parent for {cell}")


@lru_cache(maxsize=CACHE_SIZE)
def ancestors_of(cell: Cell) -> tuple[Cell, ...]:
    """The cell, its parent, and so on up to level 0."""
    if cell.level == 0:
        return (cell,)
    return (cell, *ancestors_of(parent_of(cell)))


@lru_cache(maxsize=CACHE_SIZE)
def root_of(cell: Cell) -> Cell:
    return cell if cell.level == 0 else root_of(parent_of(cell))


# ===================================================================
# Neighbours
# ===================================================================


@lru_cache(maxsize=CACHE_SIZE)
def face_neighbours_of(cell: Cell) -> tuple[Cell, ...]:
    """The cells across each face, at the same level. A tetrahedron's
    faces all meet octahedra, and an octahedron's all meet tetrahedra."""
    if cell.kind == TET:
        return tuple(
            octa(cell.level, p)
            for c in CUBE_CORNERS
            if not is_even(p := add(cell.point, c))
        )
    return tuple(
        tet(cell.level, add(cell.point, (dx - 1, dy - 1, dz - 1)))
        for dx, dy, dz in CUBE_CORNERS
    )


def cells_of_cube(cube: Point) -> Iterator[Cell]:
    """The level-0 cells that hold some of a unit cube: its tetrahedron,
    and the octahedra at its odd corners."""
    yield tet(0, cube)
    for c in CUBE_CORNERS:
        corner = add(cube, c)
        if not is_even(corner):
            yield octa(0, corner)
