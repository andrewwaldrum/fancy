"""Squash: one change that does what a run of commits did.

Squashing the commits after `base` up to `head` makes one change that
turns base's tree into a tree with head's files, and one commit holding it
whose parent is base. The new commit has head's instance: the same files,
reached by a different history.

Two strategies build the change:

    diff    The change from a diff: the ops that turn base's files into
            head's, found by matching text (like `commit`). It's a patch,
            but addressed by line identity instead of by line numbers.
            Every surviving line the run wrote gets a new id, so blame puts
            it on the squash, and merging with a history that still holds
            the original commits duplicates those lines, much as with git.

    blame   The sum of blames. Head's blame splits each file's lines into
            lines from base and lines the run wrote. The change re-inserts
            the run's surviving lines under their original ids, each run of
            them anchored to the base line (live or deleted) it follows, and
            deletes every line the run deleted. Blame still finds the
            original authors. Inserting a line that already exists changes
            nothing (see files.py), so merging with a history that still
            holds the original commits gives the same files as the
            original history, with nothing duplicated.

Binary files, and files the run removed, are carried by their diff either
way. Both strategies are checked: replaying base's history plus the new
change must rebuild head's files exactly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, get_args

from fancy_data_store.files import (
    ABSENT,
    Edit,
    FileOps,
    FileState,
    Line,
    LineId,
    Tree,
    content,
    encode_edit,
    file_ops,
    render,
    touched,
)
from fancy_data_store.history import (
    build,
    change_ids,
    load_changes,
    next_clock,
    save_tree,
)
from fancy_data_store.objects import Commit, Id
from fancy_types.change import Change, OrderKey, ordered

from .blame import carried_origins, holders, own_origin

Strategy = Literal["blame", "diff"]
STRATEGIES: tuple[str, ...] = get_args(Strategy)


class SquashError(ValueError):
    """A squash can't be made, or didn't rebuild the files."""


# ===================================================================
# Building the change
# ===================================================================


def diff_ops(before: FileState, after: FileState) -> FileOps:
    """The ops a diff finds from one file state to another."""
    return file_ops(before, content(after) if after.exists else None)


Run = tuple[LineId | None, list[Line]]
"""Lines to insert as a chain, and the base line they follow."""


def runs(lines: Iterable[Line], base_ids: set[LineId]) -> list[Run]:
    """Groups the live lines that aren't base lines into runs, each after
    the nearest base line before it (None: the start of the file).

    Lines between runs that the run also deleted are dropped, so two runs
    are always separated by a base line.
    """
    found: list[Run] = []
    anchor, current = None, []
    for line in lines:
        if line.id in base_ids:
            if current:
                found.append((anchor, current))
            anchor, current = line.id, []
        elif line.alive:
            current.append(line)
    if current:
        found.append((anchor, current))
    return found


def blame_ops(before: FileState, after: FileState) -> FileOps | None:
    """The ops that carry a file's run lines under their own ids, or None
    if the file can't be carried that way (binary, or removed)."""
    if before.data is not None or after.data is not None or not after.exists:
        return None
    base_ids = {line.id for line in before.lines}
    base_dead = {line.id for line in before.lines if not line.alive}
    killed = [l.id for l in after.lines if not l.alive and l.id not in base_dead]
    ops: FileOps = [] if before.exists else [["create"]]
    ops += [["delete", killed]] if killed else []
    ops += [
        ["insert", anchor, [l.text for l in lines], [l.id for l in lines]]
        for anchor, lines in runs(after.lines, base_ids)
    ]
    return ops


def file_edit(strategy: Strategy, before: FileState, after: FileState) -> FileOps:
    if strategy == "blame":
        ops = blame_ops(before, after)
        if ops is not None:
            return ops
    return diff_ops(before, after)


def squash_edit(
    strategy: Strategy, base: Tree, head: Tree, paths: Iterable[str]
) -> Edit:
    """The edit that turns `base` into head's files."""
    edits = {
        path: ops
        for path in sorted(paths)
        if (ops := file_edit(strategy, base.get(path, ABSENT), head.get(path, ABSENT)))
    }
    return {"files": edits}


def origins(run: Mapping[Id, Change], held, order: OrderKey) -> list[dict]:
    """The run's changes, and any originals they carry, as recorded in a
    squash change for blame."""
    found: dict[Id, dict] = {}
    for change in ordered(run, order):
        for origin in [*carried_origins(change), own_origin(change.hash(), held)]:
            found.setdefault(origin.change, asdict(origin))
    return list(found.values())


# ===================================================================
# Squashing
# ===================================================================


@dataclass(frozen=True)
class Squash:
    """A squash, ready to store.

    Attributes:
        change: The new change, or None if the run changed nothing.
        commit: The new commit.
        squashed: How many changes it replaces.
    """

    change: Change | None
    commit: Commit
    squashed: int


def squash(
    objects: Path,
    base: Id,
    head: Id,
    *,
    order: OrderKey,
    strategy: Strategy,
    replica: str,
    author: str,
    time: int,
    message: str,
) -> Squash:
    """Squashes the commits after `base` up to `head` into one.

    Raises:
        SquashError: If the strategy is unknown, or the change doesn't
            rebuild head's files (a bug: it's checked rather than trusted).
    """
    if strategy not in STRATEGIES:
        raise SquashError(f"strategy must be one of {STRATEGIES}, got {strategy!r}")
    base_changes = load_changes(objects, change_ids(objects, base))
    head_changes = load_changes(objects, change_ids(objects, head))
    run = {cid: c for cid, c in head_changes.items() if cid not in base_changes}
    before, after = build(base_changes, order), build(head_changes, order)
    paths = set().union(*(touched(c) for c in run.values()))
    edit = squash_edit(strategy, before, after, paths)
    edit["squash"] = {
        "strategy": strategy,
        "origins": origins(run, holders(objects, head), order),
    }
    change = None
    if edit["files"]:
        clock = next_clock(head_changes.values())
        change = Change(clock, replica, encode_edit(edit))
    rebuilt = build(
        {**base_changes, **({change.hash(): change} if change else {})}, order
    )
    if render(rebuilt) != render(after):
        raise SquashError(f"the {strategy} squash didn't rebuild the files")
    commit = Commit(
        instance=save_tree(objects, rebuilt),
        parents=(base,),
        changes=(change.hash(),) if change else (),
        author=author,
        time=time,
        message=message,
    )
    return Squash(change, commit, len(run))
