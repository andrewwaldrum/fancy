"""Sync: peers pull each other's changes, by cursor.

Each peer keeps its changes in the order they arrived (`Ledger.arrivals`).
Another peer asks for everything after a cursor and gets a batch:

    {"epoch": "<id of this run>", "clock": <latest clock held>,
     "changes": [<a change as a line (codec.py)>, ...], "next": <the new cursor>,
     "more": <whether there are more>, "marks": [[clock, digest], ...],
     "base": {"clock": ..., "state": ...}   (only for a cursor before
                                             what's still held)}

It merges the changes (the Ledger skips ones it holds) and keeps the
cursor for next time. Because arrivals include what a peer heard from
others, news travels on even between peers that can't reach each other.
A new epoch (the other peer restarted) starts the cursor again from 0.

The batch's clock also certifies: once we've taken everything a peer
held, every change it writes later has a later clock. So the lowest
clock of all our peers (and our own) is a point in history nothing can
be added before: the state there is final, and peers that agree on
history have the same digest there. See `certified_clock`.

Keyframes (fancy_types' horizon.py has the reasoning). Below its certified
clock a peer marks a keyframe every KEYFRAME_EVERY clocks: the state
there, and its digest. Marks ride on every batch. The latest clock that
every peer has marked with the same digest is agreed: each peer holds all
of history up to it, so each forgets that history (`keep_keyframes`) and
starts from the keyframe. A peer whose cursor is from before that (it
restarted with nothing, or is new) gets the keyframe in the batch, and
starts from it too. A peer that has marked that keyframe itself (it
says which clocks it has marked when it asks) gets only its clock and
digest, {"clock": ..., "digest": ...}, and starts from its own mark: an
idle peer's newest arrivals may all be from before an agreement, so a
busy puller's cursor can be behind it though it holds all of it. A
peer that's down or cut off holds every horizon,
and so every agreement, back: nothing is forgotten without it.

The fetch is a function, so peers link the same way in one process (the
tests, `session.py`) and over HTTP (`fetch_over_http`).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from typing import Any

from fancy_types.hashing import Hash
from fancy_types.horizon import agreed_clock, diverged_clocks, horizon_of, snap_to
from fancy_types.squash import Keyframe

from .codec import change_line, change_of_line
from .ledger import Ledger

Batch = dict[str, Any]
Marked = tuple[int, ...]
"""The clocks a puller has marked keyframes at."""
Fetch = Callable[[int, Marked], Batch]
"""Asks a peer for its changes after a cursor, saying what it marked.

Raises:
    OSError: If it can't be reached.
"""

BATCH_LIMIT = 2000
CERTIFY_EVERY = 40
"""Certified states are kept at clocks that are multiples of this, so
peers compare digests at the same points."""
KEYFRAME_EVERY = 400
"""Keyframes are marked at clocks that are multiples of this (about every
15 seconds of play)."""


class SyncError(OSError):
    """A peer couldn't be reached, or answered nonsense."""


@dataclass
class Remote:
    """Another peer, as one peer knows it."""

    name: str
    fetch: Fetch
    epoch: str = ""
    cursor: int = 0
    clock: int | None = None
    """Its latest clock when we last took everything it held."""
    reachable: bool = False
    marks: dict[int, Hash] = field(default_factory=dict)
    """Its keyframes, as it last advertised them."""


def batch_since(ledger: Ledger, epoch: str, cursor: int, marked: Marked = ()) -> Batch:
    """The changes after `cursor` in arrival order (at most BATCH_LIMIT),
    with this ledger's marks, and its base if `cursor` is before it: as a
    digest if the puller `marked` it too, else whole."""
    start = max(cursor, ledger.arrivals_start)
    changes = ledger.arrivals_from(start, BATCH_LIMIT)
    batch = {
        "epoch": epoch,
        "clock": ledger.latest_clock(),
        "changes": [change_line(c) for c in changes],
        "next": start + len(changes),
        "more": start + len(changes) < ledger.arrival_count(),
        "marks": sorted([clock, digest] for clock, digest in ledger.marks.items()),
    }
    base = ledger.base
    if cursor < ledger.arrivals_start and base is not None:
        if base.clock in marked:
            batch["base"] = {"clock": base.clock, "digest": ledger.base_digest()}
        else:
            batch["base"] = {"clock": base.clock, "state": base.state}
    return batch


