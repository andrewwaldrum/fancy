"""Bots: what a colony's bots do next, decided by the peer that owns
it.

A bot's brain runs only on its owner; the other peers replay the
effects it writes. It reads its owner's replica, so it may act on news a
little old; the rules (effects.py) drop whatever isn't legal any more.

Each step the colony hands out jobs (`assign_jobs`), from its plan
(plans.py):

    build    one bot raises the building the step needs, or strings
             the line it needs, once the bank covers it
    courier  bots carry power to what needs it and isn't wired to a
             panel: a working factory, the tower when the step spends its
             power, a bot run flat
    fit      a bot without an add-on the bank holds goes home for it
    gather   the rest gather what the colony lacks

and each bot does one thing, the first that applies:

    wait     no power left to move: until another shares some
    charge   low on power (too low to go far and get back): to the
             nearest tower or panel with some; with none, it waits by
             its tower
    home     full (BOTS.carry shards): to its tower, and deposit there
    its job  as above
    mine     strike the nearest piece of crystal in reach: it splits,
             and its finest pieces are gathered as shards (bloom: pick)
    seek     walk toward the nearest crystal in BOTS.sight (bloom: forage)
    dig      strike what's in the way of its body: a tunnel ahead, or a
             stair down or up when what it wants is lower or higher
    roam     on along its heading, over the land or through it

Bots walk (motion.py), BOTS.bot_speed a step: they fall where nothing
holds them up and climb a slab at most, so they dig to go anywhere else,
and a bot nearly a slab across needs a tunnel as big.
A bot's heading, and where its colony means to build, are its
owner's memory, not part of the game state.
"""

from __future__ import annotations

import itertools
import math
import random
from dataclasses import dataclass, field

from .economy import (
    ADDONS,
    BLOOM_SHARDS,
    CRYSTAL_SHARDS,
    FACTORY,
    SOLAR,
    BuildingKind,
    Good,
    Power,
    cargo_of,
    is_covered,
    level_power,
    bot_capacity,
)
from .effects import (
    TOWER_SUFFIX,
    BotId,
    Effect,
    GameState,
    Holder,
    HolderId,
    Owner,
    Task,
    buildings_of,
    charge_effect,
    deposit_effect,
    bot_top,
    bots_of,
    erect_effect,
    holder_centre,
    holder_of,
    is_bot_free,
    is_near_holder,
    is_near_tower,
    is_open_spot,
    move_effect,
    share_effect,
    strike_effect,
    tower_centre,
    tower_id,
    wire_effect,
)
from .fractal import leaves_of, solid_leaf_at
from .honeycomb import Cell, Point, cell_key, centre_of
from .motion import (
    PROBES,
    Position,
    is_walk_legal,
    landing,
    position_of,
    walk,
)
from .paths import (
    Cube,
    Paths,
    cube_centre,
    cube_solids,
    forget_path,
    is_path_stuck,
    is_foundation,
    is_undiggable,
    path_ahead,
    to_clear,
)
from .plans import (
    ADDON,
    FACTORIES,
    LINES,
    SOLARS,
    TOWER,
    MAKE_BOTS,
    Step,
    Strategy,
    current_step,
    is_connected,
    is_fed_by_solar,
    step_cost,
    wanted_resources,
)
from .world import BLOOM, CRYSTAL, Material, World, bucket_of, height_at, ores_in_bucket
from .config import BOTS, ECONOMY, MOTION, RULES

"""How far (in columns) from its tower a colony builds."""
ORE_OF: dict[Good, Material] = {CRYSTAL_SHARDS: CRYSTAL, BLOOM_SHARDS: BLOOM}
SEEK_TASK: dict[Good, Task] = {CRYSTAL_SHARDS: "seek", BLOOM_SHARDS: "forage"}
STRIKE_TASK: dict[Good, Task] = {CRYSTAL_SHARDS: "mine", BLOOM_SHARDS: "pick"}

Heading = float
"""A roaming bot's yaw, in degrees (0 toward -z, 90 toward +x)."""

# region jobs

JobKind = str
GATHER: JobKind = "gather"
ERECT: JobKind = "erect"
WIRE: JobKind = "wire"
COURIER: JobKind = "courier"
FIT: JobKind = "fit"


