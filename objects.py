"""Store <-> content-addressed object graph. Pure functions, no IO.

A Store is written as a Merkle DAG of JSON objects, each named by the
sha1 of its canonical bytes (like git's blobs/trees/commits):

    {"type": "leaf",  "value": <json scalar>}          | {"type": "leaf", "bytes": <base64>}
    {"type": "node",  "kind": "list", "children": [id, ...]}
    {"type": "node",  "kind": "dict" | "module:Class", "children": [[key, id], ...]}
    {"type": "store", "mode": "unified" | "sharded", "entries": [[key, id], ...]}
    {"type": "commit", "tree": id, "parents": [id, ...], "message", "author", "timestamp"}

Identical subtrees anywhere (in one store or across versions) get the same
id, so they are stored once. Dict children keep their order, as pairs.
"""

import base64
import importlib
import json
from hashlib import sha1
from typing import Any, Callable, Iterable

from store import Content, Node, Ref, Shape, Store, leaf_key, union

Object = dict[str, Any]
Objects = dict[str, Object]  # id -> object
Encoded = tuple[str, Objects]  # (root id, every object reachable from it)
Getter = Callable[[str], Object]

SCALARS = (str, int, float, bool, type(None))


# --- ids ---
def canonical(obj: Object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def object_id(obj: Object) -> str:
    return sha1(canonical(obj)).hexdigest()


def named(obj: Object, parts: Iterable[Encoded] = ()) -> Encoded:
    """Name `obj` and gather it with the objects of its parts."""
    oid = object_id(obj)
    return oid, union([*(objects for _, objects in parts), {oid: obj}])


# --- leaves and kinds ---
def encode_leaf(value: Any) -> Object:
    if isinstance(value, bytes):
        return {"type": "leaf", "bytes": base64.b64encode(value).decode()}
    if isinstance(value, SCALARS):
        return {"type": "leaf", "value": value}
    raise TypeError(f"cannot store a {type(value).__name__} leaf as an object")


def decode_leaf(obj: Object) -> Any:
    return base64.b64decode(obj["bytes"]) if "bytes" in obj else obj["value"]


def kind_name(kind: type) -> str:
    return kind.__name__ if kind in (list, dict) else f"{kind.__module__}:{kind.__qualname__}"


def kind_type(name: str) -> type:
    if name in ("list", "dict"):
        return {"list": list, "dict": dict}[name]
    module, _, qualname = name.partition(":")
    found: Any = importlib.import_module(module)
    for attr in qualname.split("."):
        found = getattr(found, attr)
    return found


def child_items(node: Node) -> list[tuple[Any, Shape]]:
    kids = node.children
    return list(kids.items()) if isinstance(kids, dict) else list(enumerate(kids))


# --- encode: Store -> objects ---
def encode_shape(shape: Shape | Store, content: Content) -> Encoded:
    if isinstance(shape, Store):
        return encode_store(shape)
    if isinstance(shape, Ref):
        return named(encode_leaf(content[shape.key]))
    parts = [(k, encode_shape(child, content)) for k, child in child_items(shape)]
    children = (
        [oid for _, (oid, _) in parts]
        if shape.kind is list
        else [[k, oid] for k, (oid, _) in parts]
    )
    obj = {"type": "node", "kind": kind_name(shape.kind), "children": children}
    return named(obj, (encoded for _, encoded in parts))


def encode_store(store: Store) -> Encoded:
    parts = [(k, encode_shape(s, store.content)) for k, s in store.structure.items()]
    obj = {"type": "store", "mode": store.mode, "entries": [[k, oid] for k, (oid, _) in parts]}
    return named(obj, (encoded for _, encoded in parts))


# --- decode: objects -> Store ---
def decode_shape(get: Getter, oid: str) -> tuple[Shape | Store, Content]:
    obj = get(oid)
    if obj["type"] == "store":
        return decode_store(get, oid), {}  # a shard owns its content
    if obj["type"] == "leaf":
        value = decode_leaf(obj)
        key = leaf_key(value)
        return Ref(key), {key: value}
    if obj["type"] != "node":
        raise ValueError(f"object {oid} is a {obj['type']}, not part of a store")
    kind = kind_type(obj["kind"])
    if kind is list:
        parts = [decode_shape(get, child) for child in obj["children"]]
        return Node(list, [s for s, _ in parts]), union(c for _, c in parts)
    pairs = [(k, decode_shape(get, child)) for k, child in obj["children"]]
    return Node(kind, {k: s for k, (s, _) in pairs}), union(c for _, (_, c) in pairs)


def decode_store(get: Getter, oid: str) -> Store:
    obj = get(oid)
    if obj["type"] != "store":
        raise ValueError(f"object {oid} is a {obj['type']}, not a store")
    parts = [(k, decode_shape(get, entry)) for k, entry in obj["entries"]]
    return Store(
        structure={k: s for k, (s, _) in parts},
        content=union(c for _, (_, c) in parts),
        mode=obj["mode"],
    )


# --- commits ---
def make_commit(
    tree: str, parents: list[str], message: str, author: str, timestamp: int
) -> Object:
    return {
        "type": "commit",
        "tree": tree,
        "parents": parents,
        "message": message,
        "author": author,
        "timestamp": timestamp,
    }
