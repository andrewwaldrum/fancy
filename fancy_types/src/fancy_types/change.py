"""Change: one encoded edit, stamped with a Lamport clock and the replica
that wrote it, and named by its hash; and the functions over sets of
changes: ordering, replay, undo, and finding the changes a state needs.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Hashable, Iterable, Mapping, MutableMapping
from dataclasses import dataclass
from functools import reduce
from hashlib import sha256
from typing import Any, TypeVar

from fancy_types.hashing import Hash

State = TypeVar("State")
Edit = TypeVar("Edit")

Step = Callable[[State, "Change"], State]
"""Applies one change to a state, returning the new state."""

OrderKey = Callable[["Change"], Any]
"""Maps a change to a sort key that decides where it applies."""

Undoes = Callable[["Change"], "Hash | None"]
"""Names the change a change undoes, or None for an ordinary change."""

Memo = MutableMapping[tuple[Hashable, "Hash"], Any]
"""Results of steps already taken: (key of the state before, change hash)
-> the state after."""


@dataclass(frozen=True, slots=True)
class Change:
    """One edit, as written by one replica.

    Attributes:
        clock: The Lamport clock when the change was written: one more than
            the highest clock its replica had seen.
        replica: The name of the replica that wrote it.
        payload: The encoded edit.
        covers: The hashes of the changes this one replaces, sorted, for a
            squash (see squash.py). Wherever it arrives they are dropped,
            and they are never taken again. Empty for an ordinary change.
    """

    clock: int
    replica: str
    payload: bytes
    covers: tuple[Hash, ...] = ()

    def digest(self) -> Hash:
        """Returns the hash that identifies this change.

        Returns:
            The SHA-256 hex digest of the clock, replica, covers (when
            there are any, so ordinary changes keep their hashes), and
            payload.
        """
        # The header contains no literal newline, so the boundary is unambiguous.
        fields = [
            self.clock,
            self.replica,
            *([list(self.covers)] if self.covers else []),
        ]
        header = json.dumps(fields, separators=(",", ":")).encode("utf-8")
        # TODO you got a hashing library, maybe use that instead of sha256 directly.
        return sha256(header + b"\n" + self.payload).hexdigest()


# ===================================================================
# Ordering and replay
# ===================================================================


def clock_order(change: Change) -> tuple[int, str]:
    """Orders changes by clock, then replica name (the default order).

    Args:
        change: The change to place.

    Returns:
        The sort key `(clock, replica)`.
    """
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


def identity(value: Any) -> Any:
    """Returns `value` unchanged."""
    return value


def replay(initial: State, changes: Iterable[Change], step: Step) -> State:
    """Applies changes to a copy of an initial state.

    Args:
        initial: The state to start from. It is copied, never modified.
        changes: The changes to apply, already in apply order.
        step: Applies one change to a state.

    Returns:
        The resulting state.
    """
    return reduce(step, changes, copy.deepcopy(initial))


def same_state(
    initial: State,
    changes: Mapping[Hash, Change],
    step: Step,
    target: Any,
    order: OrderKey = clock_order,
    view: Callable[[State], Any] = identity,
) -> bool:
    """Checks whether a set of changes replays to a target state.

    Args:
        initial: The state to start from.
        changes: Changes by hash, in any order.
        step: Applies one change to a state.
        target: The view of the state to compare against.
        order: The sort key that decides apply order.
        view: Projects a state to the part that matters, such as the files
            a state renders to. Defaults to the whole state.

    Returns:
        True if the replayed state's view equals `target`. False if it
        differs, or if the changes can't be replayed, as when an edit needs
        a change that isn't in the set.
    """
    try:
        return view(replay(initial, ordered(changes, order), step)) == target
    except Exception:
        return False


def cancelled(changes: list[Change], undoes: Undoes) -> set[Hash]:
    """Finds the changes that undos cancel.

    An undo cancels an earlier change unless the undo is itself cancelled
    by a later undo, so undoing an undo redoes the change.

    Args:
        changes: Changes in apply order.
        undoes: Names the change a change undoes, or None.

    Returns:
        The hashes of cancelled changes, undos among them.
    """
    found: set[Hash] = set()
    seen: set[Hash] = set()
    for change in reversed(changes):
        digest = change.digest()
        seen.add(digest)
        target = undoes(change)
        if digest not in found and target is not None and target not in seen:
            found.add(target)
    return found


def active(changes: list[Change], undoes: Undoes) -> list[Change]:
    """Picks the changes that apply once undos are taken into account.

    Args:
        changes: Changes in apply order.
        undoes: Names the change a change undoes, or None.

    Returns:
        The changes to apply, in apply order: none of the undos, and none
        of the changes they cancel.

    Example:
        >>> a, b = Change(1, "r", b"a"), Change(2, "r", b"b")
        >>> undo_b = Change(3, "r", b.digest().encode())
        >>> targets = {undo_b.digest(): b.digest()}
        >>> [c.payload for c in active([a, b, undo_b], lambda c: targets.get(c.digest()))]
        [b'a']
    """
    gone = cancelled(changes, undoes)
    return [c for c in changes if c.digest() not in gone and undoes(c) is None]


def memoized(step: Step, key: Callable[[State], Hashable], memo: Memo) -> Step:
    """Wraps a step so each (state, change) pair is computed once.

    Useful when a step is expensive or has effects, such as running a
    command: a replay that reaches the same state as before reuses the
    recorded result instead of running the step again.

    Args:
        step: The step to wrap.
        key: Maps a state to a hashable key. States with equal keys must be
            equal.
        memo: Where results are kept. It is updated in place.

    Returns:
        A step with the same results as `step`.
    """

    def cached(state: State, change: Change) -> State:
        slot = (key(state), change.digest())
        if slot not in memo:
            memo[slot] = step(state, change)
        return copy.deepcopy(memo[slot])

    return cached


def without(changes: Mapping[Hash, Change], digest: Hash) -> dict[Hash, Change]:
    """Returns a copy of `changes` without the change named by `digest`."""
    return {h: c for h, c in changes.items() if h != digest}


def required(
    initial: State,
    held: Mapping[Hash, Change],
    offered: Mapping[Hash, Change],
    step: Step,
    order: OrderKey = clock_order,
    view: Callable[[State], Any] = identity,
) -> list[Change]:
    """Finds the offered changes needed to reach the fully merged state.

    The target is the state that `held` plus all of `offered` replays to.
    Each offered change, in apply order, is dropped if the target is still
    reached without it. The result is irredundant (no single kept change can
    be dropped) but not always the smallest such set. This costs one replay
    per offered change.

    Args:
        initial: The state to start from.
        held: Changes the receiver already has, by hash.
        offered: Changes the receiver could take, by hash.
        step: Applies one change to a state.
        order: The sort key that decides apply order.
        view: Projects a state to the part that must match. Defaults to the
            whole state.

    Returns:
        The offered changes to take, in apply order.
    """
    target = view(replay(initial, ordered({**held, **offered}, order), step))

    def keep_if_needed(kept: dict[Hash, Change], change: Change) -> dict[Hash, Change]:
        trial = without(kept, change.digest())
        reached = same_state(initial, {**held, **trial}, step, target, order, view)
        return trial if reached else kept

    kept = reduce(keep_if_needed, ordered(offered, order), dict(offered))
    return ordered(kept, order)


# ===================================================================
# Saving
# ===================================================================


def change_to_json(change: Change) -> dict[str, Any]:
    """A change as JSON (its payload must be UTF-8, as Value's are)."""
    data = {
        "clock": change.clock,
        "replica": change.replica,
        "payload": change.payload.decode(),
    }
    return {**data, "covers": list(change.covers)} if change.covers else data


def change_from_json(data: Mapping[str, Any]) -> Change:
    covers = tuple(data.get("covers", ()))
    return Change(data["clock"], data["replica"], data["payload"].encode(), covers)
