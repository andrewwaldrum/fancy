"""Value: a Versioned that reads and edits like the int, dict, list, or set
it holds, with JSON-encoded edits; and the pure functions that apply them.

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

import json
from collections.abc import Iterable
from operator import index
from typing import Any

from fancy_types import _core
from fancy_types.change import OrderKey, clock_order
from fancy_types.versioned import Versioned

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


_MISSING: Any = object()


def assoc_in_place(state: Any, path: Path, value: Any) -> Any:
    """Sets the value at `path` in `state` itself, making missing dicts on
    the way. Returns the state (`value`, for an empty path)."""
    if not path:
        return value
    *outer, last = path
    target = state
    for key in outer:
        if isinstance(target, list):
            target = target[key]
            continue
        inner = target.get(key, _MISSING)
        if inner is _MISSING:
            inner = target[key] = {}
        target = inner
    target[last] = value
    return state


def dissoc_in_place(state: Any, path: Path) -> Any:
    """Removes the value at `path` from `state` itself. A path that isn't
    there changes nothing (two replicas may delete the same key)."""
    *outer, last = path
    target = state
    for key in outer:
        if isinstance(target, dict) and key not in target:
            return state
        target = target[key]
    if isinstance(target, dict) and last not in target:
        return state
    del target[last]
    return state


def apply_edit_in_place(state: Any, edit: list) -> Any:
    """Applies one Value edit like `apply_edit`, but changes `state` itself
    where it can, so an edit costs what it touches, not the whole state.
    For a Versioned's log, which owns the states it steps.

    Returns:
        The state after the edit.

    Raises:
        ValueError: If the edit kind is unknown.
    """
    kind, *args = edit
    if kind == "increment":
        return state + args[0]
    if kind == "set_in":
        return assoc_in_place(state, *args)
    if kind == "delete_in":
        return dissoc_in_place(state, args[0])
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


def replace_whole(before: Any, after: Any) -> list:
    """The edit that turns any value into `after`: a diff for
    `combine_with`, so a squash of a Value is one change."""
    return ["set_in", [], after]


def encode_edit(edit: list) -> bytes:
    """An edit's payload: its canonical JSON."""
    return _core.canonical_json(edit)


class Value(Versioned):
    """A Versioned that reads and writes like the int, dict, list, or set it
    holds.

    The state lives in the Rust core as a persistent value, and edits apply
    there natively: a write costs what it touches, and a snapshot costs
    nothing. Reads convert to plain Python values.

    Values must be JSON values (dict keys are strings, ints fit in i64 or
    u64, floats are finite), or sets of scalars. Tuples come back as lists.
    Sets keep `1`, `1.0` and `True` apart, which Python's sets don't.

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
            initial,
            encode=encode_edit,
            decode=json.loads,
            apply=apply_edit_in_place,
            order=order,
        )

    def _make_log(self, initial) -> _core.ValueLog:
        return _core.ValueLog(
            initial, key=None if self._order is clock_order else self._order
        )

    @property
    def value(self):
        """The current value, a new copy."""
        return self._log.value()

    def same_value(self, other: Value) -> bool:
        """Whether another Value holds the same value, compared natively
        (parts both share are skipped): stricter than `==`, as `1`, `1.0`
        and `True` differ."""
        return other is self or self._log.same(other._log)

    def __eq__(self, other):
        """Compares equal to its value, or to another Value with an equal
        value."""
        if isinstance(other, Value):
            if self.same_value(other):
                return True
            other = other._current()
        return self._current() == other

    __hash__ = None  # Mutable, so unhashable (as defining __eq__ implies).

    def __repr__(self):
        return repr(self._current())

    def __bool__(self):
        return self._log.truthy()

    def __len__(self):
        return self._log.length()

    def __iter__(self):
        return iter(self.value)

    def __contains__(self, item):
        found = self._log.has(item)
        return item in self._current() if found is None else found

    def __getitem__(self, key):
        if isinstance(key, slice):
            return self.value[key]
        return self._log.item(key)

    def __setitem__(self, key, value):
        """Sets a dict key or list item.

        A negative list index is recorded as the position it refers to now.

        Raises:
            IndexError: If a list index is out of range.
            TypeError: If the value isn't a dict or list, or a dict key isn't
                a string.
        """
        kind = self._log.kind()
        if kind == "list":
            key = index(key)
            length = self._log.length()
            if key < 0:
                key += length
            if not 0 <= key < length:
                raise IndexError("list assignment index out of range")
        elif kind != "dict":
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
        if self._log.kind() != "list":
            raise TypeError("append requires a list")
        self.write(("append", item), replica=self._replica)

    def add(self, item):
        """Adds a scalar member to a set.

        Raises:
            TypeError: If the value isn't a set, or the item isn't a scalar.
        """
        if self._log.kind() != "set":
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
        if self._log.kind() != "int" or type(amount) is not int:
            raise TypeError("this adapter supports += for integers")
        self.write(("increment", amount), replica=self._replica)
        return self
