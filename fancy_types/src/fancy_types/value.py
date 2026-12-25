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

import copy
import json
from collections.abc import Iterable
from operator import index
from typing import Any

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


def replace_whole(before: Any, after: Any) -> list:
    """The edit that turns any value into `after`: a diff for
    `combine_with`, so a squash of a Value is one change."""
    return ["set_in", [], after]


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
