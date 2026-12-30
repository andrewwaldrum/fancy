"""Config: star_seed's numbers, read once at startup.

The defaults are `config/game_config.json`, in the project's folder (not
the package's source). A custom config
(the CLI's `--config FILE`) need only hold what it changes: it's merged
onto the defaults, objects key by key, and a key the defaults don't have
is an error (a typo would otherwise change nothing, silently).

Each section is one object here (`WORLD`, `RULES`, `PATHS`, ...), and the
modules read its fields when they need them (`RULES.reach`), so
`install_config` can set the numbers before a game starts, whatever was
imported first. It changes those objects in place.

Some sections are shared: they change the game itself, the world made
from a seed and the rules every peer replays (`SHARED`). Every peer must
use the same, so their hash (`shared_hash`) is part of each peer's
recipe, and a game under other shared numbers keeps its own store. The
others are each peer's own: its bots' brains, its controls, its
timings.
"""

from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path
from typing import Any, get_type_hints

from fancy_types.hashing import json_hash, short_of

DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "config" / "game_config.json"

Good = str
Cost = dict[Good, int]
Power = int
Span = tuple[float, float]
"""(least, and how much more at most): a value picked in that range."""
Count = tuple[int, int]
"""(least, and how many more at most)."""
Point3 = tuple[float, float, float]


class ConfigError(ValueError):
    """A config is malformed, or names something the defaults don't have."""


# region sections


TERRAINS = ("salt_flat", "hills")
CAVES = ("none", "worms")


@dataclass
class SaltFlatTerrain:
    """A level plain at the sea's level, and what rises from it: ridged
    mountain ranges where a broad noise is high, and mesas, one at most in
    each square of `mesa_cell` columns (scales are in columns, heights in
    slabs)."""

    range_scale: float
    ranges_from: float
    """Where the ranges' noise is above this, mountains rise."""
    range_sharpness: float
    ridges_scale: float
    peaks: float
    mesa_cell: int
    mesa_chance: float
    mesa_radius: Span
    mesa_height: Count
    mesa_steepness: float
    """How many slabs a mesa's side drops a column."""


@dataclass
class HillsTerrain:
    """The land's height: hills everywhere, ridged mountains where the
    continental noise is high (scales are in columns, heights in slabs)."""

    continent_scale: float
    hills_scale: float
    ridges_scale: float
    base: float
    continent: float
    hills: float
    ridges: float
    mountains_from: float
    mountain_sharpness: float


@dataclass
class WormsConfig:
    """Worm caves: wandering tunnels, `per_chunk` of them from each chunk."""

    per_chunk: int
    steps: int
    radius: Span
    turn: float
    """How far a worm's heading wanders a step (radians, at most)."""
    pitch: float
    """How steep a worm goes, at most (radians)."""


@dataclass
class SpawnConfig:
    """Where the players start: each picked from the seed in turn, within
    `spread` columns of the origin (wider after each `tries` misses), at
    least `min_distance` from every earlier one, and on level land
    `flat_within` columns round if it can be."""

    spread: float
    min_distance: float
    flat_within: int
    tries: int


@dataclass
class WorldConfig:
    height: int
    sea_level: int
    terrain: str
    """One of TERRAINS."""
    caves: str
    """One of CAVES."""
    salt_flat: SaltFlatTerrain
    hills: HillsTerrain
    below_top: float
    """How far under the world's top the land stays."""
    soil_depth: float
    worms: WormsConfig
    crystals_per_chunk: int
    crystal_radius: Span
    crystal_depth_bias: float
    """Below 1, clusters lie deeper more often."""
    spires_per_chunk: int
    spire_skip: float
    """The share of spires that don't rise."""
    spire_height: Count
    bloom_depth: float
    """How far under the land's top bloom grows."""
    bloom_patch: float
    """Where the patch noise is above this, bloom grows."""
    bloom_scale: float
    erosion_passes: int
    fill_above: int
    """A height with this many of its 8 neighbours higher fills in."""
    wear_below: int
    """A height with this many of its 8 neighbours lower wears down."""
    settle_passes: int
    settle_band: tuple[int, int]
    """Heights about the land's top that settling passes over."""
    spawn: SpawnConfig


