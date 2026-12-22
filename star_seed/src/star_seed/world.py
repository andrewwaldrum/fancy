"""The world map: procedural terrain from a seed.

The map is never stored or synced: every peer generates the same one from
the same seed. Only what changes it (mining, blasting) goes into the shared
log, as overrides of single tiles.

    generate_map(seed)        caves of rock, veins of ore, a bedrock border
    tile_at(world, tiles, c)  a tile, with the log's overrides applied
"""

from __future__ import annotations

import random
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

Tile = str
"""One character: EMPTY, ROCK, ORE, or BEDROCK."""

EMPTY: Tile = " "
ROCK: Tile = "#"
ORE: Tile = "*"
BEDROCK: Tile = "X"
SOLID = frozenset({ROCK, ORE, BEDROCK})
DIGGABLE = frozenset({ROCK, ORE})

Cell = tuple[int, int]
"""(x, y) on the map."""

CellKey = str
"""A cell as a JSON object key: "x,y"."""

TileOverrides = Mapping[CellKey, Tile]
"""Tiles that differ from the generated map, by cell."""

STEPS: tuple[Cell, ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))

WIDTH = 96
HEIGHT = 64
ROCK_FILL = 0.47
SMOOTHING_ROUNDS = 4
ORE_VEINS = 90
ORE_VEIN_LENGTH = 10


@dataclass(frozen=True)
class WorldMap:
    """The generated terrain, one string per row."""

    seed: int
    width: int
    height: int
    rows: tuple[str, ...]

    def base_tile(self, cell: Cell) -> Tile:
        x, y = cell
        if not (0 <= x < self.width and 0 <= y < self.height):
            return BEDROCK
        return self.rows[y][x]


def cell_key(cell: Cell) -> CellKey:
    return f"{cell[0]},{cell[1]}"


def cell_of(key: CellKey) -> Cell:
    x, y = key.split(",")
    return int(x), int(y)


def neighbours_of(cell: Cell) -> Iterator[Cell]:
    """The four cells beside one."""
    x, y = cell
    for dx, dy in STEPS:
        yield x + dx, y + dy


def is_adjacent(a: Cell, b: Cell) -> bool:
    return abs(a[0] - b[0]) + abs(a[1] - b[1]) == 1


def tile_at(world: WorldMap, tiles: TileOverrides, cell: Cell) -> Tile:
    """The tile at a cell now: the log's override, or the generated one."""
    return tiles.get(cell_key(cell), world.base_tile(cell))


# ===================================================================
# Generation
# ===================================================================

Grid = list[list[Tile]]


def fill_random_rock(rng: random.Random, width: int, height: int) -> Grid:
    return [
        [ROCK if rng.random() < ROCK_FILL else EMPTY for _ in range(width)]
        for _ in range(height)
    ]


def count_solid_around(grid: Grid, x: int, y: int) -> int:
    """Solid cells among the eight around (x, y); off the map counts."""
    height, width = len(grid), len(grid[0])
    count = 0
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx == dy == 0:
                continue
            nx, ny = x + dx, y + dy
            outside = not (0 <= nx < width and 0 <= ny < height)
            count += outside or grid[ny][nx] != EMPTY
    return count


def smoothed_tile(grid: Grid, x: int, y: int) -> Tile:
    """Rock stays with 4 solid neighbours; anything fills with 5."""
    solid = count_solid_around(grid, x, y)
    keeps = grid[y][x] != EMPTY and solid >= 4
    return ROCK if keeps or solid >= 5 else EMPTY


def smooth_caves(grid: Grid) -> Grid:
    """One cellular-automaton round: crowded cells fill, lonely ones open."""
    return [
        [smoothed_tile(grid, x, y) for x in range(len(grid[0]))]
        for y in range(len(grid))
    ]


def grow_ore_veins(rng: random.Random, grid: Grid) -> None:
    """Random walks through rock that turn it to ore."""
    height, width = len(grid), len(grid[0])
    for _ in range(ORE_VEINS):
        x, y = int(rng.random() * width), int(rng.random() * height)
        for _ in range(ORE_VEIN_LENGTH):
            if grid[y][x] == ROCK:
                grid[y][x] = ORE
            dx, dy = STEPS[int(rng.random() * len(STEPS))]
            x = min(max(x + dx, 0), width - 1)
            y = min(max(y + dy, 0), height - 1)


def wall_with_bedrock(grid: Grid) -> None:
    height, width = len(grid), len(grid[0])
    for y in range(height):
        for x in range(width):
            if x in (0, width - 1) or y in (0, height - 1):
                grid[y][x] = BEDROCK


def generate_map(seed: int, width: int = WIDTH, height: int = HEIGHT) -> WorldMap:
    """The same terrain for the same seed, on every peer and Python."""
    rng = random.Random(seed)
    grid = fill_random_rock(rng, width, height)
    for _ in range(SMOOTHING_ROUNDS):
        grid = smooth_caves(grid)
    grow_ore_veins(rng, grid)
    wall_with_bedrock(grid)
    return WorldMap(seed, width, height, tuple("".join(row) for row in grid))


def find_open_cell(world: WorldMap, near: Cell) -> Cell:
    """The empty generated cell nearest `near` (for starting places)."""
    cells = [
        (x, y)
        for y in range(world.height)
        for x in range(world.width)
        if world.base_tile((x, y)) == EMPTY
    ]
    return min(cells, key=lambda c: (abs(c[0] - near[0]) + abs(c[1] - near[1]), c))
