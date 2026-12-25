"""Horizon: the clock history is final at, and the keyframe every replica
agrees to start again from.

A replica's Lamport clock only grows. Once we have taken every change a
replica held, any change it writes later has a later clock than its latest
one then. So with a known, fixed set of replicas, the lowest of those
latest clocks (ours among them) is a clock no change can still arrive at
or before: history up to it is final. That is our horizon.

Final isn't yet forgettable. Another replica may not hold everything before
our horizon yet, and may still need it from us. So each replica advertises
the keyframes it has made below its own horizon, as marks: the keyframe's
clock and a digest of its state. The latest clock that every replica has
marked, all with the same digest, is agreed:

    - every replica holds the whole history up to it (it is below each
      one's horizon), so nobody needs those changes from anyone again;
    - every replica made the same state there, so each can forget that
      history on its own, whenever it learns of the agreement.

There is no extra round of messages and no coordinator: the marks ride on
the sync replicas already do. A replica that is down or cut off stops
every horizon that includes it, so nothing is forgotten without it.

Digests that differ at one clock mean the replicas diverged (different
rules, or a bug). That clock is never agreed; `diverged_clocks` names it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from fancy_types.hashing import Hash

Marks = Mapping[int, Hash]
"""A replica's keyframes: clock -> digest of the state there."""


def horizon_of(latest: int, heard: Iterable[int | None]) -> int:
    """The clock history is final at, as one replica knows it.

    Args:
        latest: This replica's own latest clock.
        heard: For each other replica, its latest clock when we last took
            everything it held, or None if we never have.

    Returns:
        The lowest of them, or 0 while some replica hasn't been heard from
        in full.
    """
    clocks = list(heard)
    if any(clock is None for clock in clocks):
        return 0
    return min([latest, *clocks])  # type: ignore[list-item]


def snap_to(clock: int, every: int) -> int:
    """The latest multiple of `every` at or before `clock`, so replicas
    make keyframes at the same clocks.

    Raises:
        ValueError: If `every` isn't positive.
    """
    if every <= 0:
        raise ValueError(f"every must be positive, got {every}")
    return clock - clock % every


def agreed_clock(own: Marks, others: Iterable[Marks]) -> int | None:
    """The latest clock every replica marked with the same digest.

    Args:
        own: This replica's marks.
        others: Every other replica's marks, as last advertised.

    Returns:
        The clock, or None if there is none yet.
    """
    marks = [own, *others]
    shared = set(own).intersection(*marks[1:])
    agreed = [clock for clock in shared if len({m[clock] for m in marks}) == 1]
    return max(agreed, default=None)


def diverged_clocks(own: Marks, others: Iterable[Marks]) -> list[int]:
    """The clocks where some replica's digest differs from ours, in order."""
    others = list(others)
    return sorted(
        clock
        for clock, digest in own.items()
        if any(clock in m and m[clock] != digest for m in others)
    )
