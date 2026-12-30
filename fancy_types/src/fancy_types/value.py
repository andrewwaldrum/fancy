"""Value: a Versioned that reads and edits like the int, dict, list, or set
it holds, with JSON-encoded edits; and the pure functions that apply them.

Example:
    >>> alice = Value(1, replica="alice")
    >>> bob = Value(1, replica="bob")
    >>> alice += 1
    >>> bob += 1
    >>> alice.sync_changes(bob)
    >>> alice.value, bob.value
    (3, 3)
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from fancy_types import _core
from fancy_types.change import OrderKey, clock_order
from fancy_types.versioned import Versioned

apply_edit = _core.apply_edit
"""apply_edit(state, edit) -> the state after one Value edit: the core's
rules, the only copy. `state` isn't changed.

    ["increment", n]           a number plus n
    ["set_item", key, value]   a dict key or list index set
    ["append", item]           an item on the end of a list
    ["add", item]              a scalar added to a set
    ["set_in", path, value]    the value at a path set (missing dicts made;
                               an empty path replaces the whole value)
    ["delete_in", path]        the value at a path gone (a missing dict key
                               changes nothing)

Raises:
    ValueError: If the edit is unknown, or doesn't fit the state.
    TypeError: If the state isn't the kind the edit needs.
    IndexError, KeyError: For a list index or dict key that isn't there.
"""


def replace_whole(before: Any, after: Any) -> list:
    """The edit that turns any value into `after`: a diff for
    `combine_with`, so a squash of a Value is one change."""
    return ["set_in", [], after]


def path_of(path: Iterable[str | int]) -> list[str | int]:
    """A path for `set_in` or `delete_in`, as a list.

    Raises:
        ValueError: If it's empty.
    """
    path = list(path)
    if not path:
        raise ValueError("a path needs at least one key")
    return path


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
            apply=apply_edit,
            order=order,
        )

    def _make_log(self, initial) -> _core.ValueLog:
        return _core.ValueLog(
            initial, key=None if self._order is clock_order else self._order
        )

    @property
    def value(self):
        """The current value, a new copy."""
        return self.log.copy_state()

    def same_value(self, other: Value) -> bool:
        """Whether another Value holds the same value, compared natively
        (parts both share are skipped): stricter than `==`, as `1`, `1.0`
        and `True` differ."""
        return other is self or self.log.has_same_state(other.log)

    def __eq__(self, other):
        """Compares equal to its value, or to another Value with an equal
        value."""
        if isinstance(other, Value):
            if self.same_value(other):
                return True
            other = other.log.current_state()
        return self.log.current_state() == other

    __hash__ = None  # Mutable, so unhashable (as defining __eq__ implies).

    def __repr__(self):
        return repr(self.log.current_state())

    def __bool__(self):
        return self.log.is_state_truthy()

    def __len__(self):
        return self.log.state_length()

    def __iter__(self):
        return iter(self.value)

    def __contains__(self, item):
        found = self.log.has_state_key(item)
        return item in self.log.current_state() if found is None else found

    def __getitem__(self, key):
        if isinstance(key, slice):
            return self.value[key]
        return self.log.state_item(key)

    def write_edit(self, edit: list, *, replica: str) -> str:
        """Records an edit as a new change, if it applies to the current
        value, and returns its hash. Every edit method writes through it.

        A negative list index on its path is recorded as the position it
        means now, so it names the same item wherever it's replayed.

        Raises:
            ValueError: If the edit is unknown, or doesn't fit the value.
            TypeError: If the value isn't the kind the edit needs (a dict
                key that isn't a string, a set member that isn't a scalar),
                or the edit holds what JSON can't.
            IndexError, KeyError: For a list index or dict key that isn't
                there.
            Nothing is written when it raises.
        """
        return self.log.write_edit(replica, edit).hash()

    def __setitem__(self, key, value):
        """Sets a dict key or list item (see `write_edit`)."""
        self.write_edit(["set_item", key, value], replica=self._replica)

    def set_in(self, path: Iterable[str | int], value) -> None:
        """Sets a value inside nested dicts (and lists), making missing dicts:
        `v.set_in(["depends", "numpy"], "1.26")`. Edits to different paths
        merge; edits to the same path: the later one wins.

        Raises:
            ValueError: If the path is empty (to replace the whole value,
                write `["set_in", [], value]`). And see `write_edit`.
        """
        self.write_edit(["set_in", path_of(path), value], replica=self._replica)

    def delete_in(self, path: Iterable[str | int]) -> None:
        """Removes a value inside nested dicts (and lists).

        Raises:
            ValueError: If the path is empty. And see `write_edit`.
        """
        self.write_edit(["delete_in", path_of(path)], replica=self._replica)

    def __delitem__(self, key):
        """Removes a dict key or list item."""
        self.delete_in([key])

    def append(self, item):
        """Appends an item to a list (see `write_edit`)."""
        self.write_edit(["append", item], replica=self._replica)

    def add(self, item):
        """Adds a scalar member to a set (see `write_edit`)."""
        self.write_edit(["add", item], replica=self._replica)

    def __add__(self, other):
        return self.value + other

    def __radd__(self, other):
        return other + self.value

    def __iadd__(self, amount):
        """Increments an int by an int amount.

        Raises:
            TypeError: If the value or the amount isn't an int.
        """
        if self.log.state_type_name() != "int" or type(amount) is not int:
            raise TypeError("+= is for an int value and an int amount")
        self.write_edit(["increment", amount], replica=self._replica)
        return self
