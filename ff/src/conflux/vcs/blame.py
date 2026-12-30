"""Blame: the change, the commit, and the original author of each line.

A line's id starts with the hash of the change that wrote it (see
files.py), so blame needs no line-by-line history walk: replay the history
to the tree, and each live line names its change. The commit is the one
that brought that change into the history.

A squash (see squash.py) may keep the ids of the lines it carries, which
name changes that are no longer in the squashed history. The squash change
records those originals, so a line still blames its first author, through
the squash commit that now holds it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fancy_data_store.files import (
    ID_LENGTH,
    decode_edit,
    line_change,
    live_lines,
    touched,
)
from fancy_data_store.history import build, change_ids, load_changes, walk
from fancy_data_store.objects import Commit, Id
from fancy_types.change import Change, OrderKey, ordered
from fancy_types.hashing import short_of


class NotInRevision(LookupError):
    """The path isn't a file in that revision."""


@dataclass(frozen=True)
class Origin:
    """Who first wrote a change.

    Attributes:
        change: The change's id.
        commit: The commit that first held it.
        author: That commit's author.
        time: That commit's time.
        message: The first line of that commit's message.
    """

    change: Id
    commit: Id
    author: str
    time: int
    message: str


@dataclass(frozen=True)
class BlameLine:
    """One line of a file and where it came from.

    Attributes:
        number: The line number, from 1 (0 for a binary file).
        text: The line, without its ending.
        line: The line's id.
        change: The change in this history that brings the line.
        commit: The commit that brings that change.
        origin: Who first wrote the line. It differs from `change` when a
            squash carries the line.
    """

    number: int
    text: str
    line: str
    change: Id
    commit: Id
    origin: Origin


Holders = dict[Id, tuple[Id, Commit]]
"""Change id -> the commit holding it, and that commit."""


def holders(objects: Path, tip: Id) -> Holders:
    """Maps each change in a commit's history to the commit that holds it."""
    return {cid: (oid, c) for oid, c in walk(objects, [tip]) for cid in c.changes}


def subject(commit: Commit) -> str:
    return commit.subject


def own_origin(change: Id, held: Holders) -> Origin:
    oid, commit = held[change]
    return Origin(change, oid, commit.author, commit.time, subject(commit))


def squash_info(change: Change) -> Mapping[str, Any]:
    """What a squash change records about itself; empty for other changes."""
    return decode_edit(change.payload).get("squash", {})


def carried_origins(change: Change) -> list[Origin]:
    """The original changes a squash change carries."""
    return [Origin(**o) for o in squash_info(change).get("origins", [])]


def origins_by_prefix(
    changes: Mapping[Id, Change], held: Holders
) -> dict[str, tuple[Id, Origin]]:
    """Maps line-id prefixes to (the change in history, the origin).

    Changes in the history come first; originals carried by squashes fill
    in prefixes the history no longer holds.
    """
    found = {short_of(cid, ID_LENGTH): (cid, own_origin(cid, held)) for cid in changes}
    for cid, change in changes.items():
        for origin in carried_origins(change):
            found.setdefault(short_of(origin.change, ID_LENGTH), (cid, origin))
    return found


def last_change_to(path: str, changes: Mapping[Id, Change], order: OrderKey) -> Id:
    return [c.hash() for c in ordered(changes, order) if path in touched(c)][-1]


def blame(objects: Path, tip: Id, path: str, order: OrderKey) -> list[BlameLine]:
    """Blames each line of a file in a commit.

    A binary file is blamed whole, on the last change that touched it.

    Raises:
        NotInRevision: If the file doesn't exist there.
    """
    changes = load_changes(objects, change_ids(objects, tip))
    state = build(changes, order).get(path)
    if state is None or not state.exists:
        raise NotInRevision(path)
    held = holders(objects, tip)
    if state.data is not None:
        cid = last_change_to(path, changes, order)
        return [BlameLine(0, "(binary)", "", cid, held[cid][0], own_origin(cid, held))]
    by_prefix = origins_by_prefix(changes, held)
    blamed = []
    for number, line in enumerate(live_lines(state), 1):
        cid, origin = by_prefix[line_change(line.id)]
        text = line.text.rstrip("\r\n")
        blamed.append(BlameLine(number, text, line.id, cid, held[cid][0], origin))
    return blamed
