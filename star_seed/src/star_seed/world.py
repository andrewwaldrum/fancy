"""The world: terraced terrain from a seed, built of the honeycomb's
tetrahedra and pyramids (see honeycomb.py).

The world is never stored or synced: every peer generates the same one
from the same seed, and only the changes to it go into the shared log.

    heights     rolling hills, and ridged mountains where the land is high,
                rounded to whole units (so the land is level, in terraces,
                its tops the squares of inverted pyramids), never below
                the sea's level (what was sea is a level plain), and
                eroded: a height most of its neighbours are above fills in,
                one nearly all are below wears down
    settling    a pass over the cells at the land's top: a gap that's
                walled in nearly all round fills in, and a piece of land
                that's nearly all in the air falls away, so the surface has
                no lone spikes or pits
    soil        the top two units of land
    caves       worms: random walks that carve tunnels through the stone
    crystal     clusters of ore, mostly underground: drones are built of it
    bloom       patches of growth in the land's top layer, never deeper:
                towers are built of it (and crystal)
    spires      columns of light standing on the land
    bedrock     the floor
    the plain   the land's lowest level, at the sea's level

A level-0 cell's material is what's at its centre (settling aside). A
finer cell (a piece of one that split) has its level-0 ancestor's
material.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .honeycomb import (
    HALVES,
    TET,
    Cell,
    Point,
    centre_of,
    face_neighbours_of,
    pyramid,
    root_of,
)
from .noise import fractal_noise_2d, hash_ints, hash_unit, ridged_noise_2d
from .config import WORLD

Material = int
AIR: Material = 0
STONE: Material = 1
SOIL: Material = 2
CRYSTAL: Material = 3
LIGHT: Material = 4
BEDROCK: Material = 5
BLOOM: Material = 6
MATERIALS = {
    AIR: "air",
    STONE: "stone",
    SOIL: "soil",
    CRYSTAL: "crystal",
    LIGHT: "light",
    BEDROCK: "bedrock",
    BLOOM: "bloom",
}
ORES: tuple[Material, ...] = (CRYSTAL, BLOOM)
"""What drones gather: indexed by bucket, for them to find."""

CHUNK = 16
"""Columns per chunk side: what's generated, and redrawn, together."""
BUCKET = 8
"""The side of the boxes ore is indexed by, for drones to find it."""

HEIGHT_NEIGHBOURS: tuple[tuple[int, int], ...] = (
    (1, 1),
    (1, -1),
    (-1, 1),
    (-1, -1),
    (2, 0),
    (-2, 0),
    (0, 2),
    (0, -2),
)
"""On the half-unit grid: the columns around a cell's column (the
pyramids' columns are at even points, the tetrahedra's at odd ones)."""
SETTLED: frozenset[Material] = frozenset({STONE, SOIL, BLOOM})
"""What settling may drop: not bedrock, spires, or ore."""


@dataclass(frozen=True)
class WorldSpec:
    """Everything the world is made from: the same spec, the same world."""

    seed: int
    width: int = field(default_factory=lambda: WORLD.width)
    height: int = field(default_factory=lambda: WORLD.height)
    depth: int = field(default_factory=lambda: WORLD.depth)
    sea_level: int = field(default_factory=lambda: WORLD.sea_level)


Chunk = tuple[int, int]
"""(x, z) of a chunk: columns x // CHUNK, z // CHUNK."""


@dataclass
class World:
    """A spec and what's been worked out from it (on demand, then kept)."""

    spec: WorldSpec
    carved_cubes: set[Point] = field(default_factory=set)
    carved_points: set[Point] = field(default_factory=set)
    crystal_cubes: set[Point] = field(default_factory=set)
    crystal_points: set[Point] = field(default_factory=set)
    spire_cubes: set[Point] = field(default_factory=set)
    levels: list[list[int]] = field(default_factory=list)
    """The land's height at each half-unit column [x2][z2] (see `height_at`)."""
    materials: dict[Cell, Material] = field(default_factory=dict)
    ore_buckets: dict[Material, dict[Point, list[Cell]]] = field(default_factory=dict)
    """Ore -> bucket -> its level-0 cells there (see `bucket_of`)."""
    native: Any = field(default=None, repr=False, compare=False)
    """Its native half (native.py), made when it's first asked of."""

    @property
    def chunks(self) -> list[Chunk]:
        s = self.spec
        return [
            (cx, cz)
            for cx in range(math.ceil(s.width / CHUNK))
            for cz in range(math.ceil(s.depth / CHUNK))
        ]


# ===================================================================
# Height
# ===================================================================


