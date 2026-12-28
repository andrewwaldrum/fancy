"""Ledger: a fancy_types Versioned of effects, read incrementally.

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

History is forgotten at keyframes (see net.py for when). A Ledger marks a
keyframe at a clock it knows is final: it keeps the state there and its
digest. Rebased onto one, it drops every change at or before that clock,
the start of `arrivals` with them (cursors still count from the first
arrival ever), and ignores such changes if they arrive later.
"""

from __future__ import annotations

import bisect
from collections.abc import Callable, Iterable
from typing import Any

from fancy_types.change import Change, Hash
from fancy_types.hashing import json_hash
from fancy_types.squash import Keyframe
from fancy_types.versioned import Versioned

from .codec import decode_effect, encode_effect
from .config import RUNTIME

State = Any

CONTAINERS = (dict, list)


def copy_json(value: Any) -> Any:
    """A deep copy of JSON data (dicts, lists and scalars), as
    copy.deepcopy makes, but quicker: no memo (JSON shares nothing), and
    a dict is copied whole before its containers are (the marks are
    thousands of strings)."""
    kind = type(value)
    if kind is dict:
        copied = value.copy()
        for key, item in copied.items():
            if type(item) in CONTAINERS:
                copied[key] = copy_json(item)
        return copied
    if kind is list:
        return [copy_json(v) if type(v) in CONTAINERS else v for v in value]
    return value


Effect = Any
ApplyInPlace = Callable[[State, Effect], State]
"""Applies one effect to a state, changing it, and returns it."""
Journal = Callable[[Change], None]
"""Told of every change new to this ledger: written here, or merged."""

