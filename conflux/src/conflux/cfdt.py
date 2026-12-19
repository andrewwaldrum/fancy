"""Conflict-free data types: values that replicas edit apart and merge.

A versioned value is an initial state plus a log of changes. Each change
holds one encoded edit, stamped with a Lamport clock and the name of the
replica that wrote it, and is identified by its hash. Replicas exchange the
changes the other is missing. A value is its initial state with every change
applied in one deterministic order, so replicas holding the same changes
hold the same value, whatever order the changes arrived in.

Types:
    Change: One encoded edit with its clock and replica, named by its hash.
    Versioned: A replica's log of changes over any state, with pluggable
        encoding, application, and ordering of edits.
    Value: A Versioned that reads and writes like the int, dict, list, or
        set it holds.

Example:
    >>> alice = Value(1, replica="alice")
    >>> bob = Value(1, replica="bob")
    >>> alice += 1
    >>> bob += 1
    >>> alice.sync(bob)
    >>> alice.value, bob.value
    (3, 3)
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Hashable, Iterable, Mapping, MutableMapping
from dataclasses import dataclass
from functools import reduce
from hashlib import sha256
from operator import index
from typing import Any, Generic, Literal, TypeVar, get_args

# (logical counter, replica ID, value)
Revision = tuple[int, str, int]
State = TypeVar("State")
Edit = TypeVar("Edit")

Hash = str
"""The SHA-256 hex digest that identifies a change."""

Step = Callable[[State, "Change"], State]
"""Applies one change to a state, returning the new state."""

OrderKey = Callable[["Change"], Any]
"""Maps a change to a sort key that decides where it applies."""

SyncMode = Literal["all", "required"]
"""Which changes a sync exchanges: every one, or only those the state needs."""

SYNC_MODES: tuple[str, ...] = get_args(SyncMode)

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
    """

    clock: int
    replica: str
    payload: bytes

    def digest(self) -> Hash:
        """Returns the hash that identifies this change.

        Returns:
            The SHA-256 hex digest of the clock, replica, and payload.
        """
        # The header contains no literal newline, so the boundary is unambiguous.
        header = json.dumps([self.clock, self.replica], separators=(",", ":")).encode(
            "utf-8"
        )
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
# Versioned
# ===================================================================

_UNSET: Any = object()