@dataclass(frozen=True)
class Job:
    """What the colony has a bot do.

    Attributes:
        kind: gather, erect, wire, courier, or fit.
        target: What to erect (a building kind), wire from, or carry
            power to (a holder).
        other: The new building's id (erect), or the line's other end.
        cube: Where to erect.
    """

    kind: JobKind
    target: str = ""
    other: str = ""
    cube: Point | None = None


GATHERING = Job(GATHER)


@dataclass
class ColonyMemory:
    """What a colony's peer remembers between steps (never synced)."""

    headings: dict[BotId, Heading] = field(default_factory=dict)
    paths: Paths = field(default_factory=Paths)
    """Where each bot means to walk and dig (paths.py)."""
    spots: dict[BuildingKind, Point] = field(default_factory=dict)
    """Where it means to build each kind next."""
    recent: dict[BotId, list[Position]] = field(default_factory=dict)
    """Where each bot has been, its last BOTS.stuck_turns turns."""
    wandering: dict[BotId, int] = field(default_factory=dict)
    """Turns a stuck bot roams for before it tries again."""


def note_progress(
    memory: ColonyMemory, bot: BotId, here: Position, effect: Effect | None
) -> None:
    """Remember where a bot was; one that's only shuffled about
    (moves, or nothing) in a span of BOTS.stuck_span for BOTS.stuck_turns turns is
    stuck, and goes wandering for BOTS.wander_turns."""
    if effect is not None and effect[0] != "move":
        memory.recent.pop(bot, None)  # it did something
        return
    recent = memory.recent.setdefault(bot, [])
    recent.append(here)
    del recent[: -BOTS.stuck_turns]
    if len(recent) == BOTS.stuck_turns and span_of(recent) < BOTS.stuck_span:
        memory.wandering[bot] = BOTS.wander_turns
        memory.headings.pop(bot, None)
        recent.clear()


def span_of(points: list[Position]) -> float:
    """The widest a set of points spreads on any axis."""
    return max(max(axis) - min(axis) for axis in zip(*points))


def is_wandering(memory: ColonyMemory, bot: BotId) -> bool:
    """Whether a stuck bot is still wandering (counting the turn)."""
    left = memory.wandering.get(bot, 0)
    if left:
        memory.wandering[bot] = left - 1
    return left > 0


def build_levels() -> tuple[int, ...]:
    """The levels about its tower's a colony builds at, nearest first:
    within a line's reach."""
    reach = int(ECONOMY.line_reach)
    return tuple(sorted(range(-reach + 1, reach), key=abs))


def choose_heading(rng: random.Random, heading: Heading | None) -> Heading:
    """The same heading, mostly; now and then (or with none) a new one."""
    if heading is None or rng.random() < BOTS.turn_chance:
        return float(rng.randrange(0, 360, 15))
    return heading


def building_spot(
    world: World, state: GameState, owner: Owner, kind: BuildingKind
) -> Point | None:
    """An open cube for a building near the tower: within BOTS.build_ring
    columns, nearest the tower's level first, and near enough the tower
    to wire to it (a panel under a hill may climb to the sky)."""
    tower = state["towers"][owner]
    tx, ty, tz = tower["x"], tower["y"], tower["z"]
    centre = tower_centre(tower)
    for radius in range(BOTS.build_ring[0], BOTS.build_ring[1] + 1):
        for dx, dz in itertools.product(range(-radius, radius + 1), repeat=2):
            if max(abs(dx), abs(dz)) != radius:
                continue
            for dy in build_levels():
                cube = (tx + dx, ty + dy, tz + dz)
                spot = (cube[0] + 0.5, cube[1] + 0.5, cube[2] + 0.5)
                if math.dist(spot, centre) > ECONOMY.line_reach - 1:
                    continue
                if is_open_spot(world, state, cube, kind):
                    return cube
    return None


def remembered_spot(
    world: World,
    state: GameState,
    owner: Owner,
    kind: BuildingKind,
    memory: ColonyMemory,
) -> Point | None:
    """Where the colony means to build `kind`: as remembered, while it's
    still open; else a new spot."""
    cube = memory.spots.get(kind)
    if cube is None or not is_open_spot(world, state, cube, kind):
        cube = building_spot(world, state, owner, kind)
        if cube is None:
            memory.spots.pop(kind, None)
        else:
            memory.spots[kind] = cube
    return cube


