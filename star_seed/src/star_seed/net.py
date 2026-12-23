"""Sync: peers pull each other's changes, by cursor.

Each peer keeps its changes in the order they arrived (`Ledger.arrivals`).
Another peer asks for everything after a cursor and gets a batch:

    {"epoch": "<id of this run>", "clock": <latest clock held>,
     "changes": [<conflux change JSON>, ...], "next": <the new cursor>}

It merges the changes (the Ledger skips ones it holds) and keeps the
cursor for next time. Because arrivals include what a peer heard from
others, news travels on even between peers that can't reach each other.
A new epoch (the other peer restarted) starts the cursor again from 0.

The batch's clock also certifies: once we've taken everything a peer
held, every change it writes later has a later clock. So the lowest
clock of all our peers (and our own) is a point in history nothing can
be added before: the state there is final, and peers that agree on
history have the same digest there. See `certified_clock`.

The fetch is a function, so peers link the same way in one process (the
tests, `session.py`) and over HTTP (`fetch_over_http`).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Any

from conflux.change import change_from_json, change_to_json

from .ledger import Ledger

Batch = dict[str, Any]
Fetch = Callable[[int], Batch]
"""Asks a peer for its changes after a cursor.

Raises:
    OSError: If it can't be reached.
"""

BATCH_LIMIT = 2000
CERTIFY_EVERY = 40
"""Certified states are kept at clocks that are multiples of this, so
peers compare digests at the same points."""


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


def batch_since(ledger: Ledger, epoch: str, cursor: int) -> Batch:
    """The changes after `cursor` in arrival order (at most BATCH_LIMIT)."""
    changes = ledger.arrivals[cursor : cursor + BATCH_LIMIT]
    return {
        "epoch": epoch,
        "clock": ledger.latest_clock(),
        "changes": [change_to_json(c) for c in changes],
        "next": cursor + len(changes),
        "more": cursor + len(changes) < len(ledger.arrivals),
    }


def take_batch(ledger: Ledger, remote: Remote, batch: Batch) -> int:
    """Merges a batch; returns how many changes were new."""
    new = ledger.merge(change_from_json(c) for c in batch["changes"])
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
    taken = 0
    while True:
        try:
            batch = remote.fetch(remote.cursor)
        except OSError as error:
            remote.reachable = False
            raise SyncError(f"{remote.name}: {error}") from None
        remote.reachable = True
        if batch["epoch"] != remote.epoch:  # it restarted: from the start
            remote.epoch, remote.cursor = batch["epoch"], 0
            continue
        with lock:
            taken += take_batch(ledger, remote, batch)
        if not batch["more"]:
            return taken


def certified_clock(ledger: Ledger, remotes: list[Remote]) -> int:
    """The latest clock no change can still arrive before (see above).
    0 until every remote has been heard from in full."""
    clocks = [r.clock for r in remotes]
    if any(c is None for c in clocks):
        return 0
    return min([ledger.latest_clock(), *clocks])  # type: ignore[list-item]


def certified_point(clock: int) -> int:
    """The latest multiple of CERTIFY_EVERY at or before `clock`."""
    return clock - clock % CERTIFY_EVERY


# ===================================================================
# Over HTTP
# ===================================================================


def fetch_over_http(url: str, timeout: float = 2.0) -> Fetch:
    """A fetch that asks `url`/sync?since=<cursor>."""

    def fetch(cursor: int) -> Batch:
        try:
            with urllib.request.urlopen(
                f"{url}/sync?since={cursor}", timeout=timeout
            ) as response:
                return json.loads(response.read())
        except (urllib.error.URLError, ValueError) as error:
            raise SyncError(str(error)) from None

    return fetch
