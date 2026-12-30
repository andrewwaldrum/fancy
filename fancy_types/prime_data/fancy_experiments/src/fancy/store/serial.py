"""Serialization: shapes <-> objects (small JSON dicts named by their id),
and archives (a store with every object it needs, in one dict).

Objects are emitted children first, so a reader (or a writer skipping what
it already has) can rely on: if an object is present, so is everything
under it.
"""

from functools import lru_cache
from typing import Any, Callable, Iterator

from .encoding import Id, Object, Objects, digest, kind_type, leaf_object, leaf_value
from .model import (
    EMPTY,
    Content,
    Node,
    Ref,
    Shape,
    Store,
    content_of,
    join,
    node_object,
    store_object,
    union,
)

Getter = Callable[[Id], Object]  # object source: a dict's __getitem__, a disk reader
Decoded = tuple[Shape, Content]  # a shape and the content its leaves need

ARCHIVE_FORMAT = "store-archive"
ARCHIVE_VERSION = 1


def never(oid: Id) -> bool:
    return False


# ===================================================================
# Shapes -> objects
# ===================================================================


def shape_object(shape: Shape, content: Content) -> Object:
    if isinstance(shape, Store):
        return store_object(shape)
    if isinstance(shape, Node):
        return node_object(shape)
    obj = leaf_object(content[shape.id])
    if obj is None:
        raise TypeError(f"cannot serialize a {type(content[shape.id]).__name__} leaf")
    return obj


def walk_objects(
    shape: Shape, content: Content, skip: Callable[[Id], bool]
) -> Iterator[tuple[Id, Object]]:
    """(id, object) for `shape` and everything under it, children first.
    `skip(id)` prunes a subtree (e.g. one already on disk)."""
    if skip(shape.id):
        return
    if not isinstance(shape, Ref):
        inner = content_of(shape, content)
        for child in shape.children.values():
            yield from walk_objects(child, inner, skip)
    yield shape.id, shape_object(shape, content)


def iter_objects(
    store: Store, skip: Callable[[Id], bool] = never
) -> Iterator[tuple[Id, Object]]:
    """Every object a store is made of, children first."""
    return walk_objects(store, store.content, skip)


def to_objects(store: Store) -> Objects:
    return dict(iter_objects(store))


# ===================================================================
# Objects -> shapes
# ===================================================================


def object_children(obj: Object) -> list[Id]:
    """Ids an object points at, read from the object alone."""
    if obj["type"] == "leaf":
        return []
    listed = obj["entries"] if obj["type"] == "store" else obj["children"]
    return [c if isinstance(c, str) else c[1] for c in listed]


def decoder(get: Getter) -> Callable[[Id], Decoded]:
    """id -> (shape, content) over one object source. Shared subtrees are
    decoded once."""

    @lru_cache(maxsize=None)
    def decode(oid: Id) -> Decoded:
        obj = get(oid)
        if obj["type"] == "leaf":
            return Ref(oid), {oid: leaf_value(obj)}
        if obj["type"] not in ("node", "store"):
            raise ValueError(f"object {oid} is a {obj['type']}, not part of a store")
        kind = kind_type(obj["kind"])
        listed = obj["entries"] if obj["type"] == "store" else obj["children"]
        pairs = enumerate(listed) if kind is list else listed
        parts = {key: decode(cid) for key, cid in pairs}
        shapes = {key: shape for key, (shape, _) in parts.items()}
        content = union(c for _, c in parts.values())
        if obj["type"] == "store":
            return Store(kind, shapes, content, obj["mode"]), EMPTY
        return Node(kind, shapes), content

    return decode


def from_objects(get: Getter, root: Id) -> Store:
    """The Store whose object is `root`."""
    shape, _ = decoder(get)(root)
    if not isinstance(shape, Store):
        raise ValueError(f"object {root} is not a store")
    return shape


def value_from_objects(get: Getter, oid: Id) -> Any:
    """The value of any store, node or leaf object."""
    return join(*decoder(get)(oid))


# ===================================================================
# Archives
# ===================================================================


def make_archive(root: Id, objects: Objects) -> Object:
    return {
        "format": ARCHIVE_FORMAT,
        "version": ARCHIVE_VERSION,
        "root": root,
        "objects": objects,
    }


def archive(store: Store) -> Object:
    """A store and every object it needs, in one self-contained dict."""
    return make_archive(store.id, to_objects(store))


def bad_objects(objects: Objects) -> list[Id]:
    """Ids whose object doesn't hash to its id (corrupt or tampered)."""
    return [oid for oid, obj in objects.items() if digest(obj) != oid]


def unarchive(data: Object, verify: bool = True) -> Store:
    if data.get("format") != ARCHIVE_FORMAT:
        raise ValueError("not a store archive")
    if verify and (bad := bad_objects(data["objects"])):
        raise ValueError(f"archive has {len(bad)} corrupt object(s), e.g. {bad[0]}")
    return from_objects(data["objects"].__getitem__, data["root"])