def next_building_id(state: GameState, owner: Owner, kind: BuildingKind) -> str:
    numbers = [
        int(b.rsplit(kind, 1)[1])
        for b in buildings_of(state, owner, kind)
        if b.rsplit(kind, 1)[1].isdigit()
    ]
    return f"{owner}.{kind}{max(numbers, default=-1) + 1}"


def line_job(state: GameState, owner: Owner) -> Job | None:
    """A line joining the first unjoined building to the tower, or to the
    nearest joined building or tower in reach."""
    joined = [tower_id(owner)] + [
        b for b in buildings_of(state, owner) if is_connected(state, b, owner)
    ]
    for name in buildings_of(state, owner):
        if name in joined:
            continue
        here = holder_centre(holder_of(state, name))
        near = [
            j
            for j in joined
            if math.dist(here, holder_centre(holder_of(state, j))) <= ECONOMY.line_reach
        ]
        if near:
            other = min(
                near, key=lambda j: math.dist(here, holder_centre(holder_of(state, j)))
            )
            return Job(WIRE, name, other)
    return None


def build_job(
    world: World,
    state: GameState,
    owner: Owner,
    step: Step | None,
    memory: ColonyMemory,
) -> Job | None:
    """What the step has built, once the bank covers it."""
    if step is None:
        return None
    tower = state["towers"][owner]
    if not is_covered(tower, step_cost(state, owner, step)):
        return None
    if step.kind in (FACTORIES, SOLARS):
        kind = FACTORY if step.kind == FACTORIES else SOLAR
        cube = remembered_spot(world, state, owner, kind, memory)
        if cube is not None:
            return Job(ERECT, kind, next_building_id(state, owner, kind), cube)
    if step.kind == LINES:
        return line_job(state, owner)
    return None


def job_power(job: Job) -> Power:
    if job.kind == ERECT:
        return ECONOMY.buildings[job.target].power
    return ECONOMY.line_power if job.kind == WIRE else 0


def needs_power(state: GameState, owner: Owner, step: Step | None) -> list[HolderId]:
    """What a courier should carry power to: what needs it and isn't fed by
    a panel through lines."""
    needy = []
    for name in buildings_of(state, owner, FACTORY):
        factory = state["buildings"][name]
        short = factory["power"] < ECONOMY.factory_power * BOTS.factory_short_pulses
        if short and factory["making"] and not is_fed_by_solar(state, name):
            needy.append(name)
    tower = state["towers"][owner]
    if step is not None and step.kind in (MAKE_BOTS, TOWER):
        wanted = max(ECONOMY.bot_power, level_power(tower["levels"]))
        if tower["power"] < wanted and buildings_of(state, owner, SOLAR):
            if not is_fed_by_solar(state, tower_id(owner)):
                needy.append(tower_id(owner))
    for bot in bots_of(state, owner):
        if state["bots"][bot]["power"] < BOTS.flat:
            needy.append(bot)
    return needy


def power_short(state: GameState, target: HolderId) -> Power:
    """How much a holder that needs power (see needs_power) is short of not
    needing it."""
    if target in state["buildings"]:
        have = state["buildings"][target]["power"]
        return ECONOMY.factory_power * BOTS.factory_short_pulses - have
    if target in state["bots"]:
        return BOTS.flat - state["bots"][target]["power"]
    tower = state["towers"][target.removesuffix(TOWER_SUFFIX)]
    return max(ECONOMY.bot_power, level_power(tower["levels"])) - tower["power"]


def is_loaded_for(state: GameState, bot: BotId, target: HolderId) -> bool:
    """Whether a courier holds enough to set out: BOTS.courier_loaded of
    its capacity, or what it can spare covers what the target's short of
    (so a colony whose bots can't charge up still feeds its factory)."""
    found = state["bots"][bot]
    capacity = bot_capacity(found)
    spare = found["power"] - int(capacity * BOTS.courier_keeps)
    return found["power"] >= capacity * BOTS.courier_loaded or spare >= max(
        1, power_short(state, target)
    )


