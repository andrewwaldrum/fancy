"""Squash and keyframes: two ways to make a replica's history smaller.

    squash      Replaces the changes up to a clock with fewer changes that
                reach the same state. The method picks them:

                    drop_redundant      only the changes the state needs.
                                        No new change, so nothing to share:
                                        each replica drops its own.
                    combine_with(diff)  one change that does the run's work.
                                        It covers the run (Change.covers),
                                        so wherever it arrives the run is
                                        dropped: it spreads by sync.

    keyframe    The state at a clock. A replica rebased onto one forgets
                every change at or before that clock, and starts from the
                keyframe's state. History is lost, not compressed.

Both are safe only up to a horizon: a clock no change can still arrive at
or before (see horizon.py). Below it every replica holds the same changes,
so each makes the same squash and the same keyframe on its own: the same
change with the same hash, the same state. Replicas then need to agree
only on when, never on what.

An undo written later, of a change a squash or keyframe has folded in,
finds nothing to undo.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Generic

from fancy_types.change import (
    Change,
    Edit,
    OrderKey,
    State,
    Step,
)

SQUASH_REPLICA = "squash"
"""The replica name a combined change is written under: the same on every
replica, so replicas that squash the same run make the same change."""


@dataclass(frozen=True)
class Run:
    """The changes a squash replaces, and what it needs to replace them.

    Attributes:
        before: The state before the run (the replica's starting state).
        changes: Every change in the run, in apply order, undos included.
        applied: The ones that apply once undos are taken into account.
        step: Applies one change to a state.
        order: The sort key that decides apply order.
        encode: Turns an edit into payload bytes.
        required: The changes, of some offered, needed to reach the state
            all of them reach from `before` (see `change.find_required`), as the
            log computes it.
        after: The state the run reaches from `before`, from the log's
            checkpoints (no replay). Don't change it.
    """

    before: Any
    changes: list[Change]
    applied: list[Change]
    step: Step
    order: OrderKey
    encode: Callable[[Any], bytes]
    required: Callable[[list[Change]], list[Change]]
    after: Callable[[], Any]


SquashMethod = Callable[[Run], list[Change]]
"""Picks the changes that replace a run. Replaying them from `run.before`
must reach the state the run reaches, and the same run must always give the
same changes."""


@dataclass(frozen=True)
class Keyframe(Generic[State]):
    """The state at a clock: a new start for a replica's history.

    Attributes:
        clock: Every change at or before it is folded into `state`.
        state: The state those changes make.
    """

    clock: int
    state: State


def drop_redundant(run: Run) -> list[Change]:
    """Keeps only the changes the run's state needs (see `change.find_required`).

    A trial stops once it converges, so an overwritten change costs the
    changes up to its overwrite (for a Value, only those in related paths);
    one that's never overwritten, like a counter's, costs a replay.
    """
    return run.required(run.applied)


def covered_by(changes: list[Change]) -> tuple[str, ...]:
    """The hashes a change replacing `changes` covers: theirs, and what
    any earlier squash among them covered (so replicas that never took that
    squash drop its originals too)."""
    combined = Change.combine_run(SQUASH_REPLICA, b"", changes)
    return () if combined is None else combined.covers


def combine_with(diff: Callable[[State, State], Edit]) -> SquashMethod:
    """A method that replaces a run with one change.

    Args:
        diff: Makes the edit that turns one state into another. It must be
            deterministic, so every replica makes the same change.

    Returns:
        The method. The change it makes sorts where the run's last change
        did, under SQUASH_REPLICA, and covers the run.
    """

    def combine(run: Run) -> list[Change]:
        if not run.changes:
            return []
        payload = run.encode(diff(run.before, run.after()))
        return [Change.combine_run(SQUASH_REPLICA, payload, run.changes)]

    return combine
