"""Plans: a colony's strategy, the steps it builds up in, and what its
tower does next.

A strategy is a build order: steps, done in turn. A step is done while
what it asks for stands, so the colony works on the first step that
isn't, and a later step never undoes an earlier one.

    workers:N      N workers (its tower builds one per WORKER_EVERY pulses)
    factory:N      N factories
    solar:N        N solar panels (a factory makes their cells)
    lines          every building joined to the tower by power lines
    addon:NAME     every worker fitted with the add-on: battery or drill
                   (a factory makes them)
    tower          raise the tower to the goal (done only when it's won)

Strategies mix and match steps. As text, steps are separated by spaces,
"workers:2 factory:1 solar:2 lines tower"; STRATEGIES names a few:

    grid       panels early, all wired: power flows to where it's spent
    couriers   no lines: workers carry power from the panels by hand
    drills     drills early: few workers, each gathering twice as fast
    swarm      many workers first, then power, wired late

Whatever the step, the colony's workers gather what it still lacks; its
factories make the parts it needs; its tower fits any add-on in the bank
to a worker that comes home without one.
"""

from __future__ import annotations

from dataclasses import dataclass

from .economy import (
    ADDONS,
    BUILDINGS,
    CELL,
    CRYSTAL_SHARDS,
    FACTORY,
    LINE_COST,
    PART_RECIPES,
    PARTS,
    RESOURCES,
    SEGMENT,
    SOLAR,
    TOWER_GOAL,
    WORKER_COST,
    Cost,
    Good,
    expand_parts,
    is_covered,
    lacking,
    level_cost,
    level_power,
)
from .effects import (
    BUILD_REACH,
    Effect,
    GameState,
    HolderId,
    Owner,
    build_effect,
    build_spot,
    buildings_of,
    can_build_worker,
    drones_of,
    fit_effect,
    is_near_tower,
    lines_of,
    order_effect,
    raise_effect,
    tower_id,
)
from .motion import position_of
from .world import World

# region strategies

StepKind = str
WORKERS: StepKind = "workers"
FACTORIES: StepKind = "factory"
SOLARS: StepKind = "solar"
LINES: StepKind = "lines"
ADDON: StepKind = "addon"
TOWER: StepKind = "tower"
COUNTED = (WORKERS, FACTORIES, SOLARS)
NEEDS_A_FACTORY = (SOLARS, ADDON, TOWER)


@dataclass(frozen=True)
class Step:
    """One step of a build order: a kind, and how many (or which add-on)."""

    kind: StepKind
    target: int | str = 0

    def __str__(self) -> str:
        return f"{self.kind}:{self.target}" if self.target else self.kind


@dataclass(frozen=True)
class Strategy:
    name: str
    steps: tuple[Step, ...]


STRATEGIES: dict[str, str] = {
    "grid": "workers:2 factory:1 solar:2 lines workers:3 solar:4 lines tower",
    "couriers": "workers:3 factory:1 solar:3 workers:4 addon:battery solar:5 tower",
    "drills": "workers:2 factory:1 solar:1 lines addon:drill solar:3 lines tower",
    "swarm": "workers:5 factory:1 solar:3 lines workers:6 tower",
}


def step_of_text(text: str) -> Step:
    """One step, from its text ("solar:2", "lines", "addon:drill").

    Raises:
        ValueError: If the step is unknown, or its target doesn't fit it.
    """
    kind, _, target = text.partition(":")
    if kind in COUNTED:
        if not target.isdigit() or int(target) < 1:
            raise ValueError(f"{kind} needs a count of at least 1: {text!r}")
        return Step(kind, int(target))
    if kind == ADDON:
        if target not in ADDONS:
            raise ValueError(f"addon needs one of {', '.join(ADDONS)}: {text!r}")
        return Step(kind, target)
    if kind in (LINES, TOWER) and not target:
        return Step(kind)
    raise ValueError(f"unknown step: {text!r}")


def strategy_of_text(text: str) -> Strategy:
    """A strategy by name (see STRATEGIES), or as steps.

    Raises:
        ValueError: If a step is malformed, a step needs a factory that
            no earlier step builds, or there's no tower step at the end.
    """
    name = text.strip()
    steps = tuple(step_of_text(t) for t in STRATEGIES.get(name, name).split())
    if not steps or steps[-1].kind != TOWER:
        raise ValueError(f"a strategy ends with the tower step: {text!r}")
    built_factory = False
    for step in steps:
        built_factory = built_factory or step.kind == FACTORIES
        if step.kind in NEEDS_A_FACTORY and not built_factory:
            raise ValueError(f"{step} needs a factory step before it: {text!r}")
    return Strategy(name, steps)


DEFAULT_STRATEGY = "grid"


# endregion
# region where a colony stands


def is_connected(state: GameState, start: HolderId, owner: Owner) -> bool:
    """Whether power lines join `start` to its colony's tower."""
    goal, seen, frontier = tower_id(owner), {start}, [start]
    while frontier:
        here = frontier.pop()
        if here == goal:
            return True
        for there in lines_of(state, here):
            if there not in seen:
                seen.add(there)
                frontier.append(there)
    return False


def is_fed_by_solar(state: GameState, start: HolderId) -> bool:
    """Whether power lines join `start` to any solar panel."""
    seen, frontier = {start}, [start]
    while frontier:
        here = frontier.pop()
        building = state["buildings"].get(here)
        if building is not None and building["kind"] == SOLAR:
            return True
        for there in lines_of(state, here):
            if there not in seen:
                seen.add(there)
                frontier.append(there)
    return False