OrderedChange = tuple[int, str, Hash, Change]
"""(clock, replica, hash, change): sorts as Versioned orders changes. The
hash is unique, so a Change itself is never compared."""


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
            copy_json(initial),
            encode=encode_effect,
            decode=decode_effect,
            apply=lambda s, e: apply_in_place(copy_json(s), e),
        )
        self.arrivals: list[Change] = []
        """Every change held, in the order it came to this ledger, from
        position `arrivals_start` on (the ones before were forgotten)."""
        self.arrivals_start = 0
        self._base_digest: Hash | None = None
        self.base: Keyframe | None = None
        """The keyframe this ledger starts from; None for the initial state."""
        self.marks: dict[int, Hash] = {}
        """Keyframes made here: clock -> digest of the state there."""
        self._frames: dict[int, State] = {}
        self.rollbacks = 0
        """How many times a late change made it replay (for the HUD)."""
        self._initial = copy_json(initial)
        self._apply = apply_in_place
        self.journal = journal
        """Told of each new change; set it after loading saved changes."""
        self._sorted: list[OrderedChange] = []
        self._seen: set[Hash] = set()
        self._state = copy_json(initial)
        self._applied = 0
        self._checkpoints: list[tuple[int, State]] = [(0, copy_json(initial))]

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
        new = {c.digest(): c for c in changes if c.clock > self.base_clock}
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
        """Changes held: the ones after the base."""
        return len(self._sorted)

    def arrival_count(self) -> int:
        """Changes that ever arrived here: the cursor past the last one."""
        return self.arrivals_start + len(self.arrivals)

    def arrivals_from(self, cursor: int, limit: int) -> list[Change]:
        """Up to `limit` arrivals from position `cursor` (or from the first
        one still held, if those before were forgotten)."""
        start = max(cursor, self.arrivals_start) - self.arrivals_start
        return self.arrivals[start : start + limit]

    def latest_clock(self) -> int:
        """The highest clock held: this replica's next write is past it."""
        return self._sorted[-1][0] if self._sorted else self.base_clock

    def base_digest(self) -> Hash:
        """The digest of the state it started from ("" with no base)."""
        if self.base is None:
            return ""
        if self._base_digest is None:
            self._base_digest = json_hash(self.base.state)
        return self._base_digest

    @property
    def base_clock(self) -> int:
        return self.base.clock if self.base is not None else 0

    @property
    def state(self) -> State:
        """The current state. It's the Ledger's own: read it, don't change it."""
        self._apply_pending()
        return self._state

    def digest(self) -> Hash:
        """The state's hash: equal on peers that hold the same changes."""
        return json_hash(self.state)

    def state_at_clock(self, clock: int) -> State:
        """The state made by the changes with clocks up to `clock` (a copy).

        Raises:
            ValueError: If `clock` is before the base (that's forgotten).
        """
        if clock < self.base_clock:
            raise ValueError(f"clock {clock} is before the base at {self.base_clock}")
        end = bisect.bisect_right(self._sorted, (clock, "\U0010ffff"))
        position, kept = max(
            (c for c in self._checkpoints if c[0] <= end), key=lambda c: c[0]
        )
        state = copy_json(kept)
        for entry in self._sorted[position:end]:
            state = self._apply(state, decode_effect(entry[3].payload))
        return state

    def digest_at_clock(self, clock: int) -> Hash:
        return json_hash(self.state_at_clock(clock))

    # --- keyframes ---

    def mark_keyframe(self, clock: int) -> Hash:
        """Keeps the state at `clock` as a keyframe, and returns its digest.
        Call it only at a clock that is final (see net.py).

        Raises:
            ValueError: If `clock` is before the base.
        """
        state = self.state_at_clock(clock)
        self._frames[clock] = state
        self.marks[clock] = json_hash(state)
        for old in sorted(self.marks)[: -RUNTIME.marks_kept]:
            del self.marks[old]
            self._frames.pop(old, None)
        return self.marks[clock]

    def keyframe_at(self, clock: int) -> Keyframe:
        """A keyframe this ledger marked (a copy).

        Raises:
            KeyError: If it marked none at `clock`.
        """
        return Keyframe(clock, copy_json(self._frames[clock]))

    def rebase_to_mark(self, clock: int) -> None:
        """Starts again from a keyframe marked here, forgetting the history
        before it. The state now is kept: the keyframe came from it.

        Raises:
            KeyError: If it marked none at `clock`.
            ValueError: If it is older than the base.
        """
        removed = self._forget_through(self.keyframe_at(clock))
        if self._applied >= removed:
            later = [(p - removed, s) for p, s in self._checkpoints if p > removed]
            self._applied -= removed
            self._checkpoints = [(0, copy_json(self._frames[clock])), *later]
        else:
            self._restart_from_base()

    def rebase(self, keyframe: Keyframe) -> None:
        """Starts again from a keyframe from elsewhere (another peer, or a
        store), forgetting the history before it. The changes held after it
        are replayed onto it.

        Raises:
            ValueError: If it is older than the base.
        """
        self._forget_through(keyframe)
        self._restart_from_base()

    def _forget_through(self, keyframe: Keyframe) -> int:
        """Drops what the keyframe folds in; returns how many sorted
        changes went."""
        if keyframe.clock < self.base_clock:
            raise ValueError(
                f"keyframe at {keyframe.clock} is older than the base at "
                f"{self.base_clock}"
            )
        self.log.rebase(keyframe)
        self.base = Keyframe(keyframe.clock, copy_json(keyframe.state))
        self._base_digest: Hash | None = None
        removed = bisect.bisect_right(self._sorted, (keyframe.clock, "\U0010ffff"))
        self._sorted = self._sorted[removed:]
        first_kept = next(
            (i for i, c in enumerate(self.arrivals) if c.clock > keyframe.clock),
            len(self.arrivals),
        )
        self.arrivals = self.arrivals[first_kept:]
        self.arrivals_start += first_kept
        self._seen = {entry[2] for entry in self._sorted}
        for old in [c for c in self.marks if c < keyframe.clock]:
            del self.marks[old]
            self._frames.pop(old, None)
        return removed

    def _restart_from_base(self) -> None:
        assert self.base is not None
        self._applied, self._state = 0, copy_json(self.base.state)
        self._checkpoints = [(0, copy_json(self.base.state))]

    # --- keeping up ---

    def _roll_back_to(self, position: int) -> None:
        """Back to the last checkpoint at or before `position`."""
        while self._checkpoints[-1][0] > position:
            self._checkpoints.pop()
        self._applied, kept = self._checkpoints[-1]
        self._state = copy_json(kept)
        self.rollbacks += 1

    def _apply_pending(self) -> None:
        while self._applied < len(self._sorted):
            change = self._sorted[self._applied][3]
            self._state = self._apply(self._state, decode_effect(change.payload))
            self._applied += 1
            if self._applied % RUNTIME.checkpoint_every == 0:
                self._checkpoints.append((self._applied, copy_json(self._state)))
