"""Versioned: a replica's log of changes over any state, with pluggable
encoding, application, and ordering of edits. Replicas exchange the changes
the other is missing, and converge once they hold the same ones.

The log itself is the Rust core's, and public as `log` (`_core.Log`, or
`_core.ValueLog` for a Value): it keeps the changes in apply order and the
current state cached with checkpoints, so a write that sorts last costs
one `apply`, and a change that arrives late replays only from the
checkpoint before it. at_rest.py saves and loads it.

History can be made smaller (see squash.py): `squash_changes` replaces the changes
up to a clock with fewer that reach the same state, and `rebase_onto` starts
again from a keyframe, forgetting everything before it. Hashes a replica
dropped on purpose are retired: sync never asks for them again.

A step that is costly or has effects (running a command) can be
remembered: pass a `Memo`, and each (state, change) is stepped once."""

from __future__ import annotations

import copy
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass, field
from typing import Any, Generic

from fancy_types import _core
from fancy_types.change import Change, Edit, Hash, OrderKey, State, Step, clock_order
from fancy_types.squash import Keyframe, Run, SquashMethod, drop_redundant

# region: remembering steps


@dataclass
class Memo(Generic[State]):
    """Step results, remembered by (key of the state before, change hash).

    Attributes:
        key: Maps a state to a hashable key. States with equal keys must be
            equal.
        results: (state key, change hash) -> the state after. Save it, and
            pass it back to start where you left off.
    """

    key: Callable[[State], Hashable]
    results: dict[tuple[Hashable, Hash], State] = field(default_factory=dict)

    def remember_result(self, before: State, change: Hash, after: State) -> None:
        """Records the state a change leaves when it was already carried
        out (a command that ran), so replay won't carry it out again."""
        self.results[(self.key(before), change)] = copy.deepcopy(after)


def memoized(step: Step, memo: Memo) -> Step:
    """A step that runs once per (state key, change), and reuses the
    result after."""

    def remembered(state: State, change: Change) -> State:
        slot = (memo.key(state), change.hash())
        if slot not in memo.results:
            memo.results[slot] = step(state, change)
        return copy.deepcopy(memo.results[slot])

    return remembered


# endregion

# region: Versioned


