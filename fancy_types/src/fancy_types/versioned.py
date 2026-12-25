"""Versioned: a replica's log of changes over any state, with pluggable
encoding, application, and ordering of edits. Replicas exchange the changes
the other is missing, and converge once they hold the same ones.

History can be made smaller (see squash.py): `squash` replaces the changes
up to a clock with fewer that reach the same state, and `rebase` starts
again from a keyframe, forgetting everything before it. Hashes a replica
dropped on purpose are retired: sync never asks for them again."""

from __future__ import annotations

import copy
from collections.abc import Callable, Hashable, Iterable, Mapping
from typing import Any, Generic, Literal, get_args

from fancy_types.change import (
    Change,
    Edit,
    Hash,
    OrderKey,
    State,
    Step,
    active,
    cancelled,
    clock_order,
    memoized,
    ordered,
    replay,
    required,
)
from fancy_types.squash import Keyframe, Run, SquashMethod, drop_redundant

SyncMode = Literal["all", "required"]
"""Which changes a sync exchanges: every one, or only those the state needs."""

SYNC_MODES: tuple[str, ...] = get_args(SyncMode)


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
        self._retired: dict[Hash, int] = {}
        """Hashes dropped on purpose -> a clock at or after theirs."""
        self._base: Keyframe[State] | None = None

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
        self._clock = max(self._clock, change.clock)
        if digest in self._retired or self._is_before_base(change):
            self._retired.setdefault(digest, change.clock)
            return
        for covered in change.covers:
            self._retire(covered, change.clock)
        if self._changes is None:
            self._changes = {}
        self._changes[digest] = change

    def _retire(self, digest: Hash, clock: int) -> None:
        """Drops a change on purpose, and never takes it again. `clock` is
        at or after the change's own (a covered change's isn't known)."""
        self._retired[digest] = clock
        if self._changes is not None:
            self._changes.pop(digest, None)

    def _is_before_base(self, change: Change) -> bool:
        return self._base is not None and change.clock <= self._base.clock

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
        return set(offered).difference(self._changes or (), self._retired)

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

    # --- making history smaller ---

    def _run_through(self, through: int | None) -> list[Change]:
        return [c for c in self.changes() if through is None or c.clock <= through]

    def squash(
        self, through: int | None = None, method: SquashMethod = drop_redundant
    ) -> list[Hash]:
        """Replaces the changes up to a clock with fewer that reach the same
        state. The value doesn't change.

        Call it only up to a horizon (see horizon.py). A change that
        arrives later at or before `through` would apply in a different
        place than it would have among the originals.

        Args:
            through: The last clock to squash; every change if None.
            method: Picks the replacements: `drop_redundant` (the default)
                or `combine_with(diff)`, from squash.py, or your own.

        Returns:
            The hashes of the changes that replace the run.
        """
        changes = self._run_through(through)
        applied = active(changes, self._undo_target)
        run = Run(
            self._initial, changes, applied, self._step, self._order, self._encode
        )
        replacements = method(run)
        kept = {c.digest() for c in replacements}
        for change in changes:
            if change.digest() not in kept:
                self._retire(change.digest(), change.clock)
        self.merge(replacements)
        return [c.digest() for c in replacements]

    def keyframe(self, through: int | None = None) -> Keyframe[State]:
        """The state made by the changes up to a clock.

        Args:
            through: The keyframe's clock; this replica's latest if None.

        Returns:
            The keyframe, to `rebase` onto here or on another replica.
        """
        changes = self._run_through(through)
        state = replay(self._initial, active(changes, self._undo_target), self._step)
        return Keyframe(self._clock if through is None else through, state)

    def rebase(self, keyframe: Keyframe[State]) -> None:
        """Starts again from a keyframe, forgetting every change at or
        before its clock. Such changes that arrive later are ignored.

        The value doesn't change if the keyframe was made from the changes
        this replica holds (on any replica that held the same ones).

        Args:
            keyframe: The new start. It is copied.

        Raises:
            ValueError: If it is older than the current base.
        """
        if self._base is not None and keyframe.clock < self._base.clock:
            raise ValueError(
                f"keyframe at {keyframe.clock} is older than the base at "
                f"{self._base.clock}"
            )
        for change in self._run_through(keyframe.clock):
            self._retire(change.digest(), change.clock)
        # The base rules these out by clock now: no need to keep their hashes.
        self._retired = {
            digest: clock
            for digest, clock in self._retired.items()
            if clock > keyframe.clock
        }
        self._initial = copy.deepcopy(keyframe.state)
        self._base = Keyframe(keyframe.clock, copy.deepcopy(keyframe.state))
        self._clock = max(self._clock, keyframe.clock)

    @property
    def clock(self) -> int:
        """The latest clock this replica has seen: its next write is past
        it, and so is every change it writes from now on."""
        return self._clock

    @property
    def base(self) -> Keyframe[State] | None:
        """The keyframe this replica starts from, or None for the initial
        state it was made with."""
        return self._base

    def retired(self) -> set[Hash]:
        """Returns the hashes this replica dropped on purpose (squashed or
        covered) and still remembers. Sync never takes them again, nor any
        change at or before the base."""
        return set(self._retired)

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
