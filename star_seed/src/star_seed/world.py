"""The world: terrain from a seed, built of the honeycomb's tetrahedra and
pyramids (see honeycomb.py), with no edge across.

The world is never stored or synced: every peer generates the same one
from the same seed, and only the changes to it go into the shared log.
It has a floor (bedrock) and a top (WORLD.height), but no edge in x or
z: it's made a chunk at a time, when something first asks of it.

    heights     the land's height at each column, rounded to whole units
                (so the land is level, in terraces, its tops the squares
                of inverted pyramids), never below the sea's level, and
                eroded: a height most of its neighbours are above fills in,
                one nearly all are below wears down. The terrain is
                WORLD.terrain:
                  salt_flat  a level plain at the sea's level, and rising
                             from it ridged mountain ranges where a broad
                             noise is high, and flat-topped mesas
                  hills      rolling hills, ridged mountains where the
                             land is high, a plain where it was sea
    settling    a pass over the cells at the land's top: a gap that's
                walled in nearly all round fills in, and a piece of land
                that's nearly all in the air falls away, so the surface has
                no lone spikes or pits
    soil        the top two units of land
    caves       WORLD.caves: none, or worms (random walks that carve
                tunnels through the stone)
    crystal     clusters of ore, mostly underground: bots are built of it
    bloom       patches of growth in the land's top layer, never deeper:
                towers are built of it (and crystal)
    spires      columns of light standing on the land
    bedrock     the floor

Made a chunk at a time, the same whatever order: each stage of a chunk
is worked out from the seed alone, over the chunk and a margin round it
wide enough that nothing past the margin could change it.

    heights     erosion moves a height's news two half-units a pass, so
                a chunk's heights are eroded over it and that margin
    features    each chunk's caves, clusters and spires are its own,
                started from its own hashes; a cell's material needs every
                feature that could reach it, so the chunks within reach
                (FEATURE_REACH) are featured first
    settling    over a chunk's band and a margin a pass wide each pass,
                from the generated materials alone: the chunk keeps its own

A level-0 cell's material is what's at its centre (settling aside). A
finer cell (a piece of one that split) has its level-0 ancestor's
material.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from functools import lru_cache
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
from .noise import fractal_noise_2d, hash_unit, ridged_noise_2d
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
"""What bots gather: indexed by bucket, for them to find."""

CHUNK = 16
"""Columns per chunk side: what's generated, and redrawn, together."""
FAR_STEP = 4
"""Columns between the samples of a chunk drawn far off (far_samples)."""
BUCKET = 8
"""The side of the boxes ore is indexed by, for bots to find it (a chunk
holds whole buckets)."""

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

Chunk = tuple[int, int]
"""(x, z) of a chunk: columns x // CHUNK, z // CHUNK."""
Column = tuple[int, int]
"""(x, z) of a column of cubes."""
HeightTable = list[list[int]]
"""A chunk's heights: [x2 - 2 * CHUNK * cx][z2 - 2 * CHUNK * cz]."""


@dataclass(frozen=True)
class WorldSpec:
    """Everything the world is made from, with the shared config: the same
    spec, the same world."""

    seed: int
    height: int = field(default_factory=lambda: WORLD.height)
    sea_level: int = field(default_factory=lambda: WORLD.sea_level)