class Versioned(Generic[State, Edit]):
    """A replica's log of changes over a state.

    Replicas that start from the same initial state, and use the same
    `encode`, `decode`, `apply`, and `order`, converge once they hold the
    same changes.

    Args:
        initial: The state before any change.
        encode: Turns an edit into payload bytes.
        decode: Turns payload bytes back into an edit.
        apply: Returns the state after one edit. It should not modify the
            state it is given.
        order: A sort key that decides the order changes apply in. Defaults
            to `clock_order`. Ties are broken by hash. Keep the clock first
            if later writes should win over the changes their replica saw.
        undoes: Names the change an edit undoes, or None for an ordinary
            edit. With it, the value skips undone changes (see `active`).
            Defaults to no undo.
        key: Maps a state to a hashable key. With it, each step's result is
            remembered by (state key, change hash) and reused, so `apply`
            runs once per distinct state and change. Defaults to no memo.
        results: Remembered results to start from, as `results` returns.

    Example:
        >>> notes = Versioned(
        ...     [],
        ...     encode=str.encode,
        ...     decode=bytes.decode,
        ...     apply=lambda state, edit: [*state, edit],
        ... )
        >>> _ = notes.write("hello", replica="a")
        >>> notes.value
        ['hello']
    """

    def __init__(
        self,
        initial: State,
        *,
        encode: Callable[[Edit], bytes],
        decode: Callable[[bytes], Edit],
        apply: Callable[[State, Edit], State],
        order: OrderKey = clock_order,
        undoes: Callable[[Edit], Hash | None] | None = None,
        key: Callable[[State], Hashable] | None = None,
        results: Mapping[tuple[Hashable, Hash], State] | None = None,
    ):
        self._initial = initial
        self._encode = encode
        self._decode = decode
        self._apply = apply
        self._order = order
        self._undoes = undoes
        self._key = key
        self._results: dict[tuple[Hashable, Hash], State] = dict(results or {})
        self._changes: dict[Hash, Change] | None = None
        self._clock = 0

    # --- writing ---

    def write(self, edit: Edit, *, replica: str, result: Any = _UNSET) -> Hash:
        """Records an edit as a new change.

        Args:
            edit: The edit to record.
            replica: The name of the replica writing it.
            result: The state after the edit, when it was already carried
                out (a command that ran). It is remembered as the step's
                result from the current value, so replay won't redo it.
                Needs `key`.

        Returns:
            The new change's hash.

        Raises:
            ValueError: If `result` is given without `key`.
        """
        change = Change(self._clock + 1, replica, self._encode(edit))
        digest = change.digest()
        if result is not _UNSET:
            if self._key is None:
                raise ValueError("result needs a key to remember it by")
            self._results[(self._key(self.value), digest)] = copy.deepcopy(result)
        self._store(digest, change)
        return digest

    def merge(self, changes: Iterable[Change]) -> None:
        """Adds changes from another replica. Changes already held are no-ops.

        Args:
            changes: The changes to add.
        """
        for change in changes:
            self._store(change.digest(), change)

    def _store(self, digest: Hash, change: Change) -> None:
        if self._changes is None:
            self._changes = {}
        self._changes[digest] = change
        self._clock = max(self._clock, change.clock)

    def _see(self, changes: Iterable[Change]) -> None:
        """Moves the clock past `changes`, whether or not they are kept.

        A later write here must come after everything this replica has seen.
        Otherwise a skipped change could arrive later and undo it.
        """
        self._clock = max([self._clock, *(c.clock for c in changes)])

    # --- reading ---

    def _undo_target(self, change: Change) -> Hash | None:
        if self._undoes is None:
            return None
        return self._undoes(self._decode(change.payload))

    def _apply_change(self, state: State, change: Change) -> State:
        if self._undo_target(change) is not None:
            return state  # undos act by cancelling, never by applying
        return self._apply(state, self._decode(change.payload))

    @property
    def _step(self) -> Step:
        if self._key is None:
            return self._apply_change
        return memoized(self._apply_change, self._key, self._results)

    def changes(self) -> list[Change]:
        """Returns every change held, in apply order, undone or not."""
        return ordered(self._changes or {}, self._order)

    def applied(self) -> list[Change]:
        """Returns the changes the value applies: all but undos and the
        changes they undo, in apply order."""
        return active(self.changes(), self._undo_target)

    def undone(self) -> set[Hash]:
        """Returns the hashes of changes an undo cancels, undos among them."""
        return cancelled(self.changes(), self._undo_target)

    @property
    def value(self) -> State:
        """The current state: the initial state with every applied change.

        Each read returns a fresh copy, so changing it can't change this
        replica.
        """
        return replay(self._initial, self.applied(), self._step)

    def trace(self) -> list[tuple[Change, State, State]]:
        """Returns each applied change with the states before and after it."""
        state, steps = copy.deepcopy(self._initial), []
        for change in self.applied():
            after = self._step(state, change)
            steps.append((change, state, after))
            state = after
        return steps

    @property
    def results(self) -> dict[tuple[Hashable, Hash], State]:
        """The remembered step results, to save and pass back as `results`."""
        return dict(self._results)

    def hashes(self) -> set[Hash]:
        """Returns the hashes of every change this replica holds."""
        return set(self._changes or ())

    def missing_hashes(self, offered: Iterable[Hash]) -> set[Hash]:
        """Returns the offered hashes this replica doesn't hold.

        Args:
            offered: Hashes another replica holds.
        """
        return set(offered).difference(self._changes or ())

    def get_changes(self, hashes: Iterable[Hash]) -> list[Change]:
        """Returns the changes for the given hashes.

        Args:
            hashes: Hashes of changes this replica holds.

        Raises:
            KeyError: If a hash is unknown.
        """
        changes = self._changes if self._changes is not None else {}
        return [changes[digest] for digest in hashes]

    # --- minimal changes ---

    def required_changes(self, offered: Iterable[Change]) -> list[Change]:
        """Finds the offered changes this replica needs.

        These are the changes needed to reach the state this replica would
        have with all of `offered`. See `required`.

        Args:
            offered: Changes from another replica. Ones already held are
                ignored.

        Returns:
            The changes to take, in apply order.
        """
        held = self._changes or {}
        new = {c.digest(): c for c in offered if c.digest() not in held}
        return required(self._initial, held, new, self._step, self._order)

    def minimal_changes(self) -> list[Change]:
        """Finds an irredundant subset of this replica's changes.

        Returns:
            Changes, in apply order, that replay from the initial state to
            the current one.
        """
        return required(self._initial, {}, self._changes or {}, self._step, self._order)

    # --- syncing ---

    def pull(self, other: Versioned[State, Edit], mode: SyncMode = "all") -> None:
        """Merges the changes this replica is missing from another.

        Args:
            other: The replica to pull from.
            mode: "all" takes every missing change. "required" takes only
                those that change the final state.

        Raises:
            ValueError: If `mode` is unknown.
        """
        if mode not in SYNC_MODES:
            raise ValueError(f"mode must be one of {SYNC_MODES}, got {mode!r}")
        offered = other.get_changes(self.missing_hashes(other.hashes()))
        self._see(offered)
        self.merge(offered if mode == "all" else self.required_changes(offered))

    def needs_sync(self, other: Versioned[State, Edit], mode: SyncMode) -> bool:
        """Checks whether pulling from another replica would change anything.

        Args:
            other: The replica to compare with.
            mode: The sync mode. For "required", the states must also
                differ.

        Returns:
            True if `other` holds hashes this replica lacks and, for
            "required", has a different state.
        """
        lacking = self.missing_hashes(other.hashes())
        return bool(lacking) and (mode == "all" or self.value != other.value)

    def sync(self, other: Versioned[State, Edit], mode: SyncMode = "all") -> None:
        """Brings this replica and another up to date with each other.

        This replica pulls from `other`, then `other` syncs back if it still
        needs to. Each pull leaves the puller missing nothing it needs, so
        this stops after at most one round each way.

        Args:
            other: The replica to sync with.
            mode: "all" leaves both holding every hash. "required" leaves
                both in the same state, possibly with different hashes.

        Raises:
            ValueError: If `mode` is unknown.
        """
        self.pull(other, mode)
        if other.needs_sync(self, mode):
            other.sync(self, mode)


