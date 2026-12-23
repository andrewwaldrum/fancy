"""Ledger: a conflux Versioned of effects, read incrementally.

`Versioned.value` replays every change from the start on each read, which
is right for a small value and too slow for a game reading its state ten
times a second. A Ledger wraps one (composition, not a subclass: the
Versioned is unchanged) and keeps the state it last read. New changes
that sort after everything applied are applied on top. One from another
peer that sorts earlier (written before it reached us) rolls the state
back to the checkpoint before it and replays from there.

The order is the Versioned's own (Lamport clock, replica, hash), so
`ledger.state == ledger.log.value` always holds; the tests check it.

For sync between processes, a Ledger also keeps its changes in the order
they arrived here (`arrivals`): a peer asks another for everything after
a cursor, and so gets what it wrote and what it heard from others.
"""

from __future__ import annotations

import bisect
import copy
import json
from collections.abc import Callable, Iterable
from typing import Any

from conflux.change import Change, Hash
from conflux.hashing import json_hash
from conflux.versioned import Versioned

State = Any
Effect = Any
ApplyInPlace = Callable[[State, Effect], State]
"""Applies one effect to a state, changing it, and returns it."""
Journal = Callable[[Change], None]
"""Told of every change new to this ledger: written here, or merged."""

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
        journal: Told of each new change (to save it), if given.
    """

    def __init__(
        self,
        initial: State,
        *,
        replica: str,
        apply_in_place: ApplyInPlace,
        journal: Journal | None = None,
    ):
        self.replica = replica
        self.log: Versioned = Versioned(
            copy.deepcopy(initial),
            encode=encode_effect,
            decode=decode_effect,
            apply=lambda s, e: apply_in_place(copy.deepcopy(s), e),
        )
        self.arrivals: list[Change] = []
        """Every change held, in the order it came to this ledger."""
        self.rollbacks = 0
        """How many times a late change made it replay (for the HUD)."""
        self._initial = copy.deepcopy(initial)
        self._apply = apply_in_place
        self.journal = journal
        """Told of each new change; set it after loading saved changes."""
        self._sorted: list[OrderedChange] = []
        self._seen: set[Hash] = set()
        self._state = copy.deepcopy(initial)
        self._applied = 0
        self._checkpoints: list[tuple[int, State]] = [(0, copy.deepcopy(initial))]

    # --- writing and merging ---

    def write(self, effect: Effect) -> Hash:
        """Records an effect. It sorts after every change held (its clock
        is past theirs), so it's simply added at the end."""
        digest = self.log.write(effect, replica=self.replica)
        [change] = self.log.get_changes([digest])
        self._sorted.append((change.clock, change.replica, digest, change))
        self._note_arrival(digest, change)
        return digest

    def merge(self, changes: Iterable[Change]) -> int:
        """Adds changes from elsewhere; returns how many were new."""
        new = {c.digest(): c for c in changes}
        new = {d: c for d, c in new.items() if d not in self._seen}
        if not new:
            return 0
        self.log.merge(new.values())
        entries = sorted((c.clock, c.replica, d, c) for d, c in new.items())
        for entry in entries:
            bisect.insort(self._sorted, entry)
        for digest, change in new.items():
            self._note_arrival(digest, change)
        earliest = bisect.bisect_left(self._sorted, entries[0])
        if earliest < self._applied:
            self._roll_back_to(earliest)
        return len(new)

    def sync(self, other: Ledger) -> None:
        """Both end up holding every change either held (in one process)."""
        self.merge(other.arrivals)
        other.merge(self.arrivals)

    def _note_arrival(self, digest: Hash, change: Change) -> None:
        self._seen.add(digest)
        self.arrivals.append(change)
        if self.journal is not None:
            self.journal(change)

    # --- reading ---

    def change_count(self) -> int:
        return len(self.arrivals)

    def latest_clock(self) -> int:
        """The highest clock held: this replica's next write is past it."""
        return self._sorted[-1][0] if self._sorted else 0

    @property
    def state(self) -> State:
        """The current state. It's the Ledger's own: read it, don't change it."""
        self._apply_pending()
        return self._state

    def digest(self) -> Hash:
        """The state's hash: equal on peers that hold the same changes."""
        return json_hash(self.state)

    def state_at_clock(self, clock: int) -> State:
        """The state made by the changes with clocks up to `clock` (a copy)."""
        end = bisect.bisect_right(self._sorted, (clock, "\U0010ffff"))
        position, kept = max(
            (c for c in self._checkpoints if c[0] <= end), key=lambda c: c[0]
        )
        state = copy.deepcopy(kept)
        for entry in self._sorted[position:end]:
            state = self._apply(state, decode_effect(entry[3].payload))
        return state

    def digest_at_clock(self, clock: int) -> Hash:
        return json_hash(self.state_at_clock(clock))

    # --- keeping up ---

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
