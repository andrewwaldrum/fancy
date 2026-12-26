"""Workers: what a colony's workers do next, decided by the peer that owns
it.

A worker's brain runs only on its owner; the other peers replay the
effects it writes. It reads its owner's replica, so it may act on news a
little old; the rules (effects.py) drop whatever isn't legal any more.

Each step the colony hands out jobs (`assign_jobs`), from its plan
(plans.py):

    build    one worker raises the building the step needs, or strings
             the line it needs, once the bank covers it
    courier  workers carry power to what needs it and isn't wired to a
             panel: a working factory, the tower when the step spends its
             power, a worker run flat
    fit      a worker without an add-on the bank holds goes home for it
    gather   the rest gather what the colony lacks

and each worker does one thing, the first that applies:

    wait     no power left to move: until another shares some
    charge   low on power (too low to go far and get back): to the
             nearest tower or panel with some; with none, it waits by
             its tower
    home     full (CARRY shards): to its tower, and deposit there
    its job  as above
    mine     strike the nearest piece of crystal in reach: it splits,
             and its finest pieces are gathered as shards (bloom: pick)
    seek     glide toward the nearest crystal in SIGHT (bloom: forage)
    dig      strike what's in the way of a step (workers tunnel)
    roam     on along its heading, hovering over the land

Workers move freely between the cells (motion.py), DRONE_SPEED a step.
A worker's heading, and where its colony means to build, are its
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
    BUILDINGS,
    CRYSTAL_SHARDS,
    FACTORY,
    FACTORY_POWER,
    LINE_COST,
    LINE_POWER,
    LINE_REACH,
    MOVE_POWER,
    SOLAR,
    WORKER_POWER,
    BuildingKind,
    Good,
    Power,
    cargo_of,
    is_covered,
    level_power,
    worker_capacity,
)
from .effects import (
    BUILD_REACH,
    DRONE_MOVE,
    REACH,
    DroneId,
    Effect,
    GameState,
    Holder,
    HolderId,
    Owner,
    Task,
    buildings_of,
    charge_effect,
    deposit_effect,
    drone_top,
    drones_of,
    erect_effect,
    holder_centre,
    holder_of,
    is_drone_free,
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
from .motion import DRONE_RADIUS, Position, blocking_leaf, position_of, slide
from .plans import (
    ADDON,
    FACTORIES,
    LINES,
    SOLARS,
    TOWER,
    WORKERS,
    Step,
    Strategy,
    current_step,
    is_connected,
    is_fed_by_solar,
    step_cost,
    wanted_resources,
)
from .world import BLOOM, CRYSTAL, Material, World, bucket_of

SIGHT = 12.0
"""How far a worker sees ore."""
CARRY = 24
"""Shards a worker gathers before it goes home."""
DRONE_SPEED = 0.4
MIN_STEP = 0.02
"""A slide shorter than this is stuck: dig instead."""
HOVER = 1.5
"""Roaming workers sink until there's land this near below them."""
TURN_CHANCE = 0.08
LOW_POWER = 0.2
"""The share of its capacity below which a worker goes to charge."""
COURIER_LOADED = 0.6
"""A courier sets out with at least this share of its capacity..."""
COURIER_KEEPS = 0.25
"""...and keeps this share for itself."""
FLAT: Power = 10
"""A worker this low can't get anywhere: a courier brings it power."""
SOURCE_MIN: Power = 20
"""The least a tower or panel must hold for a worker to charge there."""
BUILD_RING = 6
BUILD_LEVELS = tuple(sorted(range(-int(LINE_REACH) + 1, int(LINE_REACH)), key=abs))
"""Heights about a tower to look for a spot at, nearest first."""
GET_BACK = 4
"""How many times the straight way home a worker keeps power for."""
"""How far (in columns) from its tower a colony builds."""
ABOVE = 1.6
"""How far above a building's cube a worker stands to build or wire it."""
ORE_OF: dict[Good, Material] = {CRYSTAL_SHARDS: CRYSTAL, BLOOM_SHARDS: BLOOM}
SEEK_TASK: dict[Good, Task] = {CRYSTAL_SHARDS: "seek", BLOOM_SHARDS: "forage"}
STRIKE_TASK: dict[Good, Task] = {CRYSTAL_SHARDS: "mine", BLOOM_SHARDS: "pick"}

Heading = float
"""A roaming worker's yaw, in degrees (0 toward -z, 90 toward +x)."""

# region jobs

JobKind = str
GATHER: JobKind = "gather"
ERECT: JobKind = "erect"
WIRE: JobKind = "wire"
COURIER: JobKind = "courier"
FIT: JobKind = "fit"


