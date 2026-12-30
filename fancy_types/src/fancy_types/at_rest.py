"""A log at rest: a Versioned's changes in a store, and a ref naming its
head. `v` is a Versioned; its core log (`v.log`) does the work.

    write_through(v, store)     every change the log takes is put as well
    save(v, home, name)         puts the changes and a head; points the ref
                                at it (merging first whatever it pointed at)
    load(v, home, name)         takes what the ref's head holds
    settle(v, home, name, c)    folds history through clock c into a
                                keyframe: those changes leave memory, and
                                stay at rest, listed by the head before
    history(home, name)         the heads, newest first
    changes_at_rest(home, head) a head's changes, read from the store

A head (an fj1 object of kind `head`, see docs/recipes.md) lists the log's
clock, base, retired hashes and changes, the log-state it starts from, and
the head it replaced. The state is kept as JSON: by default the state must
be JSON already (as a Value's is); pass a `StateCodec` for any other.

The work is the Rust core's (`fancy_core::rest`), on the log; these
functions call it.

The ref is the meeting point. `save_log` reads it, takes what that head holds,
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
from fancy_types.change import Change
from fancy_types.hashing import Hash
from fancy_types.store import Repository, Store, StoreLike
from fancy_types.versioned import Versioned


@dataclass(frozen=True)
class StateCodec:
    """How a log's start state is kept: as JSON, and back. Pass none for a
    state that is JSON already.

    Attributes:
        to_json: A state as a JSON value. It must not change the state.
        of_json: The state a JSON value stands for.
    """

    to_json: Callable[[Any], Any]
    of_json: Callable[[Any], Any]


# region: writing


def write_through(versioned: Versioned, store: Store | StoreLike | None) -> None:
    """Puts every change the log holds into a store, and from now on each
    one it takes (written, merged, squashed in or loaded). None stops."""
    versioned.log.write_through(store)


def save_log(
    versioned: Versioned,
    home: Repository,
    name: str,
    codec: StateCodec | None = None,
) -> Hash:
    """Puts a log at rest under a name: its changes, its start state and a
    head, then points the ref at the head.

    What the ref pointed at is taken first (see `load_log`), so nothing saved
    there is lost; if another save moves the ref meanwhile, that is taken
    too and the swap tried again. Saving a log with nothing new leaves the
    ref where it is.

    Returns:
        The new head's hash.

    Raises:
        FileExistsError: If another swap holds the ref's lock.
        ValueError: If the ref's head started from another initial state.
    """
    return versioned.log.save_log(home.store, home.refs, name, codec)


def settle_log(
    versioned: Versioned,
    home: Repository,
    name: str,
    through: int,
    codec: StateCodec | None = None,
) -> Hash:
    """Folds history through a clock into a keyframe, and saves.

    The log is saved first, so a head lists every change; then it rebases
    onto the keyframe at `through`, and is saved again. The changes folded
    in leave memory and stay at rest, listed by the head before
    (`head_history`, `changes_of_head`). Call it only up to a horizon (see
    horizon.py), as for any keyframe.

    Returns:
        The new head's hash.
    """
    return versioned.log.settle_log(home.store, home.refs, name, through, codec)


# endregion

# region: reading


def take_head(
    versioned: Versioned, store: Store, head: Hash, codec: StateCodec | None = None
) -> int:
    """Takes what a head holds that a log lacks.

    If the head starts from a newer keyframe than the log, the log rebases
    onto it first. Then it takes the head's changes after its base, what the
    head retired, and its clock.

    Returns:
        How many changes were taken.

    Raises:
        KeyError: If the head, its state or one of its changes isn't held.
        ValueError: If the head isn't one, or neither has a keyframe and
            they started from different initial states.
    """
    return versioned.log.take_head(store, head, codec)


def load_log(
    versioned: Versioned,
    home: Repository,
    name: str,
    codec: StateCodec | None = None,
) -> Hash | None:
    """Takes what the head a ref names holds (see `take_head`). The log must be
    made with the same functions as the one saved, and the same initial
    state unless the head has a keyframe.

    Returns:
        The head's hash, or None if the ref isn't there (nothing taken).
    """
    return versioned.log.load_log(home.store, home.refs, name, codec)


def head_history(home: Repository, name: str) -> list[Hash]:
    """The heads a ref has named, newest first; empty if it isn't there."""
    head = home.refs.read_ref(name)
    return [] if head is None else _core.head_history(home.store, head)


def changes_of_head(home: Repository, head: Hash) -> list[Change]:
    """A head's changes, in its apply order, read from the store.

    Raises:
        KeyError: If the head or one of its changes isn't held.
    """
    return _core.changes_of_head(home.store, head)


# endregion
