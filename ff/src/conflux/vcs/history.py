"""Histories: the commit graph, and the changes behind each instance.

A commit's history is every change it or its ancestors add. Replaying that
history, in the repository's order, builds the commit's instance. A merge
adds no changes: its history is the union of its parents', so merging never
conflicts. Many histories can build the same instance; `paths_to` finds the
commits that reach one, and `minimal_history` finds a short history for it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from pathlib import Path

from fancy_types.change import Change, OrderKey, ordered, replay, find_required

from .files import Tree, apply_change, render, touched
from .objects import (
    Commit,
    Id,
    has_object,
    iter_objects,
    load_change,
    load_commit,
    object_links,
    read_object,
    save_blob,
    save_instance,
)

# ===================================================================
# The commit graph
# ===================================================================


def walk(objects: Path, tips: Iterable[Id]) -> Iterator[tuple[Id, Commit]]:
    """Yields each commit reachable from `tips` once, tips first."""
    seen: set[Id] = set()
    stack = list(reversed(list(tips)))
    while stack:
        oid = stack.pop()
        if oid in seen:
            continue
        seen.add(oid)
        commit = load_commit(objects, oid)
        yield oid, commit
        stack.extend(reversed(commit.parents))


def ancestors(objects: Path, tip: Id) -> set[Id]:
    """Returns `tip` and every commit before it."""
    return {oid for oid, _ in walk(objects, [tip])}


def is_ancestor(objects: Path, older: Id, newer: Id) -> bool:
    """Checks whether `older` is `newer` or comes before it."""
    return older in ancestors(objects, newer)


def log_order(objects: Path, tip: Id) -> list[tuple[Id, Commit]]:
    """Returns the commits before `tip`, newest first: every commit comes
    before its parents, and the later of two unrelated commits first."""
    commits = dict(walk(objects, [tip]))
    children = {oid: 0 for oid in commits}
    for commit in commits.values():
        for parent in commit.parents:
            children[parent] += 1
    ready = [oid for oid, n in children.items() if n == 0]
    out = []
    while ready:
        ready.sort(key=lambda oid: (commits[oid].time, oid))
        oid = ready.pop()
        out.append((oid, commits[oid]))
        for parent in commits[oid].parents:
            children[parent] -= 1
            if children[parent] == 0:
                ready.append(parent)
    return out


# ===================================================================
# Changes and instances
# ===================================================================


def change_ids(objects: Path, tip: Id | None) -> set[Id]:
    """Returns the ids of every change in a commit's history."""
    if tip is None:
        return set()
    return {cid for _, commit in walk(objects, [tip]) for cid in commit.changes}


def load_changes(objects: Path, ids: Iterable[Id]) -> dict[Id, Change]:
    return {cid: load_change(objects, cid) for cid in ids}


def history(objects: Path, tip: Id | None, order: OrderKey) -> list[Change]:
    """Returns a commit's whole history, in apply order."""
    return ordered(load_changes(objects, change_ids(objects, tip)), order)


def build(changes: dict[Id, Change], order: OrderKey) -> Tree:
    """Replays changes, in any order, to the tree they build."""
    return replay({}, ordered(changes, order), apply_change)


def tree_at(objects: Path, tip: Id | None, order: OrderKey) -> Tree:
    """Returns the tree a commit's history builds (empty for no commit)."""
    return build(load_changes(objects, change_ids(objects, tip)), order)


def next_clock(changes: Iterable[Change]) -> int:
    """Returns the clock for a change written after `changes`."""
    return 1 + max((c.clock for c in changes), default=0)


def save_files(objects: Path, files: dict[str, bytes]) -> Id:
    """Stores files as blobs and an instance; returns the instance id."""
    return save_instance(
        objects, {path: save_blob(objects, data) for path, data in files.items()}
    )


def save_tree(objects: Path, tree: Tree) -> Id:
    """Stores the files a tree renders to; returns the instance id."""
    return save_files(objects, render(tree))


def paths_to(objects: Path, instance: Id) -> list[tuple[Id, Commit]]:
    """Returns every stored commit whose instance is `instance`, oldest
    first: the different histories that arrive at it."""
    found = []
    for oid in iter_objects(objects):
        kind, _ = read_object(objects, oid)
        if kind == "commit":
            commit = load_commit(objects, oid)
            if commit.instance == instance:
                found.append((oid, commit))
    return sorted(found, key=lambda item: (item[1].time, item[0]))


def minimal_history(objects: Path, tip: Id, order: OrderKey) -> list[Change]:
    """Returns an irredundant part of a commit's history, in apply order,
    that still builds the same files. Costs one replay per change."""
    changes = load_changes(objects, change_ids(objects, tip))
    return find_required({}, {}, changes, apply_change, order, view=render)


def edited_paths(objects: Path, ids: Iterable[Id]) -> set[str]:
    """Returns the paths the given changes edit."""
    return {path for c in load_changes(objects, ids).values() for path in touched(c)}


def overlaps(objects: Path, ours: Id, theirs: Id) -> list[str]:
    """Returns the paths both sides edited since their histories split:
    where a merge combined concurrent edits."""
    mine, yours = change_ids(objects, ours), change_ids(objects, theirs)
    return sorted(
        edited_paths(objects, mine - yours) & edited_paths(objects, yours - mine)
    )


# ===================================================================
# Transfer
# ===================================================================


def missing_objects(src: Path, dst: Path, tips: Iterable[Id]) -> list[Id]:
    """Returns the objects reachable from `tips` in `src` that `dst` lacks,
    each after everything it links to, so a partial copy stays valid. A
    commit `dst` has is assumed to come with its whole history."""
    out: list[Id] = []
    seen: set[Id] = set()
    for tip in tips:
        stack: list[tuple[Id, bool]] = [(tip, False)]
        while stack:
            oid, expanded = stack.pop()
            if expanded:
                out.append(oid)
                continue
            if oid in seen or has_object(dst, oid):
                continue
            seen.add(oid)
            stack.append((oid, True))
            stack.extend((link, False) for link in reversed(object_links(src, oid)))
    return out