def marked_of(ledger: Ledger) -> Marked:
    return tuple(sorted(ledger.marks))


def is_base_usable(ledger: Ledger, base: dict) -> bool:
    """Whether a batch's base can be started from: whole, or the digest
    of a keyframe marked here."""
    return "state" in base or ledger.marks.get(base["clock"]) == base.get("digest")


def take_batch(ledger: Ledger, remote: Remote, batch: Batch) -> int:
    """Merges a batch, starting from its base first if that's newer than
    ours; returns how many changes were new."""
    base = batch.get("base")
    if base is not None and base["clock"] > ledger.base_clock:
        if "state" in base:
            ledger.rebase(Keyframe(base["clock"], base["state"]))
        else:
            ledger.rebase_to_mark(base["clock"])
    remote.marks = {clock: digest for clock, digest in batch.get("marks", [])}
    new = ledger.merge(change_of_line(line) for line in batch["changes"])
    remote.cursor = batch["next"]
    if not batch["more"]:
        remote.clock = batch["clock"]
    return new


def pull_from(
    ledger: Ledger, remote: Remote, lock: AbstractContextManager = nullcontext()
) -> int:
    """Everything the remote holds that we don't; returns how many. The
    ledger is touched only while holding `lock` (not while fetching).

    Raises:
        SyncError: If it can't be reached.
    """
    taken, marked = 0, marked_of(ledger)
    while True:
        try:
            batch = remote.fetch(remote.cursor, marked)
        except OSError as error:
            remote.reachable = False
            raise SyncError(f"{remote.name}: {error}") from None
        remote.reachable = True
        if batch["epoch"] != remote.epoch:  # it restarted: from the start
            remote.epoch, remote.cursor = batch["epoch"], 0
            continue
        base = batch.get("base")
        if base is not None and not is_base_usable(ledger, base):
            marked = ()  # our mark differs from theirs: ask for it whole
            continue
        with lock:
            taken += take_batch(ledger, remote, batch)
        if not batch["more"]:
            return taken


def certified_clock(ledger: Ledger, remotes: list[Remote]) -> int:
    """The latest clock no change can still arrive before (see above).
    0 until every remote has been heard from in full."""
    return horizon_of(ledger.latest_clock(), [r.clock for r in remotes])


def certified_point(clock: int) -> int:
    """The latest multiple of CERTIFY_EVERY at or before `clock`."""
    return snap_to(clock, CERTIFY_EVERY)


def keep_keyframes(ledger: Ledger, remotes: list[Remote]) -> bool:
    """Marks a keyframe below the certified clock, and rebases onto the
    one every peer agrees on, if that's newer. Returns whether it rebased
    (so the store can forget too)."""
    point = snap_to(certified_clock(ledger, remotes), KEYFRAME_EVERY)
    if point > ledger.base_clock and point not in ledger.marks:
        ledger.mark_keyframe(point)
    agreed = agreed_clock(ledger.marks, [r.marks for r in remotes])
    if agreed is None or agreed <= ledger.base_clock:
        return False
    ledger.rebase_to_mark(agreed)
    return True


def diverged_from(ledger: Ledger, remotes: list[Remote]) -> list[int]:
    """Clocks where some peer's keyframe digest differs from ours."""
    return diverged_clocks(ledger.marks, [r.marks for r in remotes])


# ===================================================================
# Over HTTP
# ===================================================================


def fetch_over_http(url: str, timeout: float = 2.0) -> Fetch:
    """A fetch that asks `url`/sync?since=<cursor>."""

    def fetch(cursor: int, marked: Marked) -> Batch:
        query = f"since={cursor}&marked={','.join(map(str, marked))}"
        try:
            with urllib.request.urlopen(
                f"{url}/sync?{query}", timeout=timeout
            ) as response:
                return json.loads(response.read())
        except (urllib.error.URLError, ValueError) as error:
            raise SyncError(str(error)) from None

    return fetch