@dataclass
class World:
    """A spec and what's been worked out from it, a chunk at a time (on
    demand, then kept)."""

    spec: WorldSpec
    heights: dict[Chunk, HeightTable] = field(default_factory=dict)
    featured: set[Chunk] = field(default_factory=set)
    """Chunks whose own features are made."""
    reached: set[Chunk] = field(default_factory=set)
    """Chunks every feature that can reach is made for."""
    filled: set[Chunk] = field(default_factory=set)
    """Chunks whose level-0 cells' materials are all in `materials` (up to
    the chunk's top: above it, all is air)."""
    indexed: set[Chunk] = field(default_factory=set)
    carved_cubes: set[Point] = field(default_factory=set)
    carved_points: set[Point] = field(default_factory=set)
    crystal_cubes: set[Point] = field(default_factory=set)
    crystal_points: set[Point] = field(default_factory=set)
    crystals_by_chunk: dict[Chunk, list[Cell]] = field(default_factory=dict)
    """Chunk -> the level-0 cells the clusters reach there."""
    spire_cubes: set[Point] = field(default_factory=set)
    spire_tops: dict[Chunk, int] = field(default_factory=dict)
    feature_columns: dict[Chunk, set[Column]] = field(default_factory=dict)
    """The columns a cave reaches near the land's top: settling can change
    what's round a cave. Not a cluster's (under the land, as solid as the
    stone round it) or a spire's (light never falls, and the air beside it
    touches two solid faces at most)."""
    materials: dict[Cell, Material] = field(default_factory=dict)
    ore_buckets: dict[Material, dict[Point, list[Cell]]] = field(default_factory=dict)
    """Ore -> bucket -> its level-0 cells there (see `ores_in_bucket`)."""
    spawns: list[Column] = field(default_factory=list)
    """The players' start columns, in order, as far as asked."""
    native: Any = field(default=None, repr=False, compare=False)
    """Its native half (native.py), made when it's first asked of."""


def chunks_around(chunk: Chunk, radius: int) -> list[Chunk]:
    """The chunks within `radius` of one (a square), nearest first."""
    cx, cz = chunk
    around = [
        (cx + dx, cz + dz)
        for dx in range(-radius, radius + 1)
        for dz in range(-radius, radius + 1)
    ]
    return sorted(around, key=lambda c: (abs(c[0] - cx) + abs(c[1] - cz), c))