@dataclass
class BreakingConfig:
    rock_level: int
    """The level struck rock and soil come away at (0: whole)."""
    bloom_level: int


@dataclass
class MotionConfig:
    bot_radius: float
    ship_radius: float
    step_up: float
    """How high a ship's blocked step may climb."""
    climb: float
    """How high a bot's blocked step may climb."""
    fall: float
    """The furthest a bot falls in a step."""
    support: float
    """How far under a bot's feet what holds it up is looked for."""
    probe_margin: float


@dataclass(frozen=True)
class BuildingSpec:
    """What a kind of building costs, holds, and makes.

    Attributes:
        cost: Goods from its colony's bank.
        power: Power its builder spends.
        capacity: The most power it holds.
        generation: Power it makes each pulse.
    """

    cost: Cost
    power: Power
    capacity: Power
    generation: Power


@dataclass(frozen=True)
class PartRecipe:
    """What a factory takes to make a part: goods, then `pulses` of work
    at the economy's factory_power a pulse."""

    cost: Cost
    pulses: int


@dataclass
class EconomyConfig:
    move_power: Power
    strike_power: Power
    fly_power: Power
    blast_power: Power
    bot_capacity: Power
    bot_trickle: Power
    """What a bot's own cell makes each pulse."""
    battery_capacity: Power
    ship_capacity: Power
    ship_generation: Power
    tower_capacity: Power
    tower_generation: Power
    tower_start_power: Power
    line_cost: Cost
    line_power: Power
    line_reach: float
    line_rate: Power
    """The most power a line moves a pulse."""
    buildings: dict[str, BuildingSpec]
    part_recipes: dict[Good, PartRecipe]
    factory_power: Power
    bot_cost: Cost
    bot_power: Power
    """What a tower gives a new bot, from its own power."""
    bot_every: int
    """Pulses (seconds) between a tower's bots."""
    max_bots: int
    drill_yield: int
    tower_goal: int
    level_segments: tuple[int, int]
    """A level's segments: (first, and one more every this many levels)."""
    level_crystal: tuple[int, int]
    """A level's crystal: (first, and this much more a level)."""
    level_power: tuple[int, int]
    """A level's power: (first, and this much more a level)."""


@dataclass
class RulesConfig:
    reach: float
    """How far from a bot's centre it can strike a piece's centre."""
    build_reach: float
    ship_reach: float
    bot_move: float
    """The longest legal bot step: a walking step and a climb."""
    ship_move: float
    blast_radius: float
    blast_reach: float
    blast_yield: int
    """Shards per unit of ore volume a blast takes."""
    blasts_kept: int
    ceiling: float
    """How far over the world's top a ship may fly."""
    cube_radius: float
    build_spots: tuple[Point3, ...]
    """Where a new bot appears, from the middle of its tower's top
    level: the first spot that's free."""


@dataclass
class BotsConfig:
    sight: float
    """How far a bot sees ore."""
    carry: int
    """Shards a bot gathers before it goes home."""
    bot_speed: float
    along: float
    """How finely the way to a goal is looked along for what to dig."""
    min_step: float
    """A step shorter than this is stuck: dig instead."""
    stuck_turns: int
    stuck_span: float
    """A bot that's spread no further than this in stuck_turns is stuck."""
    wander_turns: int
    """Turns a stuck bot roams for before it tries again."""
    turn_chance: float
    low_power: float
    """The share of its capacity below which a bot goes to charge."""
    courier_loaded: float
    """A courier sets out with at least this share of its capacity..."""
    courier_keeps: float
    """...and keeps this share for itself."""
    flat: Power
    """A bot this low can't get anywhere: a courier brings it power."""
    source_min: Power
    """The least a tower or panel must hold for a bot to charge there."""
    build_ring: tuple[int, int]
    """How far (in columns) from its tower a colony builds: (from, to)."""
    get_back: float
    """How many times the straight way home a bot keeps power for."""
    beside: float
    """How far from a building's (or tower's) cube a bot stands."""
    reach_margin: float
    """How far inside a reach a bot goes before it acts."""
    roam_ahead: float
    start_search: int
    """How far (in columns) a colony looks for where to start."""
    job_spare_moves: int
    """Moves' power a builder keeps over what its job takes."""
    factory_short_pulses: int
    """A factory with less than this many pulses' power needs a courier."""