@dataclass(frozen=True)
class Job:
    """What the colony has a worker do.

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

    headings: dict[DroneId, Heading] = field(default_factory=dict)
    spots: dict[BuildingKind, Point] = field(default_factory=dict)
    """Where it means to build each kind next."""


def choose_heading(rng: random.Random, heading: Heading | None) -> Heading:
    """The same heading, mostly; now and then (or with none) a new one."""
    if heading is None or rng.random() < TURN_CHANCE:
        return float(rng.randrange(0, 360, 15))
    return heading


def building_spot(
    world: World, state: GameState, owner: Owner, kind: BuildingKind
) -> Point | None:
    """An open cube for a building near the tower: within BUILD_RING
    columns, nearest the tower's level first, and near enough the tower
    to wire to it (a panel under a hill may climb to the sky)."""
    tower = state["towers"][owner]
    tx, ty, tz = tower["x"], tower["y"], tower["z"]
    centre = tower_centre(tower)
    for radius in range(2, BUILD_RING + 1):
        for dx, dz in itertools.product(range(-radius, radius + 1), repeat=2):
            if max(abs(dx), abs(dz)) != radius:
                continue
            for dy in BUILD_LEVELS:
                cube = (tx + dx, ty + dy, tz + dz)
                spot = (cube[0] + 0.5, cube[1] + 0.5, cube[2] + 0.5)
                if math.dist(spot, centre) > LINE_REACH - 1:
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
            if math.dist(here, holder_centre(holder_of(state, j))) <= LINE_REACH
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
        return BUILDINGS[job.target].power
    return LINE_POWER if job.kind == WIRE else 0


def needs_power(state: GameState, owner: Owner, step: Step | None) -> list[HolderId]:
    """What a courier should carry power to: what needs it and isn't fed by
    a panel through lines."""
    needy = []
    for name in buildings_of(state, owner, FACTORY):
        factory = state["buildings"][name]
        short = factory["power"] < FACTORY_POWER * 3
        if short and factory["making"] and not is_fed_by_solar(state, name):
            needy.append(name)
    tower = state["towers"][owner]
    if step is not None and step.kind in (WORKERS, TOWER):
        wanted = max(WORKER_POWER, level_power(tower["levels"]))
        if tower["power"] < wanted and buildings_of(state, owner, SOLAR):
            if not is_fed_by_solar(state, tower_id(owner)):
                needy.append(tower_id(owner))
    for drone in drones_of(state, owner):
        if state["drones"][drone]["power"] < FLAT:
            needy.append(drone)
    return needy


def assign_jobs(
    world: World,
    state: GameState,
    owner: Owner,
    strategy: Strategy,
    memory: ColonyMemory,
) -> dict[DroneId, Job]:
    """Hands out the colony's jobs (see above); a worker not named
    gathers."""
    if owner not in state["towers"]:
        return {}
    drones = state["drones"]
    free = [d for d in drones_of(state, owner) if drones[d]["power"] >= FLAT]
    step = current_step(state, owner, strategy)
    jobs: dict[DroneId, Job] = {}
    build = build_job(world, state, owner, step, memory)
    if build is not None and free:
        able = [d for d in free if drones[d]["power"] >= job_power(build) + SOURCE_MIN]
        builder = able[0] if able else max(free, key=lambda d: drones[d]["power"])
        jobs[builder] = build
        free.remove(builder)
    for target in needs_power(state, owner, step):
        couriers = [d for d in free if d != target]
        if not couriers:
            break
        courier = max(couriers, key=lambda d: (drones[d]["power"], d))
        if drones[courier]["power"] < worker_capacity(drones[courier]) * COURIER_KEEPS:
            break
        jobs[courier] = Job(COURIER, target)
        free.remove(courier)
    tower = state["towers"][owner]
    for drone in free:
        if any(tower[a] > 0 and a not in drones[drone]["addons"] for a in ADDONS):
            jobs[drone] = Job(FIT)
    return jobs


# endregion
# region moving


def nearest_ore(
    world: World, state: GameState, here: Position, ore: Material
) -> Cell | None:
    """The nearest cell of `ore` in SIGHT with pieces left."""
    buckets = world.ore_buckets.get(ore, {})
    bx, by, bz = bucket_of(here)
    nearby = [
        cell
        for dx, dy, dz in itertools.product((-1, 0, 1), repeat=3)
        for cell in buckets.get((bx + dx, by + dy, bz + dz), ())
    ]
    nearby.sort(key=lambda c: math.dist(centre_of(c), here))
    for cell in nearby:
        if math.dist(centre_of(cell), here) > SIGHT:
            break
        if any(leaves_of(world, state["cells"], cell)):
            return cell
    return None


def strike_if_in_reach(
    world: World,
    state: GameState,
    drone: DroneId,
    root: Cell,
    here: Position,
    task: Task,
) -> Effect | None:
    leaves = leaves_of(world, state["cells"], root)
    leaf = min(leaves, key=lambda c: math.dist(centre_of(c), here), default=None)
    if leaf is not None and math.dist(centre_of(leaf), here) <= REACH:
        return strike_effect(drone, cell_key(leaf), task)
    return None


def glide(
    world: World,
    state: GameState,
    drone: DroneId,
    here: Position,
    delta: Position,
    task: Task,
) -> Effect | None:
    """A step of `delta` (sliding as it can), or a strike at what blocks it."""
    there = slide(world, state, here, delta, DRONE_RADIUS, drone_top(world))
    if MIN_STEP < math.dist(there, here) <= DRONE_MOVE:
        return move_effect(drone, there, task)
    leaf = blocking_leaf(world, state, here, delta, DRONE_RADIUS)
    if leaf is not None and math.dist(centre_of(leaf), here) <= REACH:
        return strike_effect(drone, cell_key(leaf), "dig")
    return None


def step_toward(
    world: World,
    state: GameState,
    drone: DroneId,
    here: Position,
    target: Position,
    task: Task,
) -> Effect | None:
    gap = [t - h for t, h in zip(target, here)]
    distance = math.sqrt(sum(g * g for g in gap))
    if distance < 1e-6:
        return None
    scale = min(DRONE_SPEED, distance) / distance
    return glide(world, state, drone, here, tuple(g * scale for g in gap), task)


def roam(
    world: World, state: GameState, drone: DroneId, here: Position, heading: Heading
) -> Effect | None:
    """On along the heading, sinking toward the land below."""
    angle = math.radians(heading)
    below = (here[0], here[1] - HOVER, here[2])
    sink = -0.2 if solid_leaf_at(world, state["cells"], below) is None else 0.0
    delta = (math.sin(angle) * DRONE_SPEED, sink, -math.cos(angle) * DRONE_SPEED)
    return glide(world, state, drone, here, delta, "roam")


def approach_point(holder: Holder) -> Position:
    """Where a worker heads to reach a holder: a tower's base (it slides
    round the column), just above a building, a body's centre."""
    if holder.kind == "tower":
        return tower_centre(holder.thing)
    x, y, z = holder_centre(holder)
    return (x, y + ABOVE, z) if holder.kind not in ("drone", "ship") else (x, y, z)


