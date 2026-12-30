"""World gen: the options a world is made by, and a look at one from above.

`star_seed world_gen` prints the world options in use, where each player
starts, and a map of the land round the starts, from the seed alone (the
heights before erosion, as the far land is drawn: nothing is made). The
same options go on every action (`--terrain`, `--caves`), or in a config
file under "world".
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

from .config import TERRAINS, CAVES, WORLD, section_data
from .players import peer_names
from .world import (
    Column,
    World,
    WorldSpec,
    column_height,
    generate_world,
    spawn_columns,
)

SHADES = " .:-=+*#%@"
"""A column's height over the plain, a slab a character (the plain blank)."""
SPAWN_MARKS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


@dataclass(frozen=True)
class WorldGenOptions:
    """What the CLI can set of how a world's made (None: as configured)."""

    terrain: str | None = None
    caves: str | None = None


def overrides_of(options: WorldGenOptions) -> dict:
    """The options as config data, to merge onto a config."""
    world = {"terrain": options.terrain, "caves": options.caves}
    world = {k: v for k, v in world.items() if v is not None}
    return {"world": world} if world else {}


def cli_flags_of(options: WorldGenOptions) -> list[str]:
    """The options as CLI flags, for a child peer."""
    flags = []
    if options.terrain is not None:
        flags += ["--terrain", options.terrain]
    if options.caves is not None:
        flags += ["--caves", options.caves]
    return flags


# region the look


def describe_options() -> str:
    """The world options in use, and what else each could be."""
    lines = [
        f"terrain   {WORLD.terrain}   (one of {', '.join(TERRAINS)})",
        f"caves     {WORLD.caves}   (one of {', '.join(CAVES)})",
        f"height    {WORLD.height}   sea level {WORLD.sea_level}",
        f"spawn     {json.dumps(section_data(WORLD.spawn))}",
        f"{WORLD.terrain:<9} {json.dumps(section_data(getattr(WORLD, WORLD.terrain)))}",
    ]
    if WORLD.caves == "worms":
        lines.append(f"worms     {json.dumps(section_data(WORLD.worms))}")
    return "\n".join(lines)


def map_bounds(starts: list[Column], span: int) -> tuple[int, int, int, int]:
    """(x0, z0, x1, z1): a square `span` columns across round the starts'
    middle, wider if they need it."""
    xs, zs = [s[0] for s in starts], [s[1] for s in starts]
    middle = ((min(xs) + max(xs)) // 2, (min(zs) + max(zs)) // 2)
    needed = max(max(xs) - min(xs), max(zs) - min(zs)) + 16
    half = max(span, needed) // 2
    return middle[0] - half, middle[1] - half, middle[0] + half, middle[1] + half


def land_map(spec: WorldSpec, starts: list[Column], span: int, width: int) -> list[str]:
    """The land from above, `width` characters across (each row two
    columns' worth deeper, as characters are tall), with the starts marked."""
    x0, z0, x1, z1 = map_bounds(starts, span)
    step = max(1, math.ceil((x1 - x0) / width))
    rows = []
    for z in range(z0, z1, 2 * step):
        row = []
        for x in range(x0, x1, step):
            rise = column_height(spec, x + 0.5, z + 0.5) - spec.sea_level
            row.append(SHADES[min(len(SHADES) - 1, max(0, rise))])
        rows.append(row)
    for number, (sx, sz) in enumerate(starts):
        i, j = (sz - z0) // (2 * step), (sx - x0) // step
        if 0 <= i < len(rows) and 0 <= j < len(rows[i]):
            rows[i][j] = SPAWN_MARKS[number % len(SPAWN_MARKS)]
    return ["".join(row) for row in rows]


def world_gen_report(seed: int, span: int = 160, width: int = 96) -> str:
    """The options in use, the starts, and the map (see the module's
    docstring)."""
    world: World = generate_world(WorldSpec(seed))
    names = peer_names()
    starts = spawn_columns(world, len(names))
    nearest = min(
        (math.dist(a, b) for i, a in enumerate(starts) for b in starts[i + 1 :]),
        default=math.inf,
    )
    lines = [f"seed {seed}", describe_options(), ""]
    for number, (name, start) in enumerate(zip(names, starts)):
        lines.append(
            f"{SPAWN_MARKS[number % len(SPAWN_MARKS)]}  {name:<10} starts at {start}"
        )
    if len(starts) > 1:
        lines.append(
            f"nearest two starts {nearest:.1f} apart (at least {WORLD.spawn.min_distance:g})"
        )
    x0, z0, x1, z1 = map_bounds(starts, span)
    lines += [
        "",
        f"x {x0}..{x1}, z {z0}..{z1} (blank: the plain; {SHADES[1:]}: a slab higher each)",
    ]
    lines += land_map(world.spec, starts, span, width)
    return "\n".join(lines)


# endregion
