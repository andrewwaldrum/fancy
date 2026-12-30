"""The model: named, immutable types for a value broken into shape + content.

    Shape    = Ref | Node | Store
    Ref      a leaf, by id; its value lives in the nearest Store's content
    Node     a container (dict, list or dataclass) inside a Store
    Store    a dict or list container that owns a content table

    Children = Mapping[Key, Shape]   one form for every container: a list's
                                     keys are 0..n-1, a dict's are its keys,
                                     a dataclass's are its field names
    Content  = Mapping[Id, Leaf]     leaf values, each stored once by id

Every part has an id (Merkle): a Ref's id is its leaf's id, and a
container's id hashes its kind and its children's ids. Children and content
are read-only mappings, so a Store, once built, never changes.

Reading a value back (`join`) lives here too, so a Store can be a Mapping.
Building, updating, serializing, diffing and display are in sibling modules.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property
from itertools import chain
from types import MappingProxyType
from typing import Any, Iterator, Literal, Union, get_args

from .encoding import Id, Leaf, Object, digest, kind_name

Key = str | int  # a dict key or field name, or a list index
Kind = type  # dict, list, or a dataclass type
Mode = Literal["unified", "sharded"]
MODES: tuple[str, ...] = get_args(Mode)

Children = Mapping[Key, "Shape"]
Content = Mapping[Id, Leaf]

EMPTY: Mapping = MappingProxyType({})


def freeze(items: Mapping | Iterable) -> Mapping:
    """A read-only copy; a sequence becomes {0: a, 1: b, ...}."""
    if isinstance(items, MappingProxyType):
        return items
    pairs = items if isinstance(items, Mapping) else dict(enumerate(items))
    return MappingProxyType(dict(pairs))


def union(tables: Iterable[Mapping]) -> dict:
    """Merge mappings left to right (later wins), in linear time."""
    return {k: v for table in tables for k, v in table.items()}


# ===================================================================
# Types
# ===================================================================


@dataclass(frozen=True)
class Ref:
    """A leaf, by id. Its value is in the nearest enclosing Store's content."""

    id: Id


@dataclass(frozen=True)
class Node:
    """A dict, list or dataclass container inside a Store."""

    kind: Kind
    children: Children = EMPTY

    def __post_init__(self):
        object.__setattr__(self, "children", freeze(self.children))

    @cached_property
    def id(self) -> Id:
        return digest(node_object(self))


@dataclass(frozen=True)
class Store(Mapping):
    """A dict or list container that owns its leaves' content.

    Read it like the dict or list it holds (a list store maps index ->
    value). It never changes: see ops.py for functions that return new ones.
    """

    kind: Kind = dict
    children: Children = EMPTY
    content: Content = EMPTY
    mode: Mode = "unified"

    def __post_init__(self):
        if self.kind not in (dict, list):
            raise TypeError(f"a Store holds a dict or a list, not {self.kind!r}")
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}, got {self.mode!r}")
        object.__setattr__(self, "children", freeze(self.children))
        object.__setattr__(self, "content", freeze(self.content))

    @cached_property
    def id(self) -> Id:
        """Hash of the whole state: equal ids mean equal stores."""
        return digest(store_object(self))

    def __getitem__(self, key: Key) -> Any:
        return join(self.children[key], self.content)

    def __iter__(self) -> Iterator[Key]:
        return iter(self.children)

    def __len__(self) -> int:
        return len(self.children)

    def __contains__(self, key: object) -> bool:
        return key in self.children


Shape = Union[Ref, Node, Store]
Container = Union[Node, Store]


# ===================================================================
# Objects: the serialized form that ids are computed from
# ===================================================================


def child_ids(kind: Kind, children: Children) -> list:
    """[id, ...] for a list; [[key, id], ...] (in order) for anything else."""
    if kind is list:
        return [child.id for child in children.values()]
    return [[key, child.id] for key, child in children.items()]


def node_object(node: Node) -> Object:
    return {
        "type": "node",
        "kind": kind_name(node.kind),
        "children": child_ids(node.kind, node.children),
    }


def store_object(store: Store) -> Object:
    return {
        "type": "store",
        "mode": store.mode,
        "kind": kind_name(store.kind),
        "entries": child_ids(store.kind, store.children),
    }


# ===================================================================
# Reading
# ===================================================================


def children_of(shape: Shape) -> Children:
    return EMPTY if isinstance(shape, Ref) else shape.children


def content_of(shape: Shape, outer: Content) -> Content:
    """The content table a shape's leaves live in: its own if it's a Store."""
    return shape.content if isinstance(shape, Store) else outer


def ref_ids(shape: Shape) -> Iterator[Id]:
    """The leaf ids a shape points at in its enclosing store's content, with
    repeats. A nested Store points into its own content, so it adds none."""
    if isinstance(shape, Ref):
        yield shape.id
    elif isinstance(shape, Node):
        yield from chain.from_iterable(map(ref_ids, shape.children.values()))


def own_refs(store: Store) -> Iterator[Id]:
    """The leaf ids a store's children point at in its own content."""
    return chain.from_iterable(map(ref_ids, store.children.values()))


def build(kind: Kind, values: Mapping[Key, Any]) -> Any:
    """A container of `kind` from its children's values."""
    if kind is list:
        return list(values.values())
    if kind is dict:
        return dict(values)
    return kind(**values)


def join(shape: Shape, content: Content) -> Any:
    """The value a shape stands for."""
    if isinstance(shape, Ref):
        return content[shape.id]
    inner = content_of(shape, content)
    return build(shape.kind, {k: join(c, inner) for k, c in shape.children.items()})


def store_value(store: Store) -> dict | list:
    """The whole store as a plain dict or list."""
    return join(store, store.content)