def go_to_holder(
    world: World,
    state: GameState,
    drone: DroneId,
    here: Position,
    name: HolderId,
    task: Task,
    act: Effect,
) -> Effect | None:
    """`act` when beside the holder, else a step toward it."""
    holder = holder_of(state, name)
    if holder is None:
        return None
    if is_near_holder(holder, here, BUILD_REACH - 0.2):
        return act
    return step_toward(world, state, drone, here, approach_point(holder), task)


# endregion
# region what a worker does


def tower_reserve(tower: dict) -> Power:
    """What a tower keeps for itself, for a worker or a level."""
    return max(WORKER_POWER, level_power(tower["levels"]))


def spare_power(state: GameState, name: HolderId) -> Power:
    """What a worker may take from a source: a panel's all, a tower's
    above its reserve."""
    holder = holder_of(state, name)
    if holder is None:
        return 0
    keep = tower_reserve(holder.thing) if holder.kind == "tower" else 0
    return max(0, holder.thing["power"] - keep)


def power_sources(
    state: GameState, owner: Owner, exclude: HolderId = ""
) -> list[HolderId]:
    """Where a worker may charge: its panels, and its tower, with power to
    spare."""
    names = [tower_id(owner), *buildings_of(state, owner, SOLAR)]
    return [n for n in names if n != exclude and spare_power(state, n) >= SOURCE_MIN]


def go_charge(
    world: World,
    state: GameState,
    drone: DroneId,
    here: Position,
    owner: Owner,
    exclude: HolderId = "",
) -> Effect | None:
    """To the nearest source with power, and charge there; with none, to
    the tower to wait (None once beside it)."""
    sources = power_sources(state, owner, exclude)
    if not sources:
        tower = state["towers"][owner]
        if is_near_tower(tower, here, BUILD_REACH - 0.2):
            return None
        return step_toward(world, state, drone, here, tower_centre(tower), "charge")
    source = min(
        sources, key=lambda n: math.dist(here, holder_centre(holder_of(state, n)))
    )
    act = charge_effect(drone, source, spare_power(state, source))
    return go_to_holder(world, state, drone, here, source, "charge", act)


def power_to_get_back(state: GameState, here: Position, owner: Owner) -> Power:
    """What a worker needs to reach its tower or nearest panel from
    `here`, GET_BACK times over (paths wind and dig)."""
    names = [tower_id(owner), *buildings_of(state, owner, SOLAR)]
    distance = min(math.dist(here, holder_centre(holder_of(state, n))) for n in names)
    return int(GET_BACK * distance / DRONE_SPEED) * MOVE_POWER + SOURCE_MIN