class Versioned(Generic[State, Edit]):
    """A replica's log of changes over a state.

    Replicas that start from the same initial state, and use the same
    `encode`, `decode`, `apply`, and `order`, converge once they hold the
    same changes.

    Args:
        initial: The state before any change.
        encode: Turns an edit into payload bytes.
        decode: Turns payload bytes back into an edit.
        apply: Returns the state after one edit. It may change the state it
            is given: the log copies states it keeps.
        order: A sort key that decides the order changes apply in. Defaults
            to `clock_order`. Ties are broken by hash. Keep the clock first
            if later writes should win over the changes their replica saw.
        undoes: Names the change an edit undoes, or None for an ordinary
            edit. With it, the value skips undone changes and undos.
        memo: Where step results are remembered, if anywhere.

    Attributes:
        log: The core log: the changes and the cached state.
        memo: The memo it was given.

    Example:
        >>> notes = Versioned(
        ...     [],
        ...     encode=str.encode,
        ...     decode=bytes.decode,
        ...     apply=lambda state, edit: [*state, edit],
        ... )
        >>> _ = notes.write_edit("hello", replica="a")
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
        memo: Memo | None = None,
    ):
        self._encode = encode
        self._decode = decode
        self._apply = apply
        self._order = order
        self._undoes = undoes
        self.memo = memo
        self._step: Step = (
            self._apply_change if memo is None else memoized(self._apply_change, memo)
        )
        self.log = self._make_log(initial)

    def _make_log(self, initial: State) -> Any:
        """The core log that holds the changes and the current state. A
        subclass with native rules (see `Value`) makes its own."""
        return _core.Log(
            initial,
            self._step,
            copy.deepcopy,
            key=None if self._order is clock_order else self._order,
            undoes=None if self._undoes is None else self._undo_target,
        )

    def _undo_target(self, change: Change) -> Hash | None:
        return self._undoes(self._decode(change.payload))

    def _apply_change(self, state: State, change: Change) -> State:
        if self._undoes is not None and self._undo_target(change) is not None:
            return state  # undos act by cancelling, never by applying
        return self._apply(state, self._decode(change.payload))

    # region: writing

    def write_edit(self, edit: Edit, *, replica: str) -> Hash:
        """Records an edit as a new change, and returns its hash."""
        return self.log.write_change(replica, self._encode(edit)).hash()

    def merge_changes(self, changes: Iterable[Change]) -> None:
        """Adds changes from another replica. Changes already held are no-ops."""
        self.log.merge_changes(changes)

    # endregion

    # region: reading

    @property
    def value(self) -> State:
        """The current state: the initial state with every applied change.
        A fresh copy, so changing it can't change this replica."""
        return copy.deepcopy(self.log.current_state())

    def changes(self) -> list[Change]:
        """Every change held, in apply order, undone or not."""
        return self.log.changes()

    def applied_changes(self) -> list[Change]:
        """The changes the value applies: all but undos and the changes
        they undo, in apply order."""
        return self.log.applied_changes()

    def undone_hashes(self) -> set[Hash]:
        """The hashes of changes an undo cancels, undos among them."""
        return self.log.undone_hashes()

    def trace_changes(self) -> list[tuple[Change, State, State]]:
        """Each applied change with the states before and after it."""
        state, steps = copy.deepcopy(self.log.initial), []
        for change in self.applied_changes():
            # A step may change the state it's given: keep `state` as it was.
            after = self._step(copy.deepcopy(state), change)
            steps.append((change, state, after))
            state = after
        return steps

    def hashes(self) -> set[Hash]:
        """The hashes of every change this replica holds."""
        return self.log.hashes()

    def missing_hashes(self, offered: Iterable[Hash]) -> set[Hash]:
        """The offered hashes this replica doesn't hold (nor retired)."""
        return self.log.missing_hashes(offered)

    def get_changes(self, hashes: Iterable[Hash]) -> list[Change]:
        """The changes for the given hashes.

        Raises:
            KeyError: If a hash is unknown.
        """
        return self.log.get_changes(hashes)

    @property
    def clock(self) -> int:
        """The latest clock this replica has seen: its next write is past
        it, and so is every change it writes from now on."""
        return self.log.clock

    @property
    def base(self) -> Keyframe[State] | None:
        """The keyframe this replica starts from, or None for the initial
        state it was made with."""
        clock = self.log.base
        return None if clock is None else Keyframe(clock, self.log.initial)

    def retired(self) -> set[Hash]:
        """The hashes this replica dropped on purpose (squashed or
        covered) and still remembers. Sync never takes them again, nor any
        change at or before the base."""
        return self.log.retired()

    # endregion

    # region: minimal changes

    def required_changes(self, offered: Iterable[Change]) -> list[Change]:
        """The offered changes this replica needs to reach the state it
        would have with all of them, in apply order (see `change.find_required`).
        Ones already held are ignored."""
        return self.log.find_required(list(offered))

    def minimal_changes(self) -> list[Change]:
        """An irredundant subset of this replica's changes, in apply order,
        that replays from the initial state to the current one."""
        return self.log.find_required(self.log.changes(), held=[])

    # endregion

    # region: making history smaller

    def squash_changes(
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
        changes = self.log.changes_through(through)
        run = Run(
            self.log.initial,
            changes,
            self.log.applied_changes_through(through),
            self._step,
            self._order,
            self._encode,
            lambda offered: self.log.find_required(offered, held=[]),
            lambda: self.log.state_through(through),
        )
        replacements = method(run)
        self.log.replace_run(changes, replacements)
        return [c.hash() for c in replacements]

    def make_keyframe(self, through: int | None = None) -> Keyframe[State]:
        """The state made by the changes up to a clock (this replica's
        latest if None), to `rebase_onto` here or on another replica."""
        state = self.log.state_through(through)
        return Keyframe(self.clock if through is None else through, state)

    def rebase_onto(self, keyframe: Keyframe[State]) -> None:
        """Starts again from a keyframe, forgetting every change at or
        before its clock. Such changes that arrive later are ignored.

        The value doesn't change if the keyframe was made from the changes
        this replica holds (on any replica that held the same ones).

        Raises:
            ValueError: If it is older than the current base.
        """
        self.log.rebase_onto(keyframe.clock, keyframe.state)

    # endregion

    # region: syncing

    def _offered_by(self, other: Versioned[State, Edit]) -> list[Change]:
        """What another replica holds that this one lacks, with the clock
        moved past it: a later write here must come after everything this
        replica has seen, kept or not."""
        offered = self.log.lacking_changes_from(other.log)
        self.log.see_changes(offered)
        return offered

    def pull_changes(self, other: Versioned[State, Edit]) -> None:
        """Takes every change this replica is missing from another."""
        self.merge_changes(self._offered_by(other))

    def pull_required_changes(self, other: Versioned[State, Edit]) -> None:
        """Takes only the missing changes that change the final state."""
        self.merge_changes(self.required_changes(self._offered_by(other)))

    def sync_changes(self, other: Versioned[State, Edit]) -> None:
        """Leaves this replica and another holding every change either
        holds."""
        self.pull_changes(other)
        other.pull_changes(self)

    def sync_required_changes(self, other: Versioned[State, Edit]) -> None:
        """Leaves this replica and another in the same state, taking only
        the changes each needs: their hashes may differ. Each pull leaves
        the puller missing nothing it needs, so this stops after at most
        one round each way."""
        self.pull_required_changes(other)
        lacking = other.log.lacking_changes_from(self.log)
        if lacking and other.log.current_state() != self.log.current_state():
            other.sync_required_changes(self)

    # endregion


# endregion
