"""Paths: where a worker means to walk and dig, planned over unit cubes.

A worker walks (motion.py): it falls where nothing holds it up and climbs
a slab at most, and it's nearly a slab across. So the way to anywhere is
over cubes a slab big: it stands in an open cube with something solid in
the cube under it, and from there it can

    walk   to a cube beside it (falling, if there's nothing under that)
    climb  to the cube beside and above it, onto the solid step beside
           it, with room over its head
    step   down to the cube beside and below it, through the cube beside

and a cube in the way that isn't open it digs out first: dearer, so a
worker keeps to the open and to the tunnels already dug, and the tunnels
it digs are straight and its stairs one slab up a slab across.

`plan_path` is A* over those moves (weighted, and as far as PLAN_BUDGET
cubes; short of the goal, it goes as near as it got, and plans on from
there). A cube is open when its sample points are all out of solid
pieces; bedrock, towers, buildings and the slab each stands on can't be
dug. A path is a brain's, never part of the game
state: a peer keeps each worker's (`Paths`) and plans again when the
goal moves or the worker is off it.
"""

from __future__ import annotations

import heapq
import itertools
import math
from dataclasses import dataclass, field

from .fractal import base_material, solid_leaf_at
from .honeycomb import Cell, Point, cell_of_key, centre_of, corners_of
from .motion import Position, building_box, is_in_box, tower_box
from .world import BEDROCK, World

# region cubes

SAMPLES: tuple[tuple[float, float, float], ...] = (
    (0.5, 0.15, 0.5),
    (0.5, 0.5, 0.5),
    (0.5, 0.85, 0.5),
    (0.15, 0.5, 0.5),
    (0.85, 0.5, 0.5),
    (0.5, 0.5, 0.15),
    (0.5, 0.5, 0.85),
)
"""Where in a cube (from its low corner) solid pieces are looked for."""
SIDES: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))
DIG_COST = 4.0
"""What a cube to dig out costs, against a cube's walk."""
CLIMB_COST = 1.5
FALL_COST = 0.25
"""A slab's fall."""
MOST_FALL = 8
"""The furthest a path falls at once."""
PLAN_BUDGET = 800
"""The most cubes a plan looks at."""
GREED = 1.5
"""How much a plan favours heading straight for its goal (over the cheapest)."""
ARRIVED = 1.5
"""A plan's done at a cube this near its goal."""
STUCK_TURNS = 4
"""Turns a worker can't walk on along its path before it plans again."""
GOAL_SLACK = 2.0
"""A path's kept while its goal stays this near where it was planned to."""
AT_ACROSS = 0.55
AT_UP = 1.05
"""How near a cube of its path (across, and up or down) a body is at it."""

Cube = Point
"""A unit cube, by its low corner."""
Box = tuple[Position, Position]


@dataclass
class Survey:
    """What a colony's plans have found of cubes, kept between plans:
    open (True), to dig (False), or never (None: bedrock, a foundation,
    out of the world, a tower or building). It's as of `marks` and
    `boxes` (the towers' and buildings'); `survey_state` brings it up to
    date, forgetting only the cubes about pieces whose marks changed."""

    cubes: dict[Cube, bool | None] = field(default_factory=dict)
    marks: dict[str, str] = field(default_factory=dict)
    boxes: tuple[Box, ...] = ()


def survey_of(state: dict) -> Survey:
    """A new survey, as of `state`."""
    survey = Survey()
    survey_state(survey, state)
    return survey


def boxes_of(state: dict) -> tuple[Box, ...]:
    """The towers' and buildings' boxes."""
    towers = (tower_box(t) for t in state["towers"].values())
    buildings = (building_box(b) for b in state.get("buildings", {}).values())
    return (*towers, *buildings)


def cubes_about(cell: Cell) -> list[Cube]:
    """The cubes a piece is in some of (its corners' bounds)."""
    scale = 1 << cell.level
    corners = [tuple(c / scale for c in corner) for corner in corners_of(cell)]
    low = [math.floor(min(axis)) for axis in zip(*corners)]
    high = [math.ceil(max(axis)) for axis in zip(*corners)]
    return list(itertools.product(*(range(lo, hi) for lo, hi in zip(low, high))))


def survey_state(survey: Survey, state: dict) -> None:
    """Bring a survey up to `state`: with other boxes, start over; else
    forget the cubes about each piece whose mark changed."""
    boxes, marks = boxes_of(state), state["cells"]
    if boxes != survey.boxes:
        survey.cubes.clear()
        survey.boxes = boxes
    elif marks != survey.marks:
        seen = survey.marks
        changed = {k for k, v in marks.items() if seen.get(k) != v}
        changed.update(k for k in seen if k not in marks)
        for key in changed:
            for cube in cubes_about(cell_of_key(key)):
                survey.cubes.pop(cube, None)
    if marks != survey.marks:
        survey.marks = dict(marks)


