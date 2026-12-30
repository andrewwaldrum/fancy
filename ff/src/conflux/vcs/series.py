"""Series of changes: the last commits that add changes, saved to a file
and replayed into another repository or branch.

A series is a list of commits, oldest first, each with the changes it adds,
plus every change those edits build on: an edit inserts after or deletes
lines that earlier changes wrote (see files.py), so it means nothing
without them. Saving the builders too makes a file replay anywhere.

Replaying a commit adds its changes, and any builders the repository
lacks, to HEAD's history as a new commit. Histories are merged by union,
so a replay never conflicts. A commit whose changes HEAD already has is
skipped, so replaying the same file twice changes nothing.

The file is JSON:

    {"format": "cit-changes", "version": 1, "from": REV,
     "commits": [{"id", "author", "time", "message", "changes": [ID...]}],
     "changes": {ID: {"clock", "replica", "payload"}}}
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from fancy_data_store.files import (
    ID_LENGTH,
    LineId,
    UnknownLine,
    decode_edit,
    line_change,
)
from fancy_data_store.objects import (
    Commit,
    Id,
    load_instance,
    save_change,
    save_commit,
    subject_of,
)
from fancy_types.change import Change, OrderKey, ordered
from fancy_types.hashing import short_of

from fancy_data_store import history as hist

from .commands import files_of, require_clean, switch_files
from .repo import (
    Repo,
    RepoError,
    advance_head,
    head_commit,
    order_of,
    require_work_tree,
    resolve,
)

FORMAT = "cit-changes"
VERSION = 1


@dataclass(frozen=True)
class Entry:
    """One commit of a series.

    Attributes:
        commit: Its id where the series was saved.
        author: Who made it.
        time: When, in seconds since the epoch.
        message: Its message.
        changes: The changes it adds, in apply order.
    """

    commit: Id
    author: str
    time: int
    message: str
    changes: tuple[Id, ...]

    @property
    def subject(self) -> str:
        return subject_of(self.message)


@dataclass(frozen=True)
class Series:
    """Commits, oldest first, and the changes they need.

    Attributes:
        entries: The commits.
        changes: Their changes and every change those build on, by id.
        source: The revision it was taken from.
    """

    entries: tuple[Entry, ...]
    changes: Mapping[Id, Change] = field(default_factory=dict)
    source: str = ""

    @property
    def builders(self) -> set[Id]:
        """The changes the entries build on but don't add."""
        own = {cid for e in self.entries for cid in e.changes}
        return set(self.changes) - own


@dataclass(frozen=True)
class Replayed:
    """What replaying one entry did.

    Attributes:
        entry: The entry.
        commit: The new commit, or None if HEAD already had its changes.
        builders: How many changes it brought in that it builds on.
    """

    entry: Entry
    commit: Id | None
    builders: int = 0


# ===================================================================
# Which changes an edit builds on
# ===================================================================


def file_ops(change: Change) -> Iterable[list]:
    for ops in decode_edit(change.payload)["files"].values():
        yield from ops


def lines_used(change: Change) -> set[LineId]:
    """The lines a change deletes or inserts after: lines it needs."""
    used: set[LineId] = set()
    for name, *args in file_ops(change):
        if name == "delete":
            used.update(args[0])
        elif name == "insert" and args[0] is not None:
            used.add(args[0])
    return used


def lines_given(change: Change) -> set[LineId]:
    """Line ids a change writes explicitly (squashes keep ids this way)."""
    return {
        line
        for name, *args in file_ops(change)
        if name == "insert" and len(args) == 3
        for line in args[2]
    }


def writers(changes: Mapping[Id, Change]) -> dict[LineId | str, set[Id]]:
    """Who writes each line: by hash prefix (a line's id starts with the
    change that inserted it), and by explicit id."""
    found: dict[str, set[Id]] = {short_of(cid, ID_LENGTH): {cid} for cid in changes}
    for cid, change in changes.items():
        for line in lines_given(change):
            found.setdefault(line, set()).add(cid)
    return found


def builders_of(wanted: Iterable[Id], changes: Mapping[Id, Change]) -> dict[Id, Change]:
    """Every change in `changes` that the `wanted` ones build on, however
    indirectly (not counting the wanted ones)."""
    who = writers(changes)
    wanted = list(wanted)
    seen, todo = set(wanted), list(wanted)
    while todo:
        for line in lines_used(changes[todo.pop()]):
            for cid in who.get(line, set()) | who.get(line_change(line), set()):
                if cid not in seen:
                    seen.add(cid)
                    todo.append(cid)
    return {cid: changes[cid] for cid in seen.difference(wanted)}


# ===================================================================
# Taking a series
# ===================================================================


def last_commits(repo: Repo, rev: str, count: int) -> list[tuple[Id, Commit]]:
    """The last `count` commits before `rev` that add changes (merges add
    none), oldest first."""
    found = [
        (oid, c)
        for oid, c in hist.log_order(repo.objects, resolve(repo, rev))
        if c.changes
    ]
    return list(reversed(found[: max(count, 0)]))