def terrain_height(seed: int, x: float, z: float, top: int) -> float:
    """The land's height at (x, z): hills everywhere, ridged mountains
    where the continental noise is high."""
    shape = WORLD.terrain
    continent = fractal_noise_2d(
        seed, x / shape.continent_scale, z / shape.continent_scale, 3
    )
    hills = fractal_noise_2d(seed + 10, x / shape.hills_scale, z / shape.hills_scale, 4)
    rise = (continent - shape.mountains_from) * shape.mountain_sharpness
    mountainous = min(1.0, max(0.0, rise))
    ridges = ridged_noise_2d(
        seed + 20, x / shape.ridges_scale, z / shape.ridges_scale, 4
    )
    height = (
        shape.base
        + continent * shape.continent
        + hills * shape.hills
        + mountainous * ridges * shape.ridges
    )
    return min(height, top - shape.below_top)


def is_cell_column(x2: int, z2: int) -> bool:
    """Whether cells stand on this half-unit column: tetrahedra's at odd
    points, pyramids' at even ones."""
    return (x2 - z2) % 2 == 0


def level_heights(spec: WorldSpec) -> list[list[int]]:
    """The land's heights on the half-unit grid: rounded, at least the
    sea's level, and eroded. Only cells' columns are worked out; the rest
    (between them, asked for by features) take the highest beside them."""
    levels = [
        [
            (
                max(
                    spec.sea_level,
                    round(terrain_height(spec.seed, x2 / 2, z2 / 2, spec.height)),
                )
                if is_cell_column(x2, z2)
                else 0
            )
            for z2 in range(2 * spec.depth + 1)
        ]
        for x2 in range(2 * spec.width + 1)
    ]
    for _ in range(WORLD.erosion_passes):
        levels = erode(levels, spec.sea_level)
    width, depth = len(levels), len(levels[0])
    for x2 in range(width):
        for z2 in range(depth):
            if not is_cell_column(x2, z2):
                levels[x2][z2] = max(
                    levels[x2 + dx][z2 + dz]
                    for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))
                    if 0 <= x2 + dx < width and 0 <= z2 + dz < depth
                )
    return levels


def erode(levels: list[list[int]], floor: int) -> list[list[int]]:
    """One pass: a height most of its neighbours are above rises by one
    (filling gaps comes first); one nearly all are below falls by one."""
    width, depth = len(levels), len(levels[0])
    eroded = []
    for x2 in range(width):
        row = []
        for z2 in range(depth):
            here = levels[x2][z2]
            if not is_cell_column(x2, z2):
                row.append(here)
                continue
            around = [
                levels[x2 + dx][z2 + dz]
                for dx, dz in HEIGHT_NEIGHBOURS
                if 0 <= x2 + dx < width and 0 <= z2 + dz < depth
            ]
            if sum(h > here for h in around) >= WORLD.fill_above:
                here += 1
            elif sum(h < here for h in around) >= WORLD.wear_below:
                here = max(floor, here - 1)
            row.append(here)
        eroded.append(row)
    return eroded


def height_at(world: World, x2: int, z2: int) -> int:
    """The land's height at (x2 / 2, z2 / 2): half units, so every cell
    centre's column (beyond the world: its edge's)."""
    if not world.levels:
        world.levels = level_heights(world.spec)
    x2 = min(max(x2, 0), len(world.levels) - 1)
    z2 = min(max(z2, 0), len(world.levels[0]) - 1)
    return world.levels[x2][z2]


# ===================================================================
# Features: caves, crystal, spires
# ===================================================================


