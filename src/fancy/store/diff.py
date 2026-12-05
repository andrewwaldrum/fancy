"""Diff: the differences between two shapes, walking only where ids differ.

Equal ids mean equal subtrees, so they're skipped without being read. List
items are aligned by id, so an insertion shows as one added item rather
than every later item changing.
"""

from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Iterable, Iterator, Literal

from .build import split
from .model import Children, Content, Key, Ref, Shape, Store, content_of, join

Path = tuple[Key, ...]
Op = Literal["added", "removed", "changed"]


@dataclass(frozen=True)
class Change:
    """One difference. `path` is the keys/indices from the root; removed
    list items use their old index, added and changed ones their new index."""

    path: Path
    op: Op
    old: Any = None
    new: Any = None


def diff(a: Store, b: Store) -> list[Change]:
    """Changes from store a to store b, down to the leaves."""
    return list(diff_shapes(a, a.content, b, b.content, ()))


def diff_values(a: Any, b: Any) -> list[Change]:
    """diff() for any two values (scalars, containers, dataclasses)."""
    return list(diff_shapes(*split(a, "sharded"), *split(b, "sharded"), ()))


def diff_shapes(
    a: Shape, ca: Content, b: Shape, cb: Content, path: Path
) -> Iterator[Change]:
    if a.id == b.id:
        return
    if isinstance(a, Ref) or isinstance(b, Ref) or a.kind is not b.kind:
        yield Change(path, "changed", join(a, ca), join(b, cb))
        return
    pair = (a.children, content_of(a, ca), b.children, content_of(b, cb), path)
    yield from (diff_lists if a.kind is list else diff_keyed)(*pair)


def diff_keyed(
    xa: Children, ca: Content, xb: Children, cb: Content, path: Path
) -> Iterator[Change]:
    for key in [*xa, *(k for k in xb if k not in xa)]:
        if key not in xb:
            yield Change((*path, key), "removed", old=join(xa[key], ca))
        elif key not in xa:
            yield Change((*path, key), "added", new=join(xb[key], cb))
        else:
            yield from diff_shapes(xa[key], ca, xb[key], cb, (*path, key))


def diff_lists(
    xa: Children, ca: Content, xb: Children, cb: Content, path: Path
) -> Iterator[Change]:
    old, new = list(xa.values()), list(xb.values())
    matcher = SequenceMatcher(
        None, [s.id for s in old], [s.id for s in new], autojunk=False
    )
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        paired = min(i2 - i1, j2 - j1) if tag == "replace" else 0
        for n in range(paired):
            yield from diff_shapes(old[i1 + n], ca, new[j1 + n], cb, (*path, j1 + n))
        for i in range(i1 + paired, i2):
            yield Change((*path, i), "removed", old=join(old[i], ca))
        for j in range(j1 + paired, j2):
            yield Change((*path, j), "added", new=join(new[j], cb))


def format_path(path: Path) -> str:
    text = "".join(f"[{k}]" if isinstance(k, int) else f".{k}" for k in path)
    return text.lstrip(".") or "<root>"


def format_change(change: Change) -> str:
    where = format_path(change.path)
    if change.op == "added":
        return f"+ {where}: {change.new!r}"
    if change.op == "removed":
        return f"- {where}: {change.old!r}"
    return f"~ {where}: {change.old!r} -> {change.new!r}"


def format_changes(changes: Iterable[Change]) -> str:
    return "\n".join(map(format_change, changes))
