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
        state = self._initial
        if self._changes is None:
            return state

        ordered = sorted(
            self._changes.items(),
            key=lambda item: (item[1].clock, item[1].replica, item[0]),
        )
        for _, change in ordered:
            state = self._apply(state, self._decode(change.payload))
        return state


def replica():
    return Versioned(
        {"color": "gray", "size": 1},
        encode=lambda edit: json.dumps(edit, sort_keys=True).encode("utf-8"),
        decode=json.loads,
        apply=lambda state, edit: {**state, **edit},
    )


alice, bob = replica(), replica()
alice.write({"color": "red"}, replica="alice")
bob.write({"color": "blue"}, replica="bob")
bob.write({"size": 2}, replica="bob")

alice.merge(bob.get_changes(alice.missing_hashes(bob.hashes())))
bob.merge(alice.get_changes(bob.missing_hashes(alice.hashes())))
print(alice.value)
assert alice.value == bob.value == {"color": "blue", "size": 2}