def is_low(state: GameState, found: dict, here: Position) -> bool:
    """Whether a worker should charge now: below LOW_POWER of its
    capacity, or near what it needs to get back."""
    floor = max(
        worker_capacity(found) * LOW_POWER,
        power_to_get_back(state, here, found["owner"]),
    )
    return found["power"] < floor


def go_home(
    world: World, state: GameState, drone: DroneId, here: Position, owner: Owner
) -> Effect | None:
    tower = state["towers"].get(owner)
    if tower is None:
        return None
    if is_near_tower(tower, here, BUILD_REACH - 0.2):
        return deposit_effect(drone) if cargo_of(state["drones"][drone]) else None
    return step_toward(world, state, drone, here, tower_centre(tower), "home")


def go_gather(
    world: World,
    state: GameState,
    drone: DroneId,
    here: Position,
    wanted: list[Good],
) -> Effect | None:
    """Toward the nearest of what the colony wants most that's in sight."""
    for resource in wanted:
        target = nearest_ore(world, state, here, ORE_OF[resource])
        if target is not None:
            struck = strike_if_in_reach(
                world, state, drone, target, here, STRIKE_TASK[resource]
            )
            return struck or step_toward(
                world, state, drone, here, centre_of(target), SEEK_TASK[resource]
            )
    return None


def do_job(
    world: World,
    state: GameState,
    drone: DroneId,
    here: Position,
    job: Job,
) -> Effect | None:
    """A step of a building, wiring, courier or fitting job (None: none
    to take, or nothing to do)."""
    found = state["drones"][drone]
    owner = found["owner"]
    if job.kind in (ERECT, WIRE) and found["power"] < job_power(job) + MOVE_POWER * 4:
        return go_charge(world, state, drone, here, owner)
    if job.kind == ERECT:
        x, y, z = job.cube
        centre = (x + 0.5, y + 0.5, z + 0.5)
        if math.dist(here, centre) <= BUILD_REACH - 0.2:
            return erect_effect(drone, job.target, job.other, job.cube)
        return step_toward(
            world,
            state,
            drone,
            here,
            (centre[0], centre[1] + ABOVE, centre[2]),
            "build",
        )
    if job.kind == WIRE:
        act = wire_effect(drone, job.target, job.other)
        return go_to_holder(world, state, drone, here, job.target, "build", act)
    if job.kind == COURIER:
        capacity = worker_capacity(found)
        if found["power"] < capacity * COURIER_LOADED:
            return go_charge(world, state, drone, here, owner, exclude=job.target)
        amount = found["power"] - int(capacity * COURIER_KEEPS)
        act = share_effect(drone, job.target, amount)
        return go_to_holder(world, state, drone, here, job.target, "courier", act)
    if job.kind == FIT:
        return go_home(world, state, drone, here, owner)
    return None


def decide_worker_effect(
    world: World,
    state: GameState,
    drone: DroneId,
    job: Job,
    wanted: list[Good],
    heading: Heading,
) -> Effect | None:
    """What `drone` does next (see above): `job` is the colony's for it,
    `wanted` what to gather, `heading` where it roams."""
    found = state["drones"].get(drone)
    if found is None or found["power"] < MOVE_POWER:
        return None
    here = position_of(found)
    owner = found["owner"]
    if is_low(state, found, here) and job.kind != COURIER:
        return go_charge(world, state, drone, here, owner)  # None: waiting
    if cargo_of(found) >= CARRY:
        home = go_home(world, state, drone, here, owner)
        if home is not None:
            return home
    if job.kind != GATHER:
        done = do_job(world, state, drone, here, job)
        if done is not None:
            return done
    gathered = go_gather(world, state, drone, here, wanted)
    return gathered or roam(world, state, drone, here, heading)


# endregion
# region starting


def find_start_cube(
    world: World, state: GameState, column: tuple[int, int]
) -> tuple[int, int, int]:
    """The lowest open cube resting on the land at a column, or nearby."""
    x0, z0 = column
    for radius in range(0, 8):
        for dx in range(-radius, radius + 1):
            for dz in range(-radius, radius + 1):
                x, z = x0 + dx, z0 + dz
                for y in range(world.spec.sea_level + 1, world.spec.height - 1):
                    centre = (x + 0.5, y + 0.5, z + 0.5)
                    below = (x + 0.5, y - 0.5, z + 0.5)
                    if is_drone_free(world, state, centre) and not is_drone_free(
                        world, state, below
                    ):
                        return x, y, z
    return x0, world.spec.height - 2, z0


# endregion
