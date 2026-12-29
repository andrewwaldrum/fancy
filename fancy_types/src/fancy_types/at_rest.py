"""A log at rest: a Versioned's changes in a store, and a ref naming its
head.

    write_through(log, store)   every change the log takes is put as well
    save(log, home, name)       puts the changes and a head; points the ref
                                at it (merging first whatever it pointed at)
    load(log, home, name)       takes what the ref's head holds
    settle(log, home, name, c)  folds history through clock c into a
                                keyframe: those changes leave memory, and
                                stay at rest, listed by the head before
    history(home, name)         the heads, newest first
    changes_at_rest(home, head) a head's changes, read from the store

A head (an fj1 object of kind `head`, see docs/recipes.md) lists the log's
clock, base, retired digests and changes, the log-state it starts from, and
the head it replaced. The state is kept as JSON: by default the state must
be JSON already (as a Value's is); pass a `StateCodec` for any other.

The ref is the meeting point. `save` reads it, takes what that head holds,
then swaps it from that head to its own; if another save swapped first, it
takes that one too and tries again. Two replicas saving under one name
merge there, as a sync would.

Example:
    >>> from fancy_types import Value, repository
    >>> home = repository()
    >>> mine = Value(0, replica="a")
    >>> mine += 5
    >>> head = save(mine, home, "heads/a")
    >>> again = Value(0, replica="a")
    >>> load(again, home, "heads/a") == head
    True
    >>> again.value
    5
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fancy_types import _core
from fancy_types.change import Change, identity
from fancy_types.hashing import Hash
from fancy_types.squash import Keyframe
from fancy_types.store import Repository, Store, StoreLike
from fancy_types.versioned import Versioned

LOG_STATE = "log-state"
"""The kind a log's start state is kept as."""


@dataclass(frozen=True)
class StateCodec:
    """How a log's start state is kept: as JSON, and back.

    Attributes:
        to_json: A state as a JSON value. It must not change the state.
        of_json: The state a JSON value stands for.
    """

    to_json: Callable[[Any], Any]
    of_json: Callable[[Any], Any]


JSON_STATE = StateCodec(identity, identity)
"""For states that are JSON values already."""


# region: writing


def write_through(log: Versioned, store: Store | StoreLike | None) -> None:
    """Puts every change the log holds into a store, and from now on each
    one it takes (written, merged, squashed in or loaded). None stops.

    Args:
        log: The log.
        store: The store, or None.
    """
    log._log.write_through(store)


def save(
    log: Versioned, home: Repository, name: str, codec: StateCodec = JSON_STATE
) -> Hash:
    """Puts a log at rest under a name: its changes, its start state and a
    head, then points the ref at the head.

    What the ref pointed at is taken first (see `load`), so nothing saved
    there is lost; if another save moves the ref meanwhile, that is taken
    too and the swap tried again. Saving a log with nothing new leaves the
    ref where it is.

    Args:
        log: The log to save.
        home: Where: its store and refs.
        name: The ref to point at the head.
        codec: How the start state is kept.

    Returns:
        The new head's digest.

    Raises:
        FileExistsError: If another swap holds the ref's lock.
        ValueError: If the ref's head started from another initial state.
    """
    while True:
        current = home.refs.read(name)
        if current is not None:
            take(log, home.store, current, codec)
        state = home.store.put_value(codec.to_json(log._initial), LOG_STATE)
        if current is not None and current == log._log.head_digest(
            state, _core.head_start(home.store, current)[2]
        ):
            return current  # nothing new: the head would be the same
        head = log._log.save(home.store, state, current)
        if home.refs.swap(name, current, head):
            return head


# endregion

# region: reading


def take(
    log: Versioned, store: Store, head: Hash, codec: StateCodec = JSON_STATE
) -> int:
    """Takes what a head holds that a log lacks.

    If the head starts from a newer keyframe than the log, the log rebases
    onto it first. Then it takes the head's changes after its base, what the
    head retired, and its clock.

    Args:
        log: The log to fill.
        store: Where the head and its changes are.
        head: The head's digest.
        codec: How the start state is kept.

    Returns:
        How many changes were taken.

    Raises:
        KeyError: If the head, its state or one of its changes isn't held.
        ValueError: If the head isn't one, or neither has a keyframe and
            they started from different initial states.
    """
    base, start, _ = _core.head_start(store, head)
    ours = log.base
    if base is not None and (ours is None or base > ours.clock):
        state = store.get_value(start)
        if state is None:
            raise KeyError(f"the store has no {start}")
        log.rebase(Keyframe(base, codec.of_json(state)))
    elif base is None and ours is None:
        initial = _core.hash_value(LOG_STATE, codec.to_json(log._initial))
        if initial != start:
            raise ValueError(
                f"head {head} started from another initial state than this log"
            )
    return log._log.take_head(store, head)


def load(
    log: Versioned, home: Repository, name: str, codec: StateCodec = JSON_STATE
) -> Hash | None:
    """Takes what the head a ref names holds (see `take`).

    Args:
        log: The log to fill: made with the same functions as the one
            saved, and the same initial state unless the head has a keyframe.
        home: Where: its store and refs.
        name: The ref.
        codec: How the start state is kept.

    Returns:
        The head's digest, or None if the ref isn't there (nothing taken).
    """
    head = home.refs.read(name)
    if head is not None:
        take(log, home.store, head, codec)
    return head


def settle(
    log: Versioned,
    home: Repository,
    name: str,
    through: int,
    codec: StateCodec = JSON_STATE,
) -> Hash:
    """Folds history through a clock into a keyframe, and saves.

    The log is saved first, so a head lists every change; then it rebases
    onto the keyframe at `through`, and is saved again. The changes folded
    in leave memory and stay at rest, listed by the head before
    (`history`, `changes_at_rest`). Call it only up to a horizon (see
    horizon.py), as for any keyframe.

    Args:
        log: The log.
        home: Where: its store and refs.
        name: The ref.
        through: The keyframe's clock.
        codec: How states are kept.

    Returns:
        The new head's digest.
    """
    save(log, home, name, codec)
    log.rebase(log.keyframe(through))
    return save(log, home, name, codec)


def history(home: Repository, name: str) -> list[Hash]:
    """The heads a ref has named, newest first; empty if it isn't there."""
    head = home.refs.read(name)
    return [] if head is None else _core.head_history(home.store, head)


def changes_at_rest(home: Repository, head: Hash) -> list[Change]:
    """A head's changes, in its apply order, read from the store.

    Raises:
        KeyError: If the head or one of its changes isn't held.
    """
    digests = _core.read_head(home.store, head)["changes"]
    changes = home.store.get_changes(digests)
    if len(changes) != len(digests):
        held = {change.digest() for change in changes}
        missing = next(d for d in digests if d not in held)
        raise KeyError(f"the store has no {missing}")
    return changes


# endregion