@dataclass
class PathsConfig:
    samples: tuple[Point3, ...]
    """Where in a cube (from its low corner) solid pieces are looked for."""
    dig_cost: float
    """What a cube to dig out costs, against a cube's walk."""
    climb_cost: float
    fall_cost: float
    """A slab's fall."""
    most_fall: int
    plan_budget: int
    """The most cubes a plan looks at."""
    greed: float
    """How much a plan favours heading straight for its goal."""
    arrived: float
    give_up_turns: int
    """Turns a bot can't walk on along its path before it plans again."""
    goal_slack: float
    """A path's kept while its goal stays this near where it was planned to."""
    at_across: float
    at_up: float
    """How near a cube of its path (across, and up or down) a body is at it."""


@dataclass
class PlansConfig:
    players: int
    """How many players a game has, you among them: you, then player-1 to
    player-(N-1), automated. Each is a colony and a peer of its own."""
    default_strategy: str
    strategies: dict[str, str]
    strategy_of: dict[str, str]
    """Who plays which, in a session or `play`; a peer not named here plays
    the default."""


@dataclass
class ControlsConfig:
    ship_speed: float
    climb_speed: float
    blast_dive: float
    ray_step: float
    ray_length: float
    ship_altitude: float
    """How high over its tower a ship launches."""


@dataclass
class RuntimeConfig:
    ticks_per_second: int
    bot_step_every: int
    """Ticks between a colony's bots' steps."""
    sync_seconds: float
    sync_every: int
    """Ticks between syncs, in a session."""
    batch_limit: int
    certify_every: int
    keyframe_every: int
    checkpoint_every: int
    marks_kept: int
    first_port: int
    report_every: int
    load_radius: int
    """Chunks round each body, tower and view that a peer's page draws whole."""
    far_radius: int
    """Chunks round each that it draws as the liminal grid, from a coarse
    sample of the land."""
    loads_per_frame: int
    """The most chunks made whole in a frame (the nearest first)."""
    far_per_frame: int


@dataclass
class GameConfig:
    world: WorldConfig
    breaking: BreakingConfig
    motion: MotionConfig
    economy: EconomyConfig
    rules: RulesConfig
    bots: BotsConfig
    paths: PathsConfig
    plans: PlansConfig
    controls: ControlsConfig
    runtime: RuntimeConfig


SHARED = ("world", "breaking", "motion", "economy", "rules")
"""The sections every peer must share (see above)."""

# endregion
# region reading


