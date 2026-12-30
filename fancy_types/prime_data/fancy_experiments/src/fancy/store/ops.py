"""Updates: functions from a Store to a new Store. Nothing is modified.

A list store's children are keyed 0..n-1, so setting key n appends, and
deleting renumbers the rest.
"""

from functools import reduce
from typing import Any, Iterable, Mapping

from .build import split, to_store
from .encoding import Id
from .model import Children, Key, Mode, Shape, Store, own_refs, ref_ids, store_value


def renumber(shapes: Iterable[Shape]) -> dict[int, Shape]:
    return dict(enumerate(shapes))


def assoc(store: Store, key: Key, value: Any) -> Store:
    """`store` with `key` set to `value`. For a list store, key == len appends."""
    if store.kind is list and not (
        isinstance(key, int) and 0 <= key <= len(store.children)
    ):
        raise IndexError(f"list store index out of range: {key!r}")
    shape, content = split(value, store.mode)
    return Store(
        store.kind,
        {**store.children, key: shape},
        {**store.content, **content},
        store.mode,
    )


def dissoc(store: Store, key: Key) -> Store:
    """`store` without `key`. Its content stays until `gc`."""
    kept = {k: s for k, s in store.children.items() if k != key}
    children = renumber(kept.values()) if store.kind is list else kept
    return Store(store.kind, children, store.content, store.mode)


def append(store: Store, value: Any) -> Store:
    if store.kind is not list:
        raise TypeError("append needs a list store")
    return assoc(store, len(store), value)


def extend(store: Store, values: Iterable[Any]) -> Store:
    return reduce(append, values, store)


def update(store: Store, items: Mapping[Key, Any]) -> Store:
    return reduce(lambda s, kv: assoc(s, *kv), items.items(), store)


def merge(a: Store, b: Store) -> Store:
    """Dict stores merge (b wins); list stores concatenate. a's mode is kept."""
    if a.kind is not b.kind:
        raise TypeError("can only merge stores of the same kind")
    children: Children = (
        renumber([*a.children.values(), *b.children.values()])
        if a.kind is list
        else {**a.children, **b.children}
    )
    return Store(a.kind, children, {**a.content, **b.content}, a.mode)


def refs(shape: Shape) -> frozenset[Id]:
    """The content ids a shape points at (see model.ref_ids)."""
    return frozenset(ref_ids(shape))


def gc(store: Store) -> Store:
    """`store` without content nothing points at, in it and its shards."""
    live = frozenset(own_refs(store))
    children = {
        k: gc(s) if isinstance(s, Store) else s for k, s in store.children.items()
    }
    content = {k: v for k, v in store.content.items() if k in live}
    return Store(store.kind, children, content, store.mode)


def shards(store: Store) -> dict[Key, Store]:
    """The entries held in their own Store (sharded mode)."""
    return {k: s for k, s in store.children.items() if isinstance(s, Store)}


def with_mode(store: Store, mode: Mode) -> Store:
    """The same values under a different reference layout."""
    return to_store(store_value(store), mode)