def chunk_of_column(x: float, z: float) -> Chunk:
    return int(x // CHUNK), int(z // CHUNK)


def chunk_of(cell: Cell) -> Chunk:
    x, _, z = centre_of(cell)
    return chunk_of_column(x, z)


def far_samples(spec: WorldSpec, chunk: Chunk) -> list[int]:
    """A coarse look at a chunk's land, for drawing it far off: its height
    before erosion every FAR_STEP columns, corners and edges included (so
    neighbours' samples meet), row by row in x."""
    x0, z0 = chunk[0] * CHUNK, chunk[1] * CHUNK
    steps = range(0, CHUNK + 1, FAR_STEP)
    return [column_height(spec, x0 + i, z0 + j) for i in steps for j in steps]


# region height


def salt_flat_height(spec: WorldSpec, x: float, z: float) -> float:
    """A level plain at the sea's level, ranges of ridged mountains where
    the broad noise is high, and mesas (see SaltFlatTerrain)."""
    shape = WORLD.salt_flat
    height = float(spec.sea_level)
    ranges = fractal_noise_2d(
        spec.seed + 40, x / shape.range_scale, z / shape.range_scale, 3
    )
    rise = (ranges - shape.ranges_from) * shape.range_sharpness
    if rise > 0:
        ridges = ridged_noise_2d(
            spec.seed + 20, x / shape.ridges_scale, z / shape.ridges_scale, 4
        )
        height += min(1.0, rise) * (0.35 + 0.65 * ridges) * shape.peaks
    return max(height, mesa_height(spec, x, z))


Mesa = tuple[float, float, float, float]
"""(x, z) of a mesa's middle, its top's radius, and its top's height."""


def mesa_height(spec: WorldSpec, x: float, z: float) -> float:
    """The mesa's height at (x, z), if its square of WORLD.salt_flat.mesa_cell
    columns has one there (a flat top, steep sides), else -inf. A mesa
    stays inside its square, so only its own is asked."""
    cell = WORLD.salt_flat.mesa_cell
    mesa = mesa_of_square(spec, math.floor(x / cell), math.floor(z / cell))
    if mesa is None:
        return -math.inf
    mx, mz, radius, top = mesa
    off = math.hypot(x - mx, z - mz) - radius
    drop = max(0.0, off) * WORLD.salt_flat.mesa_steepness
    return top - drop if top - drop > spec.sea_level - 1 else -math.inf


@lru_cache(maxsize=1 << 14)
def mesa_square(seed: int, sea_level: int, i: int, j: int, shape: tuple) -> Mesa | None:
    """The mesa in square (i, j), if it has one (shape: the settings it's
    made by, so what's kept keeps to one config)."""
    salt = WORLD.salt_flat
    pick = lambda k: hash_unit(seed, 41, i, j, k)  # noqa: E731
    if pick(0) >= salt.mesa_chance:
        return None
    radius = salt.mesa_radius[0] + salt.mesa_radius[1] * pick(1)
    rise = salt.mesa_height[0] + int(pick(2) * (salt.mesa_height[1] + 1))
    reach = min(radius + rise / salt.mesa_steepness + 1, salt.mesa_cell / 2 - 0.5)
    mx = i * salt.mesa_cell + reach + pick(3) * (salt.mesa_cell - 2 * reach)
    mz = j * salt.mesa_cell + reach + pick(4) * (salt.mesa_cell - 2 * reach)
    return mx, mz, radius, float(sea_level + rise)


def mesa_of_square(spec: WorldSpec, i: int, j: int) -> Mesa | None:
    salt = WORLD.salt_flat
    shape = (
        salt.mesa_cell,
        salt.mesa_chance,
        salt.mesa_radius,
        salt.mesa_height,
        salt.mesa_steepness,
    )
    return mesa_square(spec.seed, spec.sea_level, i, j, shape)


def hills_height(spec: WorldSpec, x: float, z: float) -> float:
    """Hills everywhere, ridged mountains where the continental noise is
    high (see HillsTerrain)."""
    shape, seed = WORLD.hills, spec.seed
    continent = fractal_noise_2d(
        seed, x / shape.continent_scale, z / shape.continent_scale, 3
    )
    hills = fractal_noise_2d(seed + 10, x / shape.hills_scale, z / shape.hills_scale, 4)
    rise = (continent - shape.mountains_from) * shape.mountain_sharpness
    mountainous = min(1.0, max(0.0, rise))
    ridges = ridged_noise_2d(
        seed + 20, x / shape.ridges_scale, z / shape.ridges_scale, 4
    )
    return (
        shape.base
        + continent * shape.continent
        + hills * shape.hills
        + mountainous * ridges * shape.ridges
    )


TERRAIN_HEIGHTS = {"salt_flat": salt_flat_height, "hills": hills_height}


def terrain_height(spec: WorldSpec, x: float, z: float) -> float:
    """The land's height at (x, z), of WORLD.terrain, under the top."""
    height = TERRAIN_HEIGHTS[WORLD.terrain](spec, x, z)
    return min(height, spec.height - WORLD.below_top)


def column_height(spec: WorldSpec, x: float, z: float) -> int:
    """The land's height at (x, z) before erosion: rounded, at least the
    sea's level. Cheap, and needs nothing made: for a coarse look at land
    far off, and for picking where to start."""
    return max(spec.sea_level, round(terrain_height(spec, x, z)))


def is_cell_column(x2: int, z2: int) -> bool:
    """Whether cells stand on this half-unit column: tetrahedra's at odd
    points, pyramids' at even ones."""
    return (x2 - z2) % 2 == 0


def height_margin() -> int:
    """How far (half units) round a chunk its heights are worked out over:
    erosion's news travels two a pass, and the columns between cells look
    one further."""
    return 2 * WORLD.erosion_passes + 2


def chunk_heights(spec: WorldSpec, chunk: Chunk) -> HeightTable:
    """A chunk's heights on the half-unit grid: rounded, at least the sea's
    level, and eroded. Only cells' columns are worked out; the rest
    (between them, asked for by features) take the highest beside them."""
    margin, side = height_margin(), 2 * CHUNK
    x0, z0 = chunk[0] * side - margin, chunk[1] * side - margin
    span = side + 2 * margin
    levels = [
        [
            (
                column_height(spec, (x0 + i) / 2, (z0 + j) / 2)
                if is_cell_column(x0 + i, z0 + j)
                else 0
            )
            for j in range(span)
        ]
        for i in range(span)
    ]
    for _ in range(WORLD.erosion_passes):
        eroded = erode(levels, spec.sea_level, (x0 + z0) % 2)
        if eroded is None:
            break
        levels = eroded
    return [
        [
            (
                levels[i][j]
                if is_cell_column(x0 + i, z0 + j)
                else max(
                    levels[i + di][j + dj]
                    for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1))
                )
            )
            for j in range(margin, margin + side)
        ]
        for i in range(margin, margin + side)
    ]