def value_of(kind: Any, data: Any, where: str) -> Any:
    """`data` (from JSON) as `kind`: dataclasses, tuples, dicts, numbers."""
    origin = getattr(kind, "__origin__", None)
    if is_dataclass(kind):
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: an object, not {data!r}")
        hints = get_type_hints(kind)
        names = {f.name for f in fields(kind)}
        extra = set(data) - names - {"_about"}
        missing = names - set(data)
        if extra or missing:
            raise ConfigError(
                f"{where}: unknown {sorted(extra)}, missing {sorted(missing)}"
            )
        return kind(**{n: value_of(hints[n], data[n], f"{where}.{n}") for n in names})
    if origin is tuple:
        if not isinstance(data, list):
            raise ConfigError(f"{where}: a list, not {data!r}")
        args = kind.__args__
        items = args[:1] * len(data) if args[-1] is Ellipsis else args
        if len(items) != len(data):
            raise ConfigError(f"{where}: {len(items)} items, not {len(data)}")
        return tuple(
            value_of(k, d, f"{where}[{i}]") for i, (k, d) in enumerate(zip(items, data))
        )
    if origin is dict:
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: an object, not {data!r}")
        _, item = kind.__args__
        return {k: value_of(item, v, f"{where}.{k}") for k, v in data.items()}
    if kind is float:
        if (
            isinstance(data, bool)
            or not isinstance(data, (int, float))
            or not math.isfinite(data)
        ):
            raise ConfigError(f"{where}: a number, not {data!r}")
        return float(data)
    if kind is int:
        if isinstance(data, bool) or not isinstance(data, int):
            raise ConfigError(f"{where}: a whole number, not {data!r}")
        return data
    if kind is str:
        if not isinstance(data, str):
            raise ConfigError(f"{where}: text, not {data!r}")
        return data
    raise ConfigError(f"{where}: can't read {kind}")


OPEN_KEYS = ("plans.strategies", "plans.strategy_of")
"""The only objects a custom config may add keys to: new strategies, and
who plays them."""


def merged(base: Any, over: Any, where: str) -> Any:
    """`over` merged onto `base`: objects key by key (a key `base` doesn't
    have is an error), anything else replaced."""
    if not isinstance(base, dict):
        return copy.deepcopy(over)
    if not isinstance(over, dict):
        raise ConfigError(f"{where}: an object, not {over!r}")
    out = copy.deepcopy(base)
    open_keys = where.endswith(OPEN_KEYS)
    for key, value in over.items():
        if key not in base and not open_keys and not key.startswith("_"):
            raise ConfigError(f"{where}.{key}: not a setting")
        out[key] = merged(base[key], value, f"{where}.{key}") if key in base else value
    return out


def default_data() -> dict:
    return json.loads(DEFAULT_CONFIG.read_text())


def config_of_data(data: dict) -> GameConfig:
    """A config from JSON data (all of it: see load_config for a part).

    Raises:
        ConfigError: If it's malformed or doesn't hold together.
    """
    config = value_of(GameConfig, data, "config")
    check_config(config)
    return config


def load_config(path: Path | None = None, overrides: dict | None = None) -> GameConfig:
    """The defaults, with a custom config file merged on (if given), and
    then `overrides` (config data, as from the CLI's world gen options).

    Raises:
        ConfigError: If the file is unreadable, malformed, names a setting
            the defaults don't have, or doesn't hold together.
    """
    data = default_data()
    if path is not None:
        try:
            custom = json.loads(Path(path).read_text())
        except (OSError, ValueError) as error:
            raise ConfigError(f"{path}: {error}") from None
        data = merged(data, custom, "config")
    if overrides:
        data = merged(data, overrides, "config")
    return config_of_data(data)