def assign_jobs(
    world: World,
    state: GameState,
    owner: Owner,
    strategy: Strategy,
    memory: ColonyMemory,
) -> dict[BotId, Job]:
    """Hands out the colony's jobs (see above); a bot not named
    gathers."""
    if owner not in state["towers"]:
        return {}
    bots = state["bots"]
    free = [d for d in bots_of(state, owner) if bots[d]["power"] >= BOTS.flat]
    step = current_step(state, owner, strategy)
    jobs: dict[BotId, Job] = {}
    build = build_job(world, state, owner, step, memory)
    if build is not None and free:
        able = [
            d for d in free if bots[d]["power"] >= job_power(build) + BOTS.source_min
        ]
        builder = able[0] if able else max(free, key=lambda d: bots[d]["power"])
        jobs[builder] = build
        free.remove(builder)
    for target in needs_power(state, owner, step):
        couriers = [d for d in free if d != target]
        if not couriers:
            break
        courier = max(couriers, key=lambda d: (bots[d]["power"], d))
        if bots[courier]["power"] < bot_capacity(bots[courier]) * BOTS.courier_keeps:
            break
        jobs[courier] = Job(COURIER, target)
        free.remove(courier)
    tower = state["towers"][owner]
    for bot in free:
        if any(tower[a] > 0 and a not in bots[bot]["addons"] for a in ADDONS):
            jobs[bot] = Job(FIT)
    return jobs


# endregion
# region moving


def nearest_ore(
    world: World, state: GameState, here: Position, ore: Material
) -> Cell | None:
    """The nearest cell of `ore` in BOTS.sight with pieces left to take (not
    a foundation's)."""
    bx, by, bz = bucket_of(here)
    nearby = [
        cell
        for dx, dy, dz in itertools.product((-1, 0, 1), repeat=3)
        for cell in ores_in_bucket(world, ore, (bx + dx, by + dy, bz + dz))
    ]
    nearby.sort(key=lambda c: math.dist(centre_of(c), here))
    for cell in nearby:
        if math.dist(centre_of(cell), here) > BOTS.sight:
            break
        leaves = leaves_of(world, state["cells"], cell)
        if any(not is_foundation(state, leaf) for leaf in leaves):
            return cell
    return None


def nearest_leaf(
    world: World, state: GameState, root: Cell, here: Position
) -> Cell | None:
    """The piece left of a cell nearest `here` (not a foundation's)."""
    leaves = [
        c for c in leaves_of(world, state["cells"], root) if not is_foundation(state, c)
    ]
    return min(leaves, key=lambda c: math.dist(centre_of(c), here), default=None)


def strike_if_in_reach(
    world: World,
    state: GameState,
    bot: BotId,
    root: Cell,
    here: Position,
    task: Task,
) -> Effect | None:
    leaf = nearest_leaf(world, state, root, here)
    if leaf is not None and math.dist(centre_of(leaf), here) <= RULES.reach:
        return strike_effect(bot, cell_key(leaf), task)
    return None


def nearest_solid(
    world: World, state: GameState, cube: Cube, here: Position
) -> Cell | None:
    """The solid piece in a cube nearest `here` a bot may dig."""
    solids = [
        c
        for c in cube_solids(world, state["cells"], cube)
        if not is_foundation(state, c)
    ]
    return min(solids, key=lambda c: math.dist(centre_of(c), here), default=None)


def dig_along(
    world: World, state: GameState, bot: BotId, here: Position, target: Position
) -> Effect | None:
    """A strike at the first solid piece on the straight way to `target`,
    if it's in reach and may be dug."""
    gap = [t - h for t, h in zip(target, here)]
    distance = math.sqrt(sum(g * g for g in gap))
    for i in range(1, int(min(distance, RULES.reach) / BOTS.along) + 1):
        point = tuple(h + g * i * BOTS.along / distance for h, g in zip(here, gap))
        leaf = solid_leaf_at(world, state["cells"], point)  # type: ignore[arg-type]
        if leaf is None:
            continue
        if (
            is_undiggable(world, state, leaf)
            or math.dist(centre_of(leaf), here) > RULES.reach
        ):
            return None
        return strike_effect(bot, cell_key(leaf), "dig")
    return None


def is_nearer(here: Position, there: Position, aim: Position) -> bool:
    """Whether a step gets nearer `aim`: nearer, or nearer across and no
    further up or down."""
    if math.dist(there, aim) < math.dist(here, aim) - BOTS.min_step:
        return True
    across = math.hypot(there[0] - aim[0], there[2] - aim[2])
    was = math.hypot(here[0] - aim[0], here[2] - aim[2])
    return across < was - BOTS.min_step / 2 and abs(there[1] - aim[1]) <= abs(
        here[1] - aim[1]
    )