# ===================================================================
# Value
# ===================================================================


Path = list
"""Keys from the outside in: ["depends", "numpy"] is state["depends"]["numpy"]."""


def assoc_in(state: Any, path: Path, value: Any) -> Any:
    """A copy of `state` with the value at `path` set; missing dicts on
    the way are made. `state` isn't modified."""
    if not path:
        return value
    key, *rest = path
    inner = state[key] if isinstance(state, list) else state.get(key, {})
    copied = state.copy()
    copied[key] = assoc_in(inner, rest, value)
    return copied


def dissoc_in(state: Any, path: Path) -> Any:
    """A copy of `state` without the value at `path`. A path that isn't
    there changes nothing (two replicas may delete the same key)."""
    key, *rest = path
    if isinstance(state, dict) and key not in state:
        return state
    copied = state.copy()
    if rest:
        copied[key] = dissoc_in(state[key], rest)
    else:
        del copied[key]
    return copied


def apply_edit(state: Any, edit: list) -> Any:
    """Applies one Value edit, returning a new state.

    Args:
        state: An int, dict, list, or set. It is not modified.
        edit: `["increment", amount]`, `["set_item", key, value]`,
            `["append", item]`, `["add", item]`, `["set_in", path, value]`,
            or `["delete_in", path]`.

    Returns:
        The state after the edit.

    Raises:
        ValueError: If the edit kind is unknown.
    """
    kind, *args = edit

    if kind == "increment":
        return state + args[0]
    if kind == "set_in":
        return assoc_in(state, *args)
    if kind == "delete_in":
        return dissoc_in(state, args[0])

    state = state.copy()
    if kind == "set_item":
        key, value = args
        state[key] = value
    elif kind == "append":
        state.append(args[0])
    elif kind == "add":
        state.add(args[0])
    else:
        raise ValueError(f"Unknown edit: {kind!r}")
    return state