def is_step_done(state: GameState, owner: Owner, step: Step) -> bool:
    if step.kind == WORKERS:
        return len(drones_of(state, owner)) >= step.target
    if step.kind == FACTORIES:
        return len(buildings_of(state, owner, FACTORY)) >= step.target
    if step.kind == SOLARS:
        return len(buildings_of(state, owner, SOLAR)) >= step.target
    if step.kind == LINES:
        return all(is_connected(state, b, owner) for b in buildings_of(state, owner))
    if step.kind == ADDON:
        drones = state["drones"]
        return all(step.target in drones[d]["addons"] for d in drones_of(state, owner))
    return state["towers"][owner]["levels"] >= TOWER_GOAL


def current_step(state: GameState, owner: Owner, strategy: Strategy) -> Step | None:
    """The first step that isn't done (None: the tower is done)."""
    if owner not in state["towers"]:
        return None
    for step in strategy.steps:
        if not is_step_done(state, owner, step):
            return step
    return None


def step_cost(state: GameState, owner: Owner, step: Step | None) -> Cost:
    """The goods the step's next thing takes from the bank."""
    if step is None:
        return {}
    if step.kind == WORKERS:
        return dict(WORKER_COST)
    if step.kind in (FACTORIES, SOLARS):
        return dict(BUILDINGS[FACTORY if step.kind == FACTORIES else SOLAR].cost)
    if step.kind == LINES:
        return dict(LINE_COST)
    if step.kind == ADDON:
        return {str(step.target): 1}
    return level_cost(state["towers"][owner]["levels"])


def resources_lacking(tower: dict, cost: Cost) -> Cost:
    """The resources a colony must still gather for `cost`: what the bank
    lacks of it, with each part it lacks counted as what it's made of."""
    parts = {g: n for g, n in lacking(tower, cost).items() if g in PARTS}
    need = expand_parts(parts)
    for good, n in cost.items():
        if good in RESOURCES:
            need[good] = need.get(good, 0) + n
    return lacking(tower, need)


def wanted_resources(state: GameState, owner: Owner, strategy: Strategy) -> list[Good]:
    """What a colony's workers gather, most wanted first: what the current
    step still lacks, the larger share first; with nothing lacking, the
    resource the bank holds less of."""
    tower = state["towers"].get(owner)
    if tower is None:
        return [CRYSTAL_SHARDS]
    step = current_step(state, owner, strategy)
    cost = step_cost(state, owner, step)
    short = resources_lacking(tower, cost)
    if short:
        need = expand_parts(cost)
        return sorted(short, key=lambda r: (-short[r] / max(1, need.get(r, 1)), r))
    return sorted(RESOURCES, key=lambda r: (tower[r], r))


# endregion
# region what the tower does


def parts_wanted(state: GameState, owner: Owner, step: Step | None) -> list[Good]:
    """The parts the step needs that are neither in the bank nor being
    made, one entry per part (a tower keeps one segment ahead)."""
    if step is None:
        return []
    tower = state["towers"][owner]
    if step.kind == SOLARS:
        need = {CELL: 1}
    elif step.kind == ADDON:
        drones = state["drones"]
        missing = [
            d for d in drones_of(state, owner) if step.target not in drones[d]["addons"]
        ]
        need = {str(step.target): len(missing)}
    elif step.kind == TOWER:
        need = {SEGMENT: level_cost(tower["levels"])[SEGMENT] + 1}
    else:
        return []
    making = [
        state["buildings"][f]["making"] for f in buildings_of(state, owner, FACTORY)
    ]
    wanted = []
    for part, count in need.items():
        wanted += [part] * max(0, count - tower[part] - making.count(part))
    return wanted


def decide_colony_effects(
    world: World, state: GameState, owner: Owner, strategy: Strategy, new_drone: str
) -> list[Effect]:
    """What a colony's tower does now: build a worker (named `new_drone`),
    raise a level, set idle factories to the parts the step needs, and fit
    add-ons to workers beside it."""
    tower = state["towers"].get(owner)
    if tower is None:
        return []
    step = current_step(state, owner, strategy)
    effects: list[Effect] = []
    if step is not None and step.kind == WORKERS and can_build_worker(state, owner):
        if build_spot(world, state, tower) is not None:
            effects.append(build_effect(owner, new_drone))
    if step is not None and step.kind == TOWER:
        levels = tower["levels"]
        if is_covered(tower, level_cost(levels)) and tower["power"] >= level_power(
            levels
        ):
            effects.append(raise_effect(owner))
    bank = dict(tower)
    idle = [
        f
        for f in buildings_of(state, owner, FACTORY)
        if state["buildings"][f]["making"] is None
    ]
    for part in parts_wanted(state, owner, step):
        recipe = PART_RECIPES[part]
        if idle and is_covered(bank, recipe.cost):
            for good, n in recipe.cost.items():
                bank[good] -= n
            effects.append(order_effect(owner, idle.pop(0), part))
    for addon in ADDONS:
        for drone in drones_of(state, owner):
            found = state["drones"][drone]
            if bank[addon] > 0 and addon not in found["addons"]:
                if is_near_tower(tower, position_of(found), BUILD_REACH):
                    bank[addon] -= 1
                    effects.append(fit_effect(owner, drone, addon))
    return effects


# endregion