def dig_ahead(
    world: World, state: GameState, bot: BotId, here: Position, aim: Position
) -> Effect | None:
    """A strike at what's in the way of the bot's body a step toward
    `aim` (never the floor under it), if it's in reach and may be dug;
    else at the first solid piece on the straight way."""
    gap_x, gap_z = aim[0] - here[0], aim[2] - here[2]
    flat = math.hypot(gap_x, gap_z)
    if flat > BOTS.min_step:
        step = min(BOTS.bot_speed, flat) / flat
        ahead = (here[0] + gap_x * step, here[1], here[2] + gap_z * step)
        reach = MOTION.bot_radius + MOTION.probe_margin
        probes = (
            tuple(c + p * reach for c, p in zip(ahead, probe))
            for probe in PROBES
            if probe[1] >= 0
        )
        leaves = {solid_leaf_at(world, state["cells"], p) for p in probes} - {None}
        diggable = [
            c
            for c in leaves
            if not is_undiggable(world, state, c)
            and math.dist(centre_of(c), here) <= RULES.reach
        ]
        if diggable:
            leaf = min(diggable, key=lambda c: math.dist(centre_of(c), ahead))
            return strike_effect(bot, cell_key(leaf), "dig")
    return dig_along(world, state, bot, here, aim)


def walk_effect(
    world: World,
    state: GameState,
    bot: BotId,
    here: Position,
    aim: Position,
    task: Task,
) -> Effect | None:
    """A walking step across toward `aim` (as much as BOTS.bot_speed), if
    it gets nearer it."""
    top = bot_top(world)
    gap_x, gap_z = aim[0] - here[0], aim[2] - here[2]
    flat = math.hypot(gap_x, gap_z)
    if flat < BOTS.min_step:
        return None
    step = min(BOTS.bot_speed, flat) / flat
    there = walk(
        world, state, here, (gap_x * step, gap_z * step), MOTION.bot_radius, top
    )
    if is_nearer(here, there, aim) and is_walk_legal(
        world, state, here, there, MOTION.bot_radius, top, RULES.bot_move
    ):
        return move_effect(bot, there, task)
    return None


def step_toward(
    world: World,
    state: GameState,
    paths: Paths,
    bot: BotId,
    here: Position,
    target: Position,
    task: Task,
) -> Effect | None:
    """A step along the bot's path to `target` (paths.py): falling
    first, if nothing holds it up; digging out the next cube of the path,
    if it isn't open; else walking into it. On its last cube (or off its
    path), it walks straight for the target, or digs what's in the
    straight way."""
    fallen = landing(world, state, here, MOTION.bot_radius, bot_top(world))
    if fallen is not None:
        return move_effect(bot, fallen, task)
    cubes = path_ahead(paths, world, state, bot, here, target, MOTION.bot_radius)
    if len(cubes) < 2:
        walked = walk_effect(world, state, bot, here, target, task)
        if walked is not None:
            return walked
        return dig_ahead(world, state, bot, here, target)
    aim = cube_centre(cubes[1], MOTION.bot_radius)
    for cube in to_clear(cubes[0], cubes[1]):
        leaf = nearest_solid(world, state, cube, here)
        if leaf is not None and math.dist(centre_of(leaf), here) <= RULES.reach:
            return strike_effect(bot, cell_key(leaf), "dig")
    walked = walk_effect(world, state, bot, here, aim, task)
    if walked is not None:
        return walked
    dug = dig_ahead(world, state, bot, here, aim)  # dig its own way on
    if dug is None or is_path_stuck(paths, bot):
        forget_path(paths, bot)
    return dug


def roam(
    world: World,
    state: GameState,
    paths: Paths,
    bot: BotId,
    here: Position,
    heading: Heading,
) -> Effect | None:
    """On along the heading, over the land (or through it)."""
    angle = math.radians(heading)
    target = (
        here[0] + math.sin(angle) * BOTS.roam_ahead,
        here[1],
        here[2] - math.cos(angle) * BOTS.roam_ahead,
    )
    return step_toward(world, state, paths, bot, here, target, "roam")