def cube_of(point: Position, radius: float) -> Cube:
    """The cube a body of `radius` standing at `point` stands in."""
    x, y, z = point
    return math.floor(x), math.floor(y - radius + 1 / 64), math.floor(z)


def cube_centre(cube: Cube, radius: float) -> Position:
    """Where a body of `radius` stands in a cube: on its floor."""
    x, y, z = cube
    return x + 0.5, y + radius + 1 / 64, z + 0.5


def cube_solids(world: World, marks: dict, cube: Cube) -> list[Cell]:
    """The solid pieces at a cube's sample points."""
    x, y, z = cube
    found = (
        solid_leaf_at(world, marks, (x + dx, y + dy, z + dz)) for dx, dy, dz in SAMPLES
    )
    return [cell for cell in found if cell is not None]


def is_foundation_of(boxes: tuple[Box, ...], cell: Cell) -> bool:
    """Whether a piece is the slab one of `boxes` stands on (under its
    footprint), which workers leave be."""
    x, y, z = centre_of(cell)
    return any(
        low[0] <= x <= high[0] and low[2] <= z <= high[2] and low[1] - 1 <= y <= low[1]
        for low, high in boxes
    )


def is_foundation(state: dict, cell: Cell) -> bool:
    """Whether a piece is the slab a tower or building stands on."""
    return is_foundation_of(boxes_of(state), cell)


def is_undiggable(world: World, state: dict, cell: Cell) -> bool:
    return base_material(world, cell) == BEDROCK or is_foundation(state, cell)


def look_at(world: World, state: dict, survey: Survey, cube: Cube) -> bool | None:
    """Whether a cube's open (True), to dig (False), or never (None)."""
    if cube in survey.cubes:
        return survey.cubes[cube]
    spec = world.spec
    x, y, z = cube
    centre = (x + 0.5, y + 0.5, z + 0.5)
    if not (0 <= x < spec.width and 0 <= y < spec.height and 0 <= z < spec.depth):
        found: bool | None = None
    elif any(is_in_box(centre, box, 0.0) for box in survey.boxes):
        found = None
    else:
        solids = cube_solids(world, state["cells"], cube)
        if not solids:
            found = True
        elif any(
            base_material(world, c) == BEDROCK or is_foundation_of(survey.boxes, c)
            for c in solids
        ):
            found = None
        else:
            found = False
    survey.cubes[cube] = found
    return found


def is_footing(world: World, state: dict, survey: Survey, cube: Cube) -> bool:
    """Whether a body in `cube` stands on something: the cube under it
    isn't open (or is the world's floor)."""
    below = (cube[0], cube[1] - 1, cube[2])
    return below[1] < 0 or look_at(world, state, survey, below) is not True


# endregion
# region planning


@dataclass
class Path:
    """A worker's way to a goal: the cubes it means to pass, in order."""

    goal: Position
    cubes: list[Cube] = field(default_factory=list)
    stuck: int = 0
    """Turns in a row it couldn't walk on along it."""


@dataclass
class Paths:
    """A colony's workers' paths, by name, and what its plans have found."""

    ways: dict[str, Path] = field(default_factory=dict)
    survey: Survey = field(default_factory=Survey)


def dig_cost(
    world: World, state: dict, survey: Survey, cubes: list[Cube]
) -> float | None:
    """What clearing `cubes` costs (None: one can't be)."""
    cost = 0.0
    for cube in cubes:
        found = look_at(world, state, survey, cube)
        if found is None:
            return None
        cost += 0.0 if found else DIG_COST
    return cost


def landing_of(world: World, state: dict, survey: Survey, cube: Cube) -> Cube | None:
    """Where a body that walks into `cube` comes to rest: there, or as
    far as MOST_FALL under it (None: further)."""
    for _ in range(MOST_FALL + 1):
        if is_footing(world, state, survey, cube):
            return cube
        cube = (cube[0], cube[1] - 1, cube[2])
    return None


