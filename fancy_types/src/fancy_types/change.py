"""Change: one encoded edit, stamped with a Lamport clock and the replica
that wrote it, and named by its hash (the core's `Change`); and the order
changes apply in.

    clock_order(change)          the default order: (clock, replica)
    ordered(changes, order)      changes in the order every replica applies
    replay(initial, changes, s)  a state, from changes already in order
    find_required(initial, held, ...) the offered changes a state needs

A log of changes is `Versioned` (versioned.py); undo, squash and the rest
are the log's.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping
from functools import reduce
from typing import Any, TypeVar

from fancy_types import _core
from fancy_types._core import Change
from fancy_types.hashing import Hash

__all__ = [
    "Change",
    "Edit",
    "Hash",
    "OrderKey",
    "State",
    "Step",
    "clock_order",
    "ordered",
    "replay",
    "find_required",
]

State = TypeVar("State")
Edit = TypeVar("Edit")

Step = Callable[[State, Change], State]
"""Applies one change to a state, returning the new state."""

OrderKey = Callable[[Change], Any]
"""Maps a change to a sort key that decides where it applies."""


# region: order


def clock_order(change: Change) -> tuple[int, str]:
    """Orders changes by clock, then replica name (the default order)."""
    return (change.clock, change.replica)


def ordered(
    changes: Mapping[Hash, Change], order: OrderKey = clock_order
) -> list[Change]:
    """Sorts changes into the order every replica applies them in.

    Args:
        changes: Changes by hash.
        order: A sort key for one change. Ties are broken by hash, so the
            result is the same on every replica whatever the input order.

    Returns:
        The changes in apply order.
    """
    return [
        change
        for _, change in sorted(
            changes.items(), key=lambda item: (order(item[1]), item[0])
        )
    ]


# endregion

# region: replay


def replay(initial: State, changes: Iterable[Change], step: Step) -> State:
    """Applies changes, already in apply order, to a copy of a state.

    Args:
        initial: The state to start from. It is copied, never modified.
        changes: The changes to apply.
        step: Applies one change to a state.

    Returns:
        The resulting state.
    """
    return reduce(step, changes, copy.deepcopy(initial))


def find_required(
    initial: State,
    held: Mapping[Hash, Change],
    offered: Mapping[Hash, Change],
    step: Step,
    order: OrderKey = clock_order,
    view: Callable[[State], Any] | None = None,
) -> list[Change]:
    """Finds the offered changes needed to reach the fully merged state.

    The target is the state that `held` plus all of `offered` replays to.
    Each offered change, in apply order, is dropped if the target is still
    reached without it. The result is irredundant (no single kept change can
    be dropped) but not always the smallest such set.

    The core computes it: each trial replays only the changes after the one
    on trial, and stops once its state equals the state with the change
    kept. States that compare equal must step alike. Worst case (a state
    that never converges, like a counter): one replay per offered change.

    Args:
        initial: The state to start from. It is copied, never modified.
        held: Changes the receiver already has, by hash.
        offered: Changes the receiver could take, by hash.
        step: Applies one change to a state. It may change the state.
        order: The sort key that decides apply order.
        view: Projects a state to the part that must match; the whole
            state if None.

    Returns:
        The offered changes to take, in apply order.
    """
    return _core.find_required(
        initial,
        list(held.values()),
        list(offered.values()),
        step,
        key=None if order is clock_order else order,
        view=view,
    )


# endregion