def erode(levels: HeightTable, floor: int, parity: int) -> HeightTable | None:
    """One pass: a height most of its neighbours are above rises by one
    (filling gaps comes first); one nearly all are below falls by one.
    Cells' columns are where (i + j) % 2 == parity. None if nothing
    changes (and nothing will, pass after pass)."""
    width, depth = len(levels), len(levels[0])
    fill, wear = WORLD.fill_above, WORLD.wear_below
    eroded, changed = [row[:] for row in levels], False
    for i in range(width):
        column = levels[i]
        for j in range((i + parity) % 2, depth, 2):
            here = column[j]
            above = below = 0
            for di, dj in HEIGHT_NEIGHBOURS:
                if 0 <= i + di < width and 0 <= j + dj < depth:
                    h = levels[i + di][j + dj]
                    above += h > here
                    below += h < here
            if above >= fill:
                eroded[i][j], changed = here + 1, True
            elif below >= wear and here > floor:
                eroded[i][j], changed = here - 1, True
    return eroded if changed else None


def height_at(world: World, x2: int, z2: int) -> int:
    """The land's height at (x2 / 2, z2 / 2): half units, so every cell
    centre's column."""
    side = 2 * CHUNK
    chunk = (x2 // side, z2 // side)
    table = world.heights.get(chunk)
    if table is None:
        table = world.heights[chunk] = chunk_heights(world.spec, chunk)
    return table[x2 - chunk[0] * side][z2 - chunk[1] * side]


def chunk_top(world: World, chunk: Chunk) -> int:
    """Higher than anything solid in a chunk: its land, what settling can
    fill, and its spires."""
    ensure_features(world, chunk)
    height_at(world, 2 * chunk[0] * CHUNK, 2 * chunk[1] * CHUNK)  # made
    land = max(max(row) for row in world.heights[chunk])
    top = max(land + WORLD.settle_band[1] + 2, world.spire_tops.get(chunk, 0) + 1)
    return min(world.spec.height, top)


# endregion
# region features: caves, crystal, spires


def mark_ball(
    centre: tuple[float, ...], radius: float
) -> tuple[list[Point], list[Point]]:
    """The cube corners and lattice points within `radius` of `centre`:
    (cubes, points)."""
    cx, cy, cz = centre
    r = math.ceil(radius) + 1
    cubes, points = [], []
    for x in range(math.floor(cx) - r, math.floor(cx) + r + 1):
        for y in range(math.floor(cy) - r, math.floor(cy) + r + 1):
            for z in range(math.floor(cz) - r, math.floor(cz) + r + 1):
                if (x - cx) ** 2 + (y - cy) ** 2 + (z - cz) ** 2 <= radius**2:
                    points.append((x, y, z))
                if (x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2 + (
                    z + 0.5 - cz
                ) ** 2 <= radius**2:
                    cubes.append((x, y, z))
    return cubes, points


def note_columns(world: World, points: list[Point]) -> None:
    """Notes the columns of a feature's points near enough the land's top
    for settling to see (and the columns whose cells' centres the points'
    pieces can lie over)."""
    reach = WORLD.settle_passes + 2 - WORLD.settle_band[0]
    highest: dict[Column, int] = {}
    for x, y, z in points:
        if y > highest.get((x, z), -1):
            highest[(x, z)] = y
    for (x, z), y in highest.items():
        if y + reach >= height_at(world, 2 * x, 2 * z):
            for column in ((x, z), (x - 1, z), (x, z - 1), (x - 1, z - 1)):
                world.feature_columns.setdefault(chunk_of_column(*column), set()).add(
                    column
                )


def worm_reach() -> float:
    """The furthest a worm carves from where it starts."""
    worms = WORLD.worms
    return worms.steps + worms.radius[0] + worms.radius[1] + 1


def feature_reach() -> int:
    """How many chunks away a chunk's features can reach."""
    reach = WORLD.crystal_radius[0] + WORLD.crystal_radius[1] + 1
    if WORLD.caves == "worms":
        reach = max(reach, worm_reach())
    return math.ceil(reach / CHUNK)


def carve_worm(world: World, chunk: Chunk, number: int) -> None:
    """A tunnel: a wandering walk from somewhere in the chunk."""
    seed, worms = world.spec.seed, WORLD.worms
    pick = lambda *k: hash_unit(seed, 7, *chunk, number, *k)  # noqa: E731
    x = (chunk[0] + pick(0)) * CHUNK
    z = (chunk[1] + pick(1)) * CHUNK
    y = 2 + pick(2) * (height_at(world, round(2 * x), round(2 * z)) - 3)
    yaw, pitch = pick(3) * 2 * math.pi, (pick(4) - 0.5) * 0.8
    for step in range(worms.steps):
        radius = worms.radius[0] + worms.radius[1] * pick(5, step)
        cubes, points = mark_ball((x, y, z), radius)
        world.carved_cubes.update(cubes)
        world.carved_points.update(points)
        note_columns(world, cubes + points)
        yaw += (pick(6, step) - 0.5) * worms.turn
        pitch = max(-worms.pitch, min(worms.pitch, pitch + (pick(7, step) - 0.5) * 0.5))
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
    cubes, points = mark_ball((x, y, z), radius)
    world.crystal_cubes.update(cubes)
    world.crystal_points.update(points)
    cells = [Cell(TET, 0, *p) for p in cubes]
    cells += [Cell(h, 0, *p) for p in points if sum(p) % 2 for h in HALVES]
    for cell in cells:
        world.crystals_by_chunk.setdefault(chunk_of(cell), []).append(cell)


def raise_spire(world: World, chunk: Chunk, number: int) -> None:
    """A column of light on the land."""
    seed = world.spec.seed
    pick = lambda k: hash_unit(seed, 13, *chunk, number, k)  # noqa: E731
    x = chunk[0] * CHUNK + int(pick(0) * CHUNK)
    z = chunk[1] * CHUNK + int(pick(1) * CHUNK)
    if pick(2) < WORLD.spire_skip:
        return
    ground = height_at(world, 2 * x + 1, 2 * z + 1)
    least, more = WORLD.spire_height
    top = min(world.spec.height, int(ground) + least + int(pick(3) * more))
    for y in range(int(ground), top):
        world.spire_cubes.add((x, y, z))
    world.spire_tops[chunk] = max(world.spire_tops.get(chunk, 0), top)


def feature_chunk(world: World, chunk: Chunk) -> None:
    """A chunk's own features (once)."""
    if chunk in world.featured:
        return
    world.featured.add(chunk)
    if WORLD.caves == "worms":
        for n in range(WORLD.worms.per_chunk):
            carve_worm(world, chunk, n)
    for n in range(WORLD.crystals_per_chunk):
        grow_crystal(world, chunk, n)
    for n in range(WORLD.spires_per_chunk):
        raise_spire(world, chunk, n)


def ensure_features(world: World, chunk: Chunk) -> None:
    """Every feature that can reach a chunk."""
    if chunk in world.reached:
        return
    for near in chunks_around(chunk, feature_reach()):
        feature_chunk(world, near)
    world.reached.add(chunk)


def generate_world(spec: WorldSpec) -> World:
    """A world from its seed: made as it's asked of."""
    return World(spec)


# endregion
# region materials


def is_inside(spec: WorldSpec, cell: Cell) -> bool:
    """Whether a level-0 cell is between the world's floor and top."""
    y = cell.point[1]
    if cell.kind == TET:
        return 0 <= y < spec.height
    return 0 < y < spec.height


def generate_material(world: World, cell: Cell) -> Material:
    """A level-0 cell's material, from the terrain and features, before
    settling."""
    spec = world.spec
    if not is_inside(spec, cell):
        return AIR
    cx, cy, cz = centre_of(cell)
    if cy < 1:
        return BEDROCK
    ensure_features(world, chunk_of(cell))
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
    """Whether bloom grows on the land at (x, z): in a patch."""
    spec = world.spec
    patch = fractal_noise_2d(
        spec.seed + 30, x / WORLD.bloom_scale, z / WORLD.bloom_scale, 2
    )
    return patch > WORLD.bloom_patch


def base_material(world: World, cell: Cell) -> Material:
    """A cell's generated material: its level-0 ancestor's, settled (its
    chunk filled first: what it doesn't hold is air)."""
    root = root_of(cell) if cell.level else cell
    found = world.materials.get(root)
    if found is None:
        chunk = chunk_of(root)
        if chunk in world.filled:
            return AIR
        fill_chunk(world, chunk)
        found = world.materials.get(root, AIR)
    return found


def fill_chunk(world: World, chunk: Chunk) -> None:
    """Every level-0 cell's material in a chunk, up to its top, settled:
    generate_material's answers, worked out a column at a time (their
    ground is the same), then settle_chunk's changes."""
    spec, materials = world.spec, world.materials
    top = chunk_top(world, chunk)
    spires, carved_cubes, carved_points = (
        world.spire_cubes,
        world.carved_cubes,
        world.carved_points,
    )
    crystal_cubes, crystal_points = world.crystal_cubes, world.crystal_points
    bloom_low, soil_low = WORLD.bloom_depth, WORLD.soil_depth

    def land(centre_y: float, ground: int, bloom: list) -> Material:
        if centre_y >= ground - bloom_low:
            if bloom[0] is None:
                bloom[0] = is_bloom_column(world, bloom[1], bloom[2])
            if bloom[0]:
                return BLOOM
        return SOIL if centre_y >= ground - soil_low else STONE

    for x, z in columns_of_chunk(chunk):
        ground = height_at(world, 2 * x + 1, 2 * z + 1)
        bloom = [None, x + 0.5, z + 0.5]
        for y in range(min(top, spec.height)):
            point, cy = (x, y, z), y + 0.5
            if cy < 1:
                found = BEDROCK
            elif point in spires:
                found = LIGHT
            elif cy >= ground or point in carved_cubes:
                found = AIR
            elif point in crystal_cubes:
                found = CRYSTAL
            else:
                found = land(cy, ground, bloom)
            materials[Cell(TET, 0, x, y, z)] = found
        ground = height_at(world, 2 * x, 2 * z)
        bloom = [None, x, z]
        for y in range(1, min(top, spec.height)):
            if not (x + y + z) % 2:
                continue
            point = (x, y, z)
            for kind, cy in ((HALVES[0], y + 0.25), (HALVES[1], y - 0.25)):
                if cy < 1:
                    found = BEDROCK
                elif cy >= ground or point in carved_points:
                    found = AIR
                elif point in crystal_points:
                    found = CRYSTAL
                else:
                    found = land(cy, ground, bloom)
                materials[Cell(kind, 0, x, y, z)] = found
    settle_chunk(world, chunk)
    world.filled.add(chunk)


# endregion
# region settling


def band_cells(world: World, columns: Iterable[Column]) -> list[Cell]:
    """The level-0 cells about the land's top (WORLD.settle_band) whose
    centres are in the columns given (a tetrahedron's centre is over its
    column's middle, a pyramid's over its corner)."""
    spec, low, high = world.spec, WORLD.settle_band[0], WORLD.settle_band[1]
    cells = []
    for x, z in columns:
        tet_top = height_at(world, 2 * x + 1, 2 * z + 1)
        for y in range(max(1, tet_top + low), min(spec.height, tet_top + high + 1)):
            cells.append(Cell(TET, 0, x, y, z))
        corner_top = height_at(world, 2 * x, 2 * z)
        for y in range(
            max(1, corner_top + low), min(spec.height, corner_top + high + 1)
        ):
            if (x + y + z) % 2:
                cells += [pyramid(0, (x, y, z), h) for h in HALVES]
    return cells


def columns_of_chunk(chunk: Chunk, margin: int = 0) -> list[Column]:
    x0, z0 = chunk[0] * CHUNK, chunk[1] * CHUNK
    return [
        (x, z)
        for x in range(x0 - margin, x0 + CHUNK + margin)
        for z in range(z0 - margin, z0 + CHUNK + margin)
    ]


def is_level_column(world: World, column: Column) -> bool:
    """Whether the land is level over and round a column, and no cave
    reaches it: settling leaves level land as it is."""
    if column in world.feature_columns.get(chunk_of_column(*column), ()):
        return False
    x2, z2 = 2 * column[0], 2 * column[1]
    here = height_at(world, x2, z2)
    return all(
        height_at(world, x2 + dx, z2 + dz) == here
        for dx in range(-2, 4)
        for dz in range(-2, 4)
    )


def is_level_round(world: World, chunk: Chunk) -> bool:
    """Whether the land is all at one height over a chunk and the chunks
    round it (which hold its margin), with no caves near its top (their
    features made first: see busy_columns)."""
    heights = set()
    for near in chunks_around(chunk, 1):
        height_at(world, 2 * near[0] * CHUNK, 2 * near[1] * CHUNK)  # made
        heights.update(h for row in world.heights[near] for h in row)
        if len(heights) > 1:
            return False
    return not any(world.feature_columns.get(near) for near in chunks_around(chunk, 1))


def busy_columns(world: World, chunk: Chunk) -> list[Column]:
    """The columns of a chunk and its margin (a column a pass, and one)
    that settling could change: those within the margin of a column that
    isn't level (see is_level_column). The rest it leaves as they are."""
    margin = WORLD.settle_passes + 1
    for near in chunks_around(chunk, 1):  # every cave the margin's columns could hold
        ensure_features(world, near)
    if is_level_round(world, chunk):
        return []
    region = columns_of_chunk(chunk, 2 * margin)
    rough = [c for c in region if not is_level_column(world, c)]
    near = {
        (x + dx, z + dz)
        for x, z in rough
        for dx in range(-margin, margin + 1)
        for dz in range(-margin, margin + 1)
    }
    return [c for c in columns_of_chunk(chunk, margin) if c in near]


def settle_chunk(world: World, chunk: Chunk) -> None:
    """Fills a chunk's gaps and drops its loose pieces (see above): each pass decides every cell from the last, over the chunk's band and a
    margin a cell wide each pass, from generated materials alone; the
    chunk's own cells are kept as their materials."""
    band = band_cells(world, busy_columns(world, chunk))
    materials = {cell: generate_material(world, cell) for cell in band}
    generated: dict[Cell, Material] = {}

    def material_of(cell: Cell) -> Material:
        found = materials.get(cell)
        if found is None:
            found = generated.get(cell)
            if found is None:
                found = generated[cell] = generate_material(world, cell)
        return found

    for _ in range(WORLD.settle_passes):
        changes = {}
        for cell in band:
            material = materials[cell]
            neighbours = face_neighbours_of(cell)
            solid = sum(material_of(n) != AIR for n in neighbours)
            if (
                material == AIR
                and solid >= len(neighbours) - 1
                and not is_carved(world, cell)
            ):
                ground = centre_of(cell)[1] + 1
                changes[cell] = land_material(world, cell, ground)
            elif material in SETTLED and solid <= 1:
                changes[cell] = AIR
        materials.update(changes)
    for cell, material in materials.items():
        if chunk_of(cell) == chunk:
            world.materials[cell] = material


def visible_floor(world: World, chunk: Chunk) -> int:
    """How low in a chunk the seed's land can be seen, with nothing dug:
    just under its lowest ground (what settling can open), or the floor if
    there are caves."""
    if WORLD.caves != "none":
        return 0
    height_at(world, 2 * chunk[0] * CHUNK, 2 * chunk[1] * CHUNK)  # made
    lowest = min(min(row) for row in world.heights[chunk])
    return max(0, lowest + WORLD.settle_band[0] - 2)


def level0_cells_of_chunk(world: World, chunk: Chunk, floor: int = 0) -> list[Cell]:
    """Every level-0 cell whose centre is in the chunk, from `floor` up to
    its top (nothing's solid above it)."""
    top = chunk_top(world, chunk)
    cells = []
    for x, z in columns_of_chunk(chunk):
        for y in range(floor, top):
            cells.append(Cell(TET, 0, x, y, z))
            if (x + y + z) % 2 and y > 0:
                cells += [Cell(h, 0, x, y, z) for h in HALVES]
    return cells


# endregion
# region ores


def bucket_of(point: tuple[float, float, float]) -> Point:
    return tuple(int(c // BUCKET) for c in point)  # type: ignore[return-value]


def bloom_candidates(world: World, chunk: Chunk) -> list[Cell]:
    """The level-0 cells near the top of the land in a chunk, in bloom
    patches: a tetrahedron's centre is over its column's middle, a
    pyramid's over a corner, so each is looked for under its own centre."""
    cells = []
    for x, z in columns_of_chunk(chunk):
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


def index_chunk(world: World, chunk: Chunk) -> None:
    """Every generated cell of ore in a chunk, by ore and bucket (once)."""
    if chunk in world.indexed:
        return
    world.indexed.add(chunk)
    ensure_features(world, chunk)
    candidates = world.crystals_by_chunk.get(chunk, []) + bloom_candidates(world, chunk)
    for cell in sorted(set(candidates)):
        material = base_material(world, cell)
        if material in ORES:
            buckets = world.ore_buckets.setdefault(material, {})
            buckets.setdefault(bucket_of(centre_of(cell)), []).append(cell)


def ores_in_bucket(world: World, ore: Material, bucket: Point) -> list[Cell]:
    """The level-0 cells of `ore` in a bucket, its chunk indexed first."""
    index_chunk(world, (bucket[0] * BUCKET // CHUNK, bucket[2] * BUCKET // CHUNK))
    return world.ore_buckets.get(ore, {}).get(bucket, [])


# endregion
# region starting


def is_level_land(spec: WorldSpec, column: Column, within: int) -> bool:
    """Whether the land is at the sea's level all round a column."""
    x, z = column
    return all(
        column_height(spec, x + dx + 0.5, z + dz + 0.5) == spec.sea_level
        for dx in range(-within, within + 1, max(1, within))
        for dz in range(-within, within + 1, max(1, within))
    )


def pick_spawn(spec: WorldSpec, number: int, taken: list[Column]) -> Column:
    """Player `number`'s start: a column picked from the seed, at least
    WORLD.spawn.min_distance from those taken, within a spread that widens
    every WORLD.spawn.tries misses; on level land if it can be."""
    spawn = WORLD.spawn
    fallback = None
    for attempt in range(spawn.tries * 8):
        spread = spawn.spread * (1 + attempt // spawn.tries)
        angle = 2 * math.pi * hash_unit(spec.seed, 17, number, attempt)
        reach = spread * math.sqrt(hash_unit(spec.seed, 19, number, attempt))
        column = (round(math.cos(angle) * reach), round(math.sin(angle) * reach))
        if any(math.dist(column, t) < spawn.min_distance for t in taken):
            continue
        if is_level_land(spec, column, spawn.flat_within):
            return column
        if fallback is None:
            fallback = column
    if fallback is None:
        raise ValueError(f"no room for player {number}: world.spawn is too tight")
    return fallback


def spawn_columns(world: World, count: int) -> list[Column]:
    """The first `count` players' start columns, each picked after those
    before it (so a player's start doesn't depend on how many follow)."""
    while len(world.spawns) < count:
        world.spawns.append(pick_spawn(world.spec, len(world.spawns), world.spawns))
    return world.spawns[:count]


# endregion
