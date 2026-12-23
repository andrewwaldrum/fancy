"""Controls: a player's input, as the effects their ship writes.

    {"move": 1 | -1}     forward or back along the heading   } any mix,
    {"turn": 1 | -1}     TURN_STEP degrees                   } in one
    {"climb": 1 | -1}    up or down                          } fly step
    {"blast": "ahead"}   at what's ahead of the ship, below its nose
    {"blast": [ox, oy, oz, dx, dy, dz]}   at what a ray hits (a click)
    {"deposit": true}    the ship's shards into its tower, if near it

The ship moves like a drone (motion.py): freely, sliding along what it
bumps. Blasts land where a ray first meets a solid piece, found by
marching through the world.
"""

from __future__ import annotations

import math
from typing import Any

from .effects import (
    SHIP_MOVE,
    Effect,
    GameState,
    blast_effect,
    deposit_effect,
    fly_effect,
    ship_top,
)
from .fractal import solid_leaf_at
from .motion import SHIP_RADIUS, Position, position_of, slide
from .world import World

TURN_STEP = 9
SHIP_SPEED = 0.55
CLIMB_SPEED = 0.4
BLAST_DIVE = 0.45
"""How steeply below the nose "ahead" aims (in radians)."""
RAY_STEP = 0.1
RAY_LENGTH = 24.0
assert math.hypot(SHIP_SPEED, CLIMB_SPEED) <= SHIP_MOVE


def sign_of(value: Any) -> int:
    return (value > 0) - (value < 0) if isinstance(value, (int, float)) else 0


def heading_of(yaw: float) -> tuple[float, float]:
    """(dx, dz) of a heading: yaw 0 faces -z, 90 faces +x."""
    angle = math.radians(yaw)
    return math.sin(angle), -math.cos(angle)


def find_ray_hit(
    world: World, state: GameState, origin: Position, direction: Position
) -> Position | None:
    """Where a ray first meets a solid piece, or the sea.

    None if it meets nothing within RAY_LENGTH, or leaves the world.
    """
    spec = world.spec
    length = math.sqrt(sum(d * d for d in direction)) or 1.0
    step = tuple(d / length * RAY_STEP for d in direction)
    point = origin
    for _ in range(int(RAY_LENGTH / RAY_STEP)):
        point = tuple(p + s for p, s in zip(point, step))  # type: ignore[assignment]
        if not (0 <= point[0] < spec.width and 0 <= point[2] < spec.depth):
            return None
        if point[1] <= spec.sea_level:
            return point
        if solid_leaf_at(world, state["cells"], point) is not None:
            return point
    return None


def fly_step(
    world: World, state: GameState, ship: str, message: dict[str, Any]
) -> Effect | None:
    """One step of flight: turn, then move and climb, sliding."""
    move, turn, climb = (sign_of(message.get(k)) for k in ("move", "turn", "climb"))
    if not (move or turn or climb):
        return None
    found = state["ships"][ship]
    yaw = (found["yaw"] + turn * TURN_STEP) % 360
    dx, dz = heading_of(yaw)
    delta = (dx * move * SHIP_SPEED, climb * CLIMB_SPEED, dz * move * SHIP_SPEED)
    here = position_of(found)
    there = slide(world, state, here, delta, SHIP_RADIUS, ship_top(world))
    return fly_effect(ship, there, yaw)


def ship_effects(
    world: World, state: GameState, ship: str, message: dict[str, Any], tick: int
) -> list[Effect]:
    """The effects a message asks of a ship (none if it has none)."""
    found = state["ships"].get(ship)
    if found is None:
        return []
    effects = []
    flown = fly_step(world, state, ship, message)
    if flown is not None:
        effects.append(flown)
    target = message.get("blast")
    if target is not None:
        if target == "ahead":
            dx, dz = heading_of(found["yaw"])
            origin = position_of(found)
            direction = (
                dx * math.cos(BLAST_DIVE),
                -math.sin(BLAST_DIVE),
                dz * math.cos(BLAST_DIVE),
            )
        else:
            origin, direction = tuple(target[:3]), tuple(target[3:6])
        hit = find_ray_hit(world, state, origin, direction)  # type: ignore[arg-type]
        if hit is not None:
            effects.append(blast_effect(ship, hit, tick))
    if message.get("deposit"):
        effects.append(deposit_effect(ship))
    return effects