def beside(centre: Position, here: Position) -> Position:
    """Where a bot stands to reach a cube at `centre`: a slab and a
    bit from it, on its side toward `here`, at its height."""
    gap_x, gap_z = here[0] - centre[0], here[2] - centre[2]
    flat = math.hypot(gap_x, gap_z)
    unit = (gap_x / flat, gap_z / flat) if flat > 1e-6 else (1.0, 0.0)
    return (
        centre[0] + unit[0] * BOTS.beside,
        centre[1],
        centre[2] + unit[1] * BOTS.beside,
    )


def approach_point(holder: Holder, here: Position) -> Position:
    """Where a bot heads to reach a holder: beside a tower's base or
    a building, a body's centre."""
    if holder.kind == "tower":
        return beside(tower_centre(holder.thing), here)
    centre = holder_centre(holder)
    return centre if holder.kind in ("bot", "ship") else beside(centre, here)


def go_to_holder(
    world: World,
    state: GameState,
    paths: Paths,
    bot: BotId,
    here: Position,
    name: HolderId,
    task: Task,
    act: Effect,
) -> Effect | None:
    """`act` when beside the holder, else a step toward it."""
    holder = holder_of(state, name)
    if holder is None:
        return None
    if is_near_holder(holder, here, RULES.build_reach - BOTS.reach_margin):
        return act
    return step_toward(
        world, state, paths, bot, here, approach_point(holder, here), task
    )


# endregion
# region what a bot does


def tower_reserve(tower: dict) -> Power:
    """What a tower keeps for itself, for a bot or a level."""
    return max(ECONOMY.bot_power, level_power(tower["levels"]))


def spare_power(state: GameState, name: HolderId) -> Power:
    """What a bot may take from a source: a panel's all, a tower's
    above its reserve."""
    holder = holder_of(state, name)
    if holder is None:
        return 0
    keep = tower_reserve(holder.thing) if holder.kind == "tower" else 0
    return max(0, holder.thing["power"] - keep)


def power_sources(
    state: GameState, owner: Owner, exclude: HolderId = ""
) -> list[HolderId]:
    """Where a bot may charge: its panels, and its tower, with power to
    spare."""
    names = [tower_id(owner), *buildings_of(state, owner, SOLAR)]
    return [
        n for n in names if n != exclude and spare_power(state, n) >= BOTS.source_min
    ]


def go_charge(
    world: World,
    state: GameState,
    paths: Paths,
    bot: BotId,
    here: Position,
    owner: Owner,
    exclude: HolderId = "",
) -> Effect | None:
    """To the nearest source with power, and charge there; with none, to
    the tower to wait (None once beside it)."""
    sources = power_sources(state, owner, exclude)
    if not sources:
        tower = state["towers"][owner]
        if is_near_tower(tower, here, RULES.build_reach - BOTS.reach_margin):
            return None
        return step_toward(
            world,
            state,
            paths,
            bot,
            here,
            beside(tower_centre(tower), here),
            "charge",
        )
    source = min(
        sources, key=lambda n: math.dist(here, holder_centre(holder_of(state, n)))
    )
    act = charge_effect(bot, source, spare_power(state, source))
    return go_to_holder(world, state, paths, bot, here, source, "charge", act)


def power_to_get_back(state: GameState, here: Position, owner: Owner) -> Power:
    """What a bot needs to reach its tower or nearest panel from
    `here`, BOTS.get_back times over (paths wind and dig)."""
    names = [tower_id(owner), *buildings_of(state, owner, SOLAR)]
    distance = min(math.dist(here, holder_centre(holder_of(state, n))) for n in names)
    return (
        int(BOTS.get_back * distance / BOTS.bot_speed) * ECONOMY.move_power
        + BOTS.source_min
    )


def is_low(state: GameState, found: dict, here: Position) -> bool:
    """Whether a bot should charge now: below BOTS.low_power of its
    capacity, or near what it needs to get back."""
    floor = max(
        bot_capacity(found) * BOTS.low_power,
        power_to_get_back(state, here, found["owner"]),
    )
    return found["power"] < floor


def go_home(
    world: World,
    state: GameState,
    paths: Paths,
    bot: BotId,
    here: Position,
    owner: Owner,
) -> Effect | None:
    tower = state["towers"].get(owner)
    if tower is None:
        return None
    if is_near_tower(tower, here, RULES.build_reach - BOTS.reach_margin):
        return deposit_effect(bot) if cargo_of(state["bots"][bot]) else None
    return step_toward(
        world, state, paths, bot, here, beside(tower_centre(tower), here), "home"
    )