def mark_ball(
    cubes: set[Point], points: set[Point], centre: tuple[float, ...], radius: float
) -> None:
    """Every cube centre and lattice point within `radius` of `centre`."""
    cx, cy, cz = centre
    r = math.ceil(radius) + 1
    for x in range(math.floor(cx) - r, math.floor(cx) + r + 1):
        for y in range(math.floor(cy) - r, math.floor(cy) + r + 1):
            for z in range(math.floor(cz) - r, math.floor(cz) + r + 1):
                if (x - cx) ** 2 + (y - cy) ** 2 + (z - cz) ** 2 <= radius**2:
                    points.add((x, y, z))
                if (x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2 + (
                    z + 0.5 - cz
                ) ** 2 <= radius**2:
                    cubes.add((x, y, z))


def carve_worm(world: World, chunk: Chunk, number: int) -> None:
    """A tunnel: a wandering walk from somewhere in the chunk."""
    seed = world.spec.seed
    pick = lambda *k: hash_unit(seed, 7, *chunk, number, *k)  # noqa: E731
    x = (chunk[0] + pick(0)) * CHUNK
    z = (chunk[1] + pick(1)) * CHUNK
    y = 2 + pick(2) * (height_at(world, round(2 * x), round(2 * z)) - 3)
    yaw, pitch = pick(3) * 2 * math.pi, (pick(4) - 0.5) * 0.8
    for step in range(WORLD.worm_steps):
        radius = WORLD.worm_radius[0] + WORLD.worm_radius[1] * pick(5, step)
        mark_ball(world.carved_cubes, world.carved_points, (x, y, z), radius)
        yaw += (pick(6, step) - 0.5) * WORLD.worm_turn
        steepest = WORLD.worm_pitch
        pitch = max(-steepest, min(steepest, pitch + (pick(7, step) - 0.5) * 0.5))
        x += math.cos(yaw) * math.cos(pitch)
        z += math.sin(yaw) * math.cos(pitch)
        y = max(1.5, y + math.sin(pitch))


def grow_crystal(world: World, chunk: Chunk, number: int) -> None:
    """A cluster of ore, deeper more often than not."""
    seed = world.spec.seed
    pick = lambda k: hash_unit(seed, 11, *chunk, number, k)  # noqa: E731
    x = (chunk[0] + pick(0)) * CHUNK
    z = (chunk[1] + pick(1)) * CHUNK
    ground = height_at(world, round(2 * x), round(2 * z))
    y = 1.5 + pick(2) ** WORLD.crystal_depth_bias * (ground - 1)
    radius = WORLD.crystal_radius[0] + WORLD.crystal_radius[1] * pick(3)
    mark_ball(world.crystal_cubes, world.crystal_points, (x, y, z), radius)


def raise_spire(world: World, chunk: Chunk, number: int) -> None:
    """A column of light on the land (not in the sea)."""
    seed = world.spec.seed
    pick = lambda k: hash_unit(seed, 13, *chunk, number, k)  # noqa: E731
    x = chunk[0] * CHUNK + int(pick(0) * CHUNK)
    z = chunk[1] * CHUNK + int(pick(1) * CHUNK)
    ground = height_at(world, 2 * x + 1, 2 * z + 1)
    if ground < world.spec.sea_level + 1 or pick(2) < WORLD.spire_skip:
        return
    least, more = WORLD.spire_height
    top = min(world.spec.height, int(ground) + least + int(pick(3) * more))
    for y in range(int(ground), top):
        world.spire_cubes.add((x, y, z))


def generate_world(spec: WorldSpec) -> World:
    """The world's features, from its seed. Materials follow on demand."""
    world = World(spec)
    world.levels = level_heights(spec)
    for chunk in world.chunks:
        for n in range(WORLD.worms_per_chunk):
            carve_worm(world, chunk, n)
        for n in range(WORLD.crystals_per_chunk):
            grow_crystal(world, chunk, n)
        for n in range(WORLD.spires_per_chunk):
            raise_spire(world, chunk, n)
    settle_surface(world)
    index_ores(world)
    return world


def bucket_of(point: tuple[float, float, float]) -> Point:
    return tuple(int(c // BUCKET) for c in point)  # type: ignore[return-value]


def bloom_candidates(world: World) -> list[Cell]:
    """The level-0 cells near the top of the land, in bloom patches: a
    tetrahedron's centre is over its column's middle, a pyramid's over a
    corner, so each is looked for under its own centre."""
    spec, cells = world.spec, []
    for x in range(spec.width + 1):
        for z in range(spec.depth + 1):
            for kinds, cx, cz in (((TET,), x + 0.5, z + 0.5), (HALVES, x, z)):
                if not is_bloom_column(world, cx, cz):
                    continue
                ground = height_at(world, round(2 * cx), round(2 * cz))
                for y in range(
                    max(0, int(ground - WORLD.bloom_depth) - 1), int(ground) + 2
                ):
                    if kinds == (TET,) or (x + y + z) % 2:
                        cells += [Cell(kind, 0, x, y, z) for kind in kinds]
    return cells


def index_ores(world: World) -> None:
    """Every generated cell of ore, by ore and bucket."""
    candidates = (
        [Cell(TET, 0, *p) for p in world.crystal_cubes]
        + [Cell(h, 0, *p) for p in world.crystal_points if sum(p) % 2 for h in HALVES]
        + bloom_candidates(world)
    )
    for cell in sorted(set(candidates)):
        material = base_material(world, cell)
        if material in ORES:
            buckets = world.ore_buckets.setdefault(material, {})
            buckets.setdefault(bucket_of(centre_of(cell)), []).append(cell)


# ===================================================================
# Materials
# ===================================================================


def is_inside(spec: WorldSpec, cell: Cell) -> bool:
    """Whether a level-0 cell is in the world's box."""
    x, y, z = cell.point
    if cell.kind == TET:
        return 0 <= x < spec.width and 0 <= y < spec.height and 0 <= z < spec.depth
    return 0 < x < spec.width and 0 < y < spec.height and 0 < z < spec.depth


def generate_material(world: World, cell: Cell) -> Material:
    """A level-0 cell's material, from the terrain and features."""
    spec = world.spec
    if not is_inside(spec, cell):
        return AIR
    cx, cy, cz = centre_of(cell)
    if cy < 1:
        return BEDROCK
    point = cell.point
    if cell.kind == TET and point in world.spire_cubes:
        return LIGHT
    ground = height_at(world, round(2 * cx), round(2 * cz))
    if cy >= ground or is_carved(world, cell):
        return AIR
    crystal = world.crystal_cubes if cell.kind == TET else world.crystal_points
    if point in crystal:
        return CRYSTAL
    return land_material(world, cell, ground)


def is_carved(world: World, cell: Cell) -> bool:
    """Whether a cave runs through a level-0 cell."""
    carved = world.carved_cubes if cell.kind == TET else world.carved_points
    return cell.point in carved


def land_material(world: World, cell: Cell, ground: float) -> Material:
    """What the land is at a level-0 cell, under ground at `ground`."""
    cx, cy, cz = centre_of(cell)
    if cy >= ground - WORLD.bloom_depth and is_bloom_column(world, cx, cz):
        return BLOOM
    return SOIL if cy >= ground - WORLD.soil_depth else STONE


def is_bloom_column(world: World, x: float, z: float) -> bool:
    """Whether bloom grows on the land at (x, z): in a patch, above the
    sea."""
    spec = world.spec
    if height_at(world, round(2 * x), round(2 * z)) < spec.sea_level + 1:
        return False
    patch = fractal_noise_2d(
        spec.seed + 30, x / WORLD.bloom_scale, z / WORLD.bloom_scale, 2
    )
    return patch > WORLD.bloom_patch


def base_material(world: World, cell: Cell) -> Material:
    """A cell's generated material: its level-0 ancestor's."""
    root = root_of(cell) if cell.level else cell
    found = world.materials.get(root)
    if found is None:
        found = world.materials[root] = generate_material(world, root)
    return found


# ===================================================================
# Settling
# ===================================================================


def surface_band(world: World) -> list[Cell]:
    """The level-0 cells about the land's top (WORLD.settle_band), in the world."""
    spec, low, high = world.spec, WORLD.settle_band[0], WORLD.settle_band[1]
    cells = []
    for x in range(spec.width + 1):
        for z in range(spec.depth + 1):
            tops = height_at(world, 2 * x + 1, 2 * z + 1), height_at(
                world, 2 * x, 2 * z
            )
            for y in range(max(1, tops[0] + low), tops[0] + high + 1):
                if x < spec.width and z < spec.depth and y < spec.height:
                    cells.append(Cell(TET, 0, x, y, z))
            for y in range(max(1, tops[1] + low), tops[1] + high + 1):
                if (x + y + z) % 2 and is_inside(spec, Cell(HALVES[0], 0, x, y, z)):
                    cells += [pyramid(0, (x, y, z), h) for h in HALVES]
    return cells


def settle_surface(world: World) -> None:
    """Fills the land's gaps and drops its loose pieces (see above): each
    pass decides every cell from the last, then the results are kept as
    the cells' materials."""
    band = surface_band(world)
    for cell in band:
        base_material(world, cell)
    for _ in range(WORLD.settle_passes):
        changes = {}
        for cell in band:
            material = world.materials[cell]
            neighbours = face_neighbours_of(cell)
            solid = sum(base_material(world, n) != AIR for n in neighbours)
            if (
                material == AIR
                and solid >= len(neighbours) - 1
                and not is_carved(world, cell)
            ):
                ground = centre_of(cell)[1] + 1
                changes[cell] = land_material(world, cell, ground)
            elif material in SETTLED and solid <= 1:
                changes[cell] = AIR
        world.materials.update(changes)


def chunk_of(cell: Cell) -> Chunk:
    x, _, z = centre_of(cell)
    return int(x // CHUNK), int(z // CHUNK)


def level0_cells_of_chunk(world: World, chunk: Chunk) -> list[Cell]:
    """Every level-0 cell whose centre is in the chunk."""
    spec = world.spec
    x0, z0 = chunk[0] * CHUNK, chunk[1] * CHUNK
    cells = []
    for x in range(x0, min(x0 + CHUNK, spec.width)):
        for z in range(z0, min(z0 + CHUNK, spec.depth)):
            for y in range(spec.height):
                cells.append(Cell(TET, 0, x, y, z))
                if (x + y + z) % 2 and x > 0 and y > 0 and z > 0:
                    cells += [Cell(h, 0, x, y, z) for h in HALVES]
    return cells


def start_column(spec: WorldSpec, name: str) -> tuple[int, int]:
    """A column for a peer to start over, picked from the seed and its name."""
    salt = hash_ints(0, *name.encode())
    return (
        int(spec.width * (0.15 + 0.7 * hash_unit(spec.seed, 17, salt))),
        int(spec.depth * (0.15 + 0.7 * hash_unit(spec.seed, 19, salt))),
    )
