"""Byte-level encoding: the one canonical form every id is computed from.

Knows nothing about Stores: it turns JSON-able objects into bytes and ids,
leaf values into leaf objects and back, and kinds (types) into names and back.
"""

import base64
import importlib
import json
from functools import reduce
from hashlib import sha1
from typing import Any

Id = str  # sha1 hex of an object's canonical bytes
Leaf = str | int | float | bool | None | bytes
Object = dict[str, Any]  # a serialized part, as plain JSON
Objects = dict[Id, Object]

SCALARS = (str, int, float, bool, type(None))
BUILTIN_KINDS = {"dict": dict, "list": list}


def canonical(obj: Object) -> bytes:
    """The one byte encoding of an object that its id is computed from."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def digest(obj: Object) -> Id:
    return sha1(canonical(obj)).hexdigest()


def leaf_object(value: Any) -> Object | None:
    """A leaf's serialized form, or None if it can't be serialized."""
    if isinstance(value, bytes):
        return {"type": "leaf", "bytes": base64.b64encode(value).decode()}
    if isinstance(value, SCALARS):
        return {"type": "leaf", "value": value}
    return None


def leaf_value(obj: Object) -> Leaf:
    return base64.b64decode(obj["bytes"]) if "bytes" in obj else obj["value"]


def leaf_id(value: Any) -> Id:
    """A leaf's content address: the id of its object. JSON keeps 1, 1.0 and
    True apart. Other values (sets, ...) still get an id so they can live in
    memory, but they can't be serialized."""
    obj = leaf_object(value)
    if obj is not None:
        return digest(obj)
    return sha1(
        f"unserializable:{type(value).__qualname__}:{value!r}".encode()
    ).hexdigest()


def kind_name(kind: type) -> str:
    """A kind's name: dict, list, or module:QualName for a dataclass."""
    if kind in (dict, list):
        return kind.__name__
    return f"{kind.__module__}:{kind.__qualname__}"


def kind_type(name: str) -> type:
    if name in BUILTIN_KINDS:
        return BUILTIN_KINDS[name]
    module, _, qualname = name.partition(":")
    return reduce(getattr, qualname.split("."), importlib.import_module(module))