def go_gather(
    world: World,
    state: GameState,
    paths: Paths,
    bot: BotId,
    here: Position,
    wanted: list[Good],
) -> Effect | None:
    """Toward the nearest of what the colony wants most that's in sight."""
    for resource in wanted:
        target = nearest_ore(world, state, here, ORE_OF[resource])
        if target is not None:
            struck = strike_if_in_reach(
                world, state, bot, target, here, STRIKE_TASK[resource]
            )
            if struck is not None:
                return struck
            leaf = nearest_leaf(world, state, target, here)
            goal = centre_of(leaf if leaf is not None else target)
            return step_toward(
                world, state, paths, bot, here, goal, SEEK_TASK[resource]
            )
    return None


def do_job(
    world: World,
    state: GameState,
    paths: Paths,
    bot: BotId,
    here: Position,
    job: Job,
) -> Effect | None:
    """A step of a building, wiring, courier or fitting job (None: none
    to take, or nothing to do)."""
    found = state["bots"][bot]
    owner = found["owner"]
    if (
        job.kind in (ERECT, WIRE)
        and found["power"] < job_power(job) + ECONOMY.move_power * BOTS.job_spare_moves
    ):
        return go_charge(world, state, paths, bot, here, owner)
    if job.kind == ERECT:
        x, y, z = job.cube
        centre = (x + 0.5, y + 0.5, z + 0.5)
        if math.dist(here, centre) <= RULES.build_reach - BOTS.reach_margin:
            return erect_effect(bot, job.target, job.other, job.cube)
        return step_toward(
            world, state, paths, bot, here, beside(centre, here), "build"
        )
    if job.kind == WIRE:
        act = wire_effect(bot, job.target, job.other)
        return go_to_holder(world, state, paths, bot, here, job.target, "build", act)
    if job.kind == COURIER:
        capacity = bot_capacity(found)
        if not is_loaded_for(state, bot, job.target):
            return go_charge(world, state, paths, bot, here, owner, exclude=job.target)
        amount = found["power"] - int(capacity * BOTS.courier_keeps)
        act = share_effect(bot, job.target, amount)
        return go_to_holder(world, state, paths, bot, here, job.target, "courier", act)
    if job.kind == FIT:
        return go_home(world, state, paths, bot, here, owner)
    return None


def decide_bot_effect(
    world: World,
    state: GameState,
    paths: Paths,
    bot: BotId,
    job: Job,
    wanted: list[Good],
    heading: Heading,
) -> Effect | None:
    """What `bot` does next (see above): `job` is the colony's for it,
    `wanted` what to gather, `heading` where it roams."""
    found = state["bots"].get(bot)
    if found is None or found["power"] < ECONOMY.move_power:
        return None
    here = position_of(found)
    owner = found["owner"]
    if is_low(state, found, here) and job.kind != COURIER:
        return go_charge(world, state, paths, bot, here, owner)  # None: waiting
    if cargo_of(found) >= BOTS.carry:
        home = go_home(world, state, paths, bot, here, owner)
        if home is not None:
            return home
    if job.kind != GATHER:
        done = do_job(world, state, paths, bot, here, job)
        if done is not None:
            return done
    gathered = go_gather(world, state, paths, bot, here, wanted)
    return gathered or roam(world, state, paths, bot, here, heading)


# endregion
# region starting


def find_start_cube(
    world: World, state: GameState, column: tuple[int, int]
) -> tuple[int, int, int]:
    """The lowest open cube resting on the land at a column, or nearby
    (from the land's top up: not in a cave under it)."""
    x0, z0 = column
    for radius in range(0, BOTS.start_search):
        for dx in range(-radius, radius + 1):
            for dz in range(-radius, radius + 1):
                x, z = x0 + dx, z0 + dz
                ground = height_at(world, 2 * x + 1, 2 * z + 1)
                for y in range(max(1, ground - 1), world.spec.height - 1):
                    centre = (x + 0.5, y + 0.5, z + 0.5)
                    below = (x + 0.5, y - 0.5, z + 0.5)
                    if is_bot_free(world, state, centre) and not is_bot_free(
                        world, state, below
                    ):
                        return x, y, z
    return x0, world.spec.height - 2, z0


# endregion
