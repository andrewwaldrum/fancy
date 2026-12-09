"""Conflict-free data types: values that replicas edit apart and merge.

A value is an initial state plus a log of changes. Each change is one edit
(an op and its arguments, as JSON), stamped with a Lamport clock and the
replica that wrote it, and named by its hash. Replicas swap the changes the
other is missing; the value is the initial state with every change applied
in one deterministic order, (clock, replica, hash), so replicas that hold
the same changes hold the same value, whatever order they arrived in.

    Change    one edit: clock, replica, payload (JSON bytes); named by hash
    Log       an immutable set of changes, by hash, and the highest clock
    Adapter   a kind's ops: how each edit turns one state into the next
    Value     a mutable handle: a replica's log, read and written like the
              number, dict, list or set it holds

Everything but Value is immutable, and the functions on it are pure.

An edit can stop applying once concurrent edits land before it (deleting a
key another replica deleted first, say). Writes check edits against the
current state and raise, but replay skips edits that no longer apply, so
merging never fails.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import reduce
from hashlib import sha256
from types import MappingProxyType
from typing import Any
from dataclasses import dataclass

# (logical counter, replica ID, value)
Revision = tuple[int, str, int]

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Generic, TypeVar

State = TypeVar("State")
Edit = TypeVar("Edit")


@dataclass(frozen=True, slots=True)
class Change:
    clock: int
    replica: str
    payload: bytes

    def digest(self) -> str:
        # The header contains no literal newline, so the boundary is unambiguous.
        header = json.dumps([self.clock, self.replica], separators=(",", ":")).encode(
            "utf-8"
        )
        return sha256(header + b"\n" + self.payload).hexdigest()


class Versioned(Generic[State, Edit]):
    def __init__(
        self,
        initial: State,
        *,
        encode: Callable[[Edit], bytes],
        decode: Callable[[bytes], Edit],
        apply: Callable[[State, Edit], State],
    ):
        self._initial = initial
        self._encode = encode
        self._decode = decode
        self._apply = apply
        self._changes: dict[str, Change] | None = None
        self._clock = 0

    def write(self, edit: Edit, *, replica: str) -> str:
        change = Change(self._clock + 1, replica, self._encode(edit))
        digest = change.digest()
        self._store(digest, change)
        return digest

    def hashes(self) -> set[str]:
        return set(self._changes or ())

    def missing_hashes(self, offered: Iterable[str]) -> set[str]:
        """Return the offered hashes this instance does not have."""
        return set(offered).difference(self._changes or ())

    def get_changes(self, hashes: Iterable[str]) -> list[Change]:
        """Return the requested changes. Raise KeyError for unknown hashes."""
        changes = self._changes if self._changes is not None else {}
        return [changes[digest] for digest in hashes]

    def merge(self, changes: Iterable[Change]) -> None:
        for change in changes:
            self._store(change.digest(), change)

    def _store(self, digest: str, change: Change) -> None:
        if self._changes is None:
            self._changes = {}
        self._changes[digest] = change
        self._clock = max(self._clock, change.clock)

    @property
    def value(self) -> State:
        """The current state: a fresh copy, so changing it can't change
        this replica."""
        state = copy.deepcopy(self._initial)
        if self._changes is None:
            return state

        ordered = sorted(
            self._changes.items(),
            key=lambda item: (item[1].clock, item[1].replica, item[0]),
        )
        for _, change in ordered:
            state = self._apply(state, self._decode(change.payload))
        return state


from copy import deepcopy
import json
from operator import index


def apply_edit(state, edit):
    kind, *args = edit

    if kind == "increment":
        return state + args[0]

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
    def __init__(self, initial, *, replica):
        self._replica = replica
        super().__init__(
            deepcopy(initial),
            encode=lambda edit: json.dumps(edit, sort_keys=True).encode("utf-8"),
            decode=json.loads,
            apply=apply_edit,
        )

    def __eq__(self, other):
        """Equal to its value, or to another Value with an equal value."""
        if isinstance(other, Value):
            other = other.value
        return self.value == other

    __hash__ = None  # mutable, so unhashable (as defining __eq__ implies)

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

    def append(self, item):
        if not isinstance(super().value, list):
            raise TypeError("append requires a list")
        self.write(("append", item), replica=self._replica)

    def add(self, item):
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
        if type(super().value) is not int or type(amount) is not int:
            raise TypeError("this adapter supports += for integers")
        self.write(("increment", amount), replica=self._replica)
        return self
