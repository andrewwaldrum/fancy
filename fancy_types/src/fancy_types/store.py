"""Store and Refs: where content and names live.

Content is named by its digest and never changes, so a store is four
calls, and copying, caching or moving content between stores needs no
invalidation. Names that point at digests (a replica's head, the latest
keyframe) are the only mutable state; refs change them by compare-and-swap.

    Store   put(body, kind) -> digest       content: immutable, by digest
            put_value(value, kind) -> digest
            put_change(change) -> digest    (a change's own digest)
            get(digest) -> (kind, body) | None
            has(digest), digests()

    Refs    read(name) -> digest | None     names: the only mutable state
            swap(name, expected, new) -> bool
            names()

The default is git-like: `repository(root)` keeps objects in
`<root>/objects/<recipe>/<2 hex>/<62 hex>` and refs in `<root>/refs/<name>`;
with no root, both are in memory. Anything more is composed from functions
and stores:

    cached(store, budget)   a hydration cache in memory, bounded by bytes
    layered(fast, slow)     read through fast to slow, write to both
    placed(choose, stores)  `choose(meta) -> index` picks each object's store
    kept(keep, store)       `keep(meta) -> bool` keeps an object in memory

Each takes the core's stores or your own: any object with the methods of
`StoreLike` (a database, an object store, a wrapper that compresses).
What you give back is checked against the digest asked for.

Example:
    >>> store = memory_store()
    >>> digest = store.put(b"hello")
    >>> store.get(digest)
    ('blob', b'hello')
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from fancy_types._core import (
    Meta,
    Refs,
    Store,
    cached,
    dir_refs,
    dir_store,
    kept,
    layered,
    memory_refs,
    memory_store,
    placed,
)

__all__ = [
    "Meta",
    "Refs",
    "Repository",
    "Store",
    "StoreLike",
    "cached",
    "dir_refs",
    "dir_store",
    "kept",
    "layered",
    "memory_refs",
    "memory_store",
    "placed",
    "repository",
]


# region: your own stores


class StoreLike(Protocol):
    """What a store of your own provides, to compose with the core's.

    Digests are text (`<recipe>:<64 hex>`). An object is a kind and a body;
    keep both. Exceptions you raise reach the caller unchanged.
    """

    def put(self, digest: str, kind: str, body: bytes) -> None:
        """Keeps an object; putting one already held does nothing."""

    def get(self, digest: str) -> tuple[str, bytes] | None:
        """The object under a digest, or None."""

    def has(self, digest: str) -> bool: ...

    def digests(self) -> Iterable[str]:
        """Every digest held, in any order."""


# endregion

# region: the default


@dataclass(frozen=True)
class Repository:
    """A store and its refs, kept together.

    Attributes:
        store: Content by digest.
        refs: Names that point at digests.
        root: The directory they're in; None in memory.
    """

    store: Store
    refs: Refs
    root: Path | None


def repository(root: str | Path | None = None) -> Repository:
    """The git-like default: objects and refs in a directory, made as
    they're first written; in memory when there's no root.

    Args:
        root: The directory, or None for memory only.

    Returns:
        The repository.
    """
    if root is None:
        return Repository(memory_store(), memory_refs(), None)
    root = Path(root)
    return Repository(dir_store(root), dir_refs(root), root)


# endregion
