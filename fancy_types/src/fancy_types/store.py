"""Store and Refs: where content and names live.

Content is named by its hash and never changes, so a store is four
calls, and copying, caching or moving content between stores needs no
invalidation. Names that point at hashes (a replica's head, the latest
keyframe) are the only mutable state; refs change them by compare-and-swap.

    Store   put_object(body, kind) -> hash    content: immutable, by hash
            put_value(value, kind) -> hash
            put_change(change) -> hash        (a change's own hash)
            get_object(hash) -> (kind, body) | None
            has_object(hash), hashes()
            retain_objects(keep) -> dropped   the one way anything leaves

    Refs    read_ref(name) -> hash | None     names: the only mutable state
            swap_ref(name, expected, new) -> bool
            list_names()

The default is git-like: `repository(root)` keeps objects packed, many to
a file (`<root>/packs/<n>.pack`, appended to and indexed in memory), and
refs in `<root>/refs/<name>`; with no root, both are in memory. How the
objects lie on disk is a function you pass, `repository(root, dir_store)`,
so the data and its layout stay apart:

    memory_store()                in memory
    pack_store(root)              packed: a put is one append, not a file
                                  (the default)
    dir_store(root)               one file per object, as git keeps loose
                                  ones: `<root>/objects/<recipe>/<2 hex>/<62 hex>`

Anything more is composed from functions and stores:

    cached_store(store, budget)   a hydration cache in memory, by bytes
    layered_store(fast, slow)     read through fast to slow, write to both
    placed_store(choose, stores)  `choose(meta) -> index` picks each one's store
    kept_store(keep, store)       `keep(meta) -> bool` keeps an object in memory

Each takes the core's stores or your own: any object with the methods of
`StoreLike` (a database, an object store, a wrapper that compresses).
What you give back is checked against the hash asked for.

Nothing leaves a store unless `retain_objects(keep)` drops it: `keep(meta)` sees
each object's kind, size and (for a change) clock and replica. A pack
store writes what it keeps to a new pack and removes the old ones, so
retaining also packs a store's files together.

Example:
    >>> store = memory_store()
    >>> hash = store.put_object(b"hello")
    >>> store.get_object(hash)
    ('blob', b'hello')
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from fancy_types._core import (
    Meta,
    Refs,
    Store,
    cached_store,
    dir_refs,
    dir_store,
    kept_store,
    layered_store,
    memory_refs,
    memory_store,
    pack_store,
    placed_store,
)

__all__ = [
    "Meta",
    "Refs",
    "Repository",
    "Store",
    "StoreAt",
    "RefsLike",
    "StoreLike",
    "cached_store",
    "dir_refs",
    "dir_store",
    "kept_store",
    "layered_store",
    "memory_refs",
    "memory_store",
    "pack_store",
    "placed_store",
    "repository",
]


# region: your own stores


class StoreLike(Protocol):
    """What a store of your own provides, to compose with the core's.

    Hashes are text (`<recipe>:<64 hex>`). An object is a kind and a body;
    keep both. Exceptions you raise reach the caller unchanged.
    """

    def put_object(self, hash: str, kind: str, body: bytes) -> None:
        """Keeps an object; putting one already held does nothing."""

    def get_object(self, hash: str) -> tuple[str, bytes] | None:
        """The object under a hash, or None."""

    def has_object(self, hash: str) -> bool: ...

    def hashes(self) -> Iterable[str]:
        """Every hash held, in any order."""


class RefsLike(Protocol):
    """What refs of your own provide, for a Repository's `refs` (see
    at_rest.py). Exceptions you raise reach the caller unchanged."""

    def read_ref(self, name: str) -> str | None:
        """The hash a name points at, or None."""

    def swap_ref(self, name: str, expected: str | None, new: str | None) -> bool:
        """Points `name` at `new` (None removes it) if it points at
        `expected` now (None: if it isn't there). False, and nothing
        changed, if not."""

    def list_names(self) -> Iterable[str]:
        """Every name, sorted."""


# endregion

# region: the default


@dataclass(frozen=True)
class Repository:
    """A store and its refs, kept together.

    Attributes:
        store: Content by hash.
        refs: Names that point at hashes.
        root: The directory they're in; None in memory.
    """

    store: Store
    refs: Refs | RefsLike
    root: Path | None


StoreAt = Callable[[Path], Store]
"""Makes the store kept in a directory: `pack_store`, `dir_store`, or your
own."""


def repository(
    root: str | Path | None = None, store_at: StoreAt = pack_store
) -> Repository:
    """The git-like default: objects and refs in a directory, made as
    they're first written; in memory when there's no root.

    Args:
        root: The directory, or None for memory only.
        store_at: Makes the object store in `root`: packed by default.

    Returns:
        The repository.
    """
    if root is None:
        return Repository(memory_store(), memory_refs(), None)
    root = Path(root)
    return Repository(store_at(root), dir_refs(root), root)


# endregion