def entry_of(oid: Id, commit: Commit) -> Entry:
    return Entry(oid, commit.author, commit.time, commit.message, commit.changes)


def take(repo: Repo, rev: str = "HEAD", count: int = 1) -> Series:
    """The last `count` commits before `rev` as a series."""
    entries = tuple(entry_of(oid, c) for oid, c in last_commits(repo, rev, count))
    history = hist.load_changes(
        repo.objects, hist.change_ids(repo.objects, resolve(repo, rev))
    )
    own = [cid for e in entries for cid in e.changes]
    changes = {cid: history[cid] for cid in own} | builders_of(own, history)
    return Series(entries, changes, rev)


# ===================================================================
# The file
# ===================================================================


def to_json(series: Series) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "version": VERSION,
        "from": series.source,
        "commits": [
            {
                "id": e.commit,
                "author": e.author,
                "time": e.time,
                "message": e.message,
                "changes": list(e.changes),
            }
            for e in series.entries
        ],
        "changes": {
            cid: {"clock": c.clock, "replica": c.replica, "payload": c.payload.decode()}
            for cid, c in sorted(series.changes.items())
        },
    }


def dumps(series: Series) -> str:
    return json.dumps(to_json(series), indent=1, ensure_ascii=False) + "\n"


def change_from(cid: Id, data: Mapping[str, Any]) -> Change:
    change = Change(data["clock"], data["replica"], data["payload"].encode())
    if change.hash() != cid:
        raise ValueError(f"change {short_of(cid)} doesn't match its id")
    return change


def from_json(data: Mapping[str, Any]) -> Series:
    """Reads a series, checking every change against its id.

    Raises:
        ValueError: If it isn't a series this version reads, or is damaged.
    """
    if data.get("format") != FORMAT:
        raise ValueError("not a cit changes file")
    if data.get("version") != VERSION:
        raise ValueError(f"version {data.get('version')} isn't one cit reads")
    try:
        changes = {cid: change_from(cid, c) for cid, c in data["changes"].items()}
        entries = tuple(
            Entry(c["id"], c["author"], c["time"], c["message"], tuple(c["changes"]))
            for c in data["commits"]
        )
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"damaged: missing {error}") from None
    missing = [cid for e in entries for cid in e.changes if cid not in changes]
    if missing:
        raise ValueError(f"damaged: change {short_of(missing[0])} isn't in the file")
    return Series(entries, changes, data.get("from", ""))


def loads(text: str) -> Series:
    """Raises: ValueError, as `from_json`, or if it isn't JSON."""
    return from_json(json.loads(text))


# ===================================================================
# Replaying
# ===================================================================


def new_changes(entry: Entry, series: Series, held: set[Id]) -> list[Id]:
    """The entry's changes and their builders that `held` lacks."""
    own = [cid for cid in entry.changes if cid not in held]
    if not own:
        return []
    needed = builders_of(own, series.changes)
    return [cid for cid in needed if cid not in held] + own


def in_order(
    ids: Iterable[Id], changes: Mapping[Id, Change], order: OrderKey
) -> tuple[Id, ...]:
    """Change ids in apply order (a change's id is its hash)."""
    return tuple(c.hash() for c in ordered({i: changes[i] for i in ids}, order))


def replay_entry(repo: Repo, entry: Entry, series: Series) -> Replayed:
    """Adds one entry to HEAD as a new commit (its author, time, message).

    Raises:
        RepoError: If its edits need a line neither the repository nor the
            file has.
    """
    objects, order, head = repo.objects, order_of(repo), head_commit(repo)
    held = hist.change_ids(objects, head)
    adding = new_changes(entry, series, held)
    if not adding:
        return Replayed(entry, None)
    changes = hist.load_changes(objects, held) | {c: series.changes[c] for c in adding}
    try:
        tree = hist.build(changes, order)
    except UnknownLine as error:
        raise RepoError(
            f"can't replay {short_of(entry.commit, 8)} {entry.subject!r}: it edits line "
            f"{error.args[0]}, which neither this repository nor the file has"
        ) from None
    for cid in adding:
        save_change(objects, series.changes[cid])
    record = Commit(
        instance=hist.save_tree(objects, tree),
        parents=(head,) if head else (),
        changes=in_order(adding, series.changes, order),
        author=entry.author,
        time=entry.time,
        message=entry.message,
    )
    oid = save_commit(objects, record)
    switch_files(repo, files_of(repo, head), load_instance(objects, record.instance))
    advance_head(repo, oid)
    return Replayed(entry, oid, len(adding) - len(set(adding) & set(entry.changes)))


def replay(repo: Repo, series: Series) -> list[Replayed]:
    """Replays a series onto HEAD, one new commit per entry HEAD lacks.

    Raises:
        RepoError: If there are uncommitted changes, or an entry can't be
            replayed (the entries before it stay replayed).
    """
    require_work_tree(repo)
    require_clean(repo, "replay")
    return [replay_entry(repo, entry, series) for entry in series.entries]