class Value(Versioned):
    """A Versioned that reads and writes like the int, dict, list, or set it
    holds.

    Edits are encoded as JSON, so values must be JSON-serializable. Tuples
    come back as lists.

    Args:
        initial: The starting value. It is copied.
        replica: This replica's name. Every replica needs a distinct name.
        order: A sort key that decides the order changes apply in. See
            `Versioned`.

    Example:
        >>> items = Value([], replica="alice")
        >>> items.append("pear")
        >>> list(items)
        ['pear']
    """

    def __init__(self, initial, *, replica: str, order: OrderKey = clock_order):
        self._replica = replica
        super().__init__(
            copy.deepcopy(initial),
            encode=lambda edit: json.dumps(edit, sort_keys=True).encode("utf-8"),
            decode=json.loads,
            apply=apply_edit,
            order=order,
        )

    def __eq__(self, other):
        """Compares equal to its value, or to another Value with an equal
        value."""
        if isinstance(other, Value):
            other = other.value
        return self.value == other

    __hash__ = None  # Mutable, so unhashable (as defining __eq__ implies).

    def __repr__(self):
        return repr(self.value)

    def __bool__(self):
        return bool(self.value)

    def __len__(self):
        return len(self.value)

    def __iter__(self):
        return iter(self.value)

    def __contains__(self, item):
        return item in self.value

    def __getitem__(self, key):
        return self.value[key]

    def __setitem__(self, key, value):
        """Sets a dict key or list item.

        A negative list index is recorded as the position it refers to now.

        Raises:
            IndexError: If a list index is out of range.
            TypeError: If the value isn't a dict or list, or a dict key isn't
                a string.
        """
        current = super().value
        if isinstance(current, list):
            key = index(key)
            if key < 0:
                key += len(current)
            if not 0 <= key < len(current):
                raise IndexError("list assignment index out of range")
        elif not isinstance(current, dict):
            raise TypeError("item assignment requires a dict or list")
        elif not isinstance(key, str):
            raise TypeError("this codec requires string dict keys")

        self.write(("set_item", key, value), replica=self._replica)

    def set_in(self, path: Iterable[str | int], value) -> None:
        """Sets a value inside nested dicts (and lists), making missing dicts:
        `v.set_in(["depends", "numpy"], "1.26")`. Edits to different paths
        merge; edits to the same path: the later one wins.

        Raises:
            ValueError: If the path is empty.
        """
        path = list(path)
        if not path:
            raise ValueError("set_in needs a path")
        self.write(("set_in", path, value), replica=self._replica)

    def delete_in(self, path: Iterable[str | int]) -> None:
        """Removes a value inside nested dicts (and lists).

        Raises:
            ValueError: If the path is empty.
        """
        path = list(path)
        if not path:
            raise ValueError("delete_in needs a path")
        self.write(("delete_in", path), replica=self._replica)

    def __delitem__(self, key):
        """Removes a dict key or list item."""
        self.delete_in([key])

    def append(self, item):
        """Appends an item to a list.

        Raises:
            TypeError: If the value isn't a list.
        """
        if not isinstance(super().value, list):
            raise TypeError("append requires a list")
        self.write(("append", item), replica=self._replica)

    def add(self, item):
        """Adds a scalar member to a set.

        Raises:
            TypeError: If the value isn't a set, or the item isn't a scalar.
        """
        current = super().value
        if not isinstance(current, set):
            raise TypeError("add requires a set")
        hash(item)
        if type(item) not in (str, int, float, bool, type(None)):
            raise TypeError("this codec requires scalar set members")
        self.write(("add", item), replica=self._replica)

    def __add__(self, other):
        return self.value + other

    def __radd__(self, other):
        return other + self.value

    def __iadd__(self, amount):
        """Increments an int by an int amount.

        Raises:
            TypeError: If the value or the amount isn't an int.
        """
        if type(super().value) is not int or type(amount) is not int:
            raise TypeError("this adapter supports += for integers")
        self.write(("increment", amount), replica=self._replica)
        return self
