"""Ledger: a conflux Versioned of effects, read incrementally.

`Versioned.value` replays every change from the start on each read, which
is right for a small value and too slow for a game reading its state ten
times a second. A Ledger wraps one (composition, not a subclass: the
Versioned is unchanged, and syncs as any other) and keeps the state it
last read. New changes that sort after everything applied are applied on
top. One from another peer that sorts earlier (it was written before the
last sync reached us) rolls the state back to the checkpoint before it
and replays from there: rollback, as fighting games do it, from the CRDT.

The order is the Versioned's own (Lamport clock, replica, hash), so
`ledger.state == ledger.log.value` always holds; the tests check it.
"""

from __future__ import annotations

import bisect
import copy
import json
from collections.abc import Callable
from typing import Any

from conflux.change import Change, Hash
from conflux.hashing import json_hash
from conflux.versioned import Versioned

State = Any
Effect = Any
ApplyInPlace = Callable[[State, Effect], State]
"""Applies one effect to a state, changing it, and returns it."""

OrderedChange = tuple[int, str, Hash, Change]
"""(clock, replica, hash, change): sorts as Versioned orders changes. The
hash is unique, so a Change itself is never compared."""

CHECKPOINT_EVERY = 256
"""Applied changes between kept copies of the state."""


def encode_effect(effect: Effect) -> bytes:
    return json.dumps(effect, separators=(",", ":")).encode()


def decode_effect(payload: bytes) -> Effect:
    return json.loads(payload)


class Ledger:
    """One replica's log of effects, and the state they make.

    Args:
        initial: The state before any effect.
        replica: This replica's name; every peer needs its own.
        apply_in_place: The rules. They may change the state they're given.
    """

    def __init__(self, initial: State, *, replica: str, apply_in_place: ApplyInPlace):
        self.replica = replica
        self.log: Versioned = Versioned(
            copy.deepcopy(initial),
            encode=encode_effect,
            decode=decode_effect,
            apply=lambda s, e: apply_in_place(copy.deepcopy(s), e),
        )
        self._apply = apply_in_place
        self._sorted: list[OrderedChange] = []
        self._seen: set[Hash] = set()
        self._state = copy.deepcopy(initial)
        self._applied = 0
        self._checkpoints: list[tuple[int, State]] = [(0, copy.deepcopy(initial))]
        self._synced = False
        """Changes may have arrived that `_sorted` doesn't hold yet."""
        self.rollbacks = 0
        """How many times a late change made it replay (for the HUD)."""

    def write(self, effect: Effect) -> Hash:
        """Records an effect. It sorts after every change held (its clock
        is past theirs), so it's simply added at the end."""
        digest = self.log.write(effect, replica=self.replica)
        [change] = self.log.get_changes([digest])
        self._sorted.append((change.clock, change.replica, digest, change))
        self._seen.add(digest)
        return digest

    def sync(self, other: Ledger) -> None:
        """Both end up holding every change either held."""
        self.log.sync(other.log)
        self._synced = other._synced = True

    def change_count(self) -> int:
        return len(self.log.hashes())

    @property
    def state(self) -> State:
        """The current state. It's the Ledger's own: read it, don't change it."""
        self._take_new_changes()
        self._apply_pending()
        return self._state

    def digest(self) -> Hash:
        """The state's hash: equal on peers that hold the same changes."""
        return json_hash(self.state)

    # --- keeping up ---

    def _take_new_changes(self) -> None:
        if not self._synced:
            return
        self._synced = False
        new = self.log.hashes() - self._seen
        if not new:
            return
        entries = sorted(
            (c.clock, c.replica, digest, c)
            for digest, c in zip(new, self.log.get_changes(new))
        )
        for entry in entries:
            bisect.insort(self._sorted, entry)
        self._seen |= new
        earliest = bisect.bisect_left(self._sorted, entries[0])
        if earliest < self._applied:
            self._roll_back_to(earliest)

    def _roll_back_to(self, position: int) -> None:
        """Back to the last checkpoint at or before `position`."""
        while self._checkpoints[-1][0] > position:
            self._checkpoints.pop()
        self._applied, kept = self._checkpoints[-1]
        self._state = copy.deepcopy(kept)
        self.rollbacks += 1

    def _apply_pending(self) -> None:
        while self._applied < len(self._sorted):
            change = self._sorted[self._applied][3]
            self._state = self._apply(self._state, decode_effect(change.payload))
            self._applied += 1
            if self._applied % CHECKPOINT_EVERY == 0:
                self._checkpoints.append((self._applied, copy.deepcopy(self._state)))