def check_config(config: GameConfig) -> None:
    """What must hold between settings, or the game can't work.

    Raises:
        ConfigError: If something doesn't.
    """
    motion, rules, controls = config.motion, config.rules, config.controls
    economy, plans = config.economy, config.plans
    problems = []
    if not 0 < motion.bot_radius < 0.5 or not 0 < motion.ship_radius < 0.5:
        problems.append("bodies' radii are between 0 and half a cube")
    if math.hypot(controls.ship_speed, controls.climb_speed) > rules.ship_move:
        problems.append("a ship's speed and climb fit in rules.ship_move")
    if math.hypot(config.bots.bot_speed, motion.climb) > rules.bot_move:
        problems.append("a bot's step and climb fit in rules.bot_move")
    world = config.world
    if world.settle_band[0] > world.settle_band[1]:
        problems.append("world.settle_band is (low, high)")
    if world.terrain not in TERRAINS:
        problems.append(f"world.terrain is one of {', '.join(TERRAINS)}")
    if world.caves not in CAVES:
        problems.append(f"world.caves is one of {', '.join(CAVES)}")
    if not 2 <= world.sea_level < world.height - world.below_top:
        problems.append("world.sea_level is over the bedrock and under the top")
    if world.salt_flat.mesa_cell < 8 or world.salt_flat.mesa_steepness <= 0:
        problems.append("world.salt_flat.mesa_cell is 8 at least, its steepness over 0")
    if world.spawn.min_distance < 0 or world.spawn.spread <= 0 or world.spawn.tries < 1:
        problems.append("world.spawn spreads over 0, apart at least 0, a try at least")
    if (
        not 0 <= config.breaking.rock_level <= 2
        or not 0 <= config.breaking.bloom_level <= 2
    ):
        problems.append("break levels are 0 to 2")
    if economy.tower_goal < 1 or economy.max_bots < 1:
        problems.append("a tower goal and a bot at least")
    if plans.default_strategy not in plans.strategies:
        problems.append("plans.default_strategy is one of plans.strategies")
    if any(strategy not in plans.strategies for strategy in plans.strategy_of.values()):
        problems.append("plans.strategy_of names only plans.strategies")
    if plans.players < 1:
        problems.append("plans.players is at least 1 (you)")
    if not 0 < config.runtime.first_port <= 65536 - plans.players:
        problems.append("runtime.first_port leaves a port for you and each player")
    runtime = config.runtime
    if runtime.ticks_per_second < 1 or runtime.bot_step_every < 1:
        problems.append("ticks and bot steps are at least 1")
    if runtime.load_radius < 0 or runtime.far_radius < runtime.load_radius:
        problems.append("runtime.load_radius is 0 at least, far_radius as far")
    if runtime.loads_per_frame < 1 or runtime.far_per_frame < 1:
        problems.append("runtime makes a chunk a frame at least, and a far one")
    if problems:
        raise ConfigError("config: " + "; ".join(problems))


# endregion
# region the config in use

_DEFAULTS = config_of_data(default_data())
WORLD: WorldConfig = _DEFAULTS.world
BREAKING: BreakingConfig = _DEFAULTS.breaking
MOTION: MotionConfig = _DEFAULTS.motion
ECONOMY: EconomyConfig = _DEFAULTS.economy
RULES: RulesConfig = _DEFAULTS.rules
BOTS: BotsConfig = _DEFAULTS.bots
PATHS: PathsConfig = _DEFAULTS.paths
PLANS: PlansConfig = _DEFAULTS.plans
CONTROLS: ControlsConfig = _DEFAULTS.controls
RUNTIME: RuntimeConfig = _DEFAULTS.runtime
IN_USE = _DEFAULTS
"""The config in use: its sections are the objects above."""


def install_config(config: GameConfig) -> None:
    """Puts a config's numbers in use, in place (see above): call it at
    startup, before a game starts."""
    for section in fields(GameConfig):
        target, source = getattr(IN_USE, section.name), getattr(config, section.name)
        for item in fields(target):
            setattr(target, item.name, copy.deepcopy(getattr(source, item.name)))


def use_config_file(path: Path | None, overrides: dict | None = None) -> None:
    """Loads a custom config (or none: the defaults), with overrides, and
    puts it in use."""
    install_config(load_config(path, overrides))


def section_data(section: Any) -> Any:
    """A section (or value) as JSON data."""
    if is_dataclass(section):
        return {f.name: section_data(getattr(section, f.name)) for f in fields(section)}
    if isinstance(section, tuple):
        return [section_data(v) for v in section]
    if isinstance(section, dict):
        return {k: section_data(v) for k, v in sorted(section.items())}
    return section


def shared_hash(config: GameConfig | None = None) -> str:
    """The hash of the shared sections (of the config in use, unless
    given): part of each peer's recipe."""
    config = config or IN_USE
    data = {name: section_data(getattr(config, name)) for name in SHARED}
    return short_of(json_hash(data), 16)


# endregion