def moves_from(
    world: World, state: dict, survey: Survey, here: Cube
) -> list[tuple[Cube, float]]:
    """Where a body standing in `here` can go next, and what it costs."""
    x, y, z = here
    moves: list[tuple[Cube, float]] = []
    for dx, dz in SIDES:
        beside = (x + dx, y, z + dz)
        cost = dig_cost(world, state, survey, [beside])
        if cost is not None:
            landed = landing_of(world, state, survey, beside)
            if landed is not None:
                fall = (y - landed[1]) * FALL_COST
                moves.append((landed, 1.0 + cost + fall))
        if look_at(world, state, survey, beside) is False:
            up = (x + dx, y + 1, z + dz)  # onto `beside`, as a step
            cost = dig_cost(world, state, survey, [(x, y + 1, z), up])
            if cost is not None:
                moves.append((up, CLIMB_COST + cost))
        down = (x + dx, y - 1, z + dz)
        cost = dig_cost(world, state, survey, [beside, down])
        if cost is not None and is_footing(world, state, survey, down):
            moves.append((down, CLIMB_COST + cost))
    return moves


def plan_path(
    world: World,
    state: dict,
    survey: Survey,
    start: Cube,
    goal: Position,
    radius: float,
) -> list[Cube]:
    """The cubes from `start` toward `goal` (see above), by what `survey`
    has found (and finds) of `state`: the first is `start`; the last is
    within ARRIVED of the goal, or as near as the plan got."""
    survey_state(survey, state)

    def distance(cube: Cube) -> float:
        return math.dist(cube_centre(cube, radius), goal)

    came: dict[Cube, Cube | None] = {start: None}
    spent = {start: 0.0}
    order = itertools.count()
    frontier = [(GREED * distance(start), next(order), start)]
    best = start
    for _ in range(PLAN_BUDGET):
        if not frontier:
            break
        _, _, cube = heapq.heappop(frontier)
        if distance(cube) < distance(best):
            best = cube
        if distance(cube) <= ARRIVED:
            best = cube
            break
        for nxt, cost in moves_from(world, state, survey, cube):
            total = spent[cube] + cost
            if total < spent.get(nxt, math.inf):
                spent[nxt], came[nxt] = total, cube
                heapq.heappush(
                    frontier, (total + GREED * distance(nxt), next(order), nxt)
                )
    path = [best]
    while (before := came[path[-1]]) is not None:
        path.append(before)
    return path[::-1]


def to_clear(here: Cube, nxt: Cube) -> list[Cube]:
    """The cubes a move from `here` to `nxt` passes through, that must
    be open: up, the head room and `nxt`; down, the cube beside and
    `nxt`; else `nxt`."""
    if nxt[1] > here[1]:
        return [(here[0], here[1] + 1, here[2]), nxt]
    if nxt[1] < here[1]:
        return [(nxt[0], here[1], nxt[2]), nxt]
    return [nxt]


def is_at(here: Position, cube: Cube, radius: float) -> bool:
    """Whether a body's at a cube of its path: within half a cube of its
    middle across, and a slab of its floor (a floor's pieces needn't be
    level with the cube's, so a body may stand a little high or low)."""
    x, y, z = cube_centre(cube, radius)
    return (
        abs(here[0] - x) <= AT_ACROSS
        and abs(here[2] - z) <= AT_ACROSS
        and abs(here[1] - y) <= AT_UP
    )


def path_ahead(
    paths: Paths,
    world: World,
    state: dict,
    drone: str,
    here: Position,
    goal: Position,
    radius: float,
) -> list[Cube]:
    """The rest of a worker's path to `goal` from where it is: its own,
    if its goal's much the same (GOAL_SLACK) and it's at one of the
    path's next cubes (and not at the end of a plan that fell short);
    else a new plan."""
    path = paths.ways.get(drone)
    if path is not None and math.dist(path.goal, goal) <= GOAL_SLACK:
        reached = [i for i, c in enumerate(path.cubes[:3]) if is_at(here, c, radius)]
        if reached:
            if reached[-1]:
                path.stuck = 0  # on along it
            del path.cubes[: reached[-1]]
            if len(path.cubes) > 1 or math.dist(here, goal) <= ARRIVED + 1:
                return path.cubes  # (at a plan's end short of the goal: plan on)
    cubes = plan_path(world, state, paths.survey, cube_of(here, radius), goal, radius)
    paths.ways[drone] = Path(goal, cubes)
    return cubes


def is_path_stuck(paths: Paths, drone: str) -> bool:
    """Count a turn a worker couldn't walk on along its path: whether
    that's STUCK_TURNS in a row."""
    path = paths.ways.get(drone)
    if path is None:
        return True
    path.stuck += 1
    return path.stuck >= STUCK_TURNS


def forget_path(paths: Paths, drone: str) -> None:
    paths.ways.pop(drone, None)


# endregion
