"""Building: plain values -> shapes and Stores.

`split` breaks one value into (shape, content). The mode decides where
leaves live:

- "unified": every leaf, however deep, goes in the root store's content.
- "sharded": every dict and list, at any depth, becomes its own Store with
  its own content. (Dataclasses stay Nodes; their fields may be Stores.)
"""

from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from typing import Any

from .encoding import leaf_id
from .model import EMPTY, Content, Key, Kind, Mode, Node, Ref, Shape, Store, union


def is_instance(value: Any) -> bool:
    """A dataclass instance (not a dataclass type)."""
    return is_dataclass(value) and not isinstance(value, type)


def is_container(value: Any) -> bool:
    return isinstance(value, (dict, list)) or is_instance(value)


def items_of(value: Any) -> tuple[Kind, dict[Key, Any]]:
    """A container's kind and its children's values, keyed."""
    if isinstance(value, Mapping):
        return dict, dict(value)
    if isinstance(value, list):
        return list, dict(enumerate(value))
    return type(value), {f.name: getattr(value, f.name) for f in fields(value)}


def split_items(
    items: Mapping[Key, Any], mode: Mode
) -> tuple[dict[Key, Shape], Content]:
    parts = {key: split(value, mode) for key, value in items.items()}
    shapes = {key: shape for key, (shape, _) in parts.items()}
    return shapes, union(content for _, content in parts.values())


def split(value: Any, mode: Mode = "unified") -> tuple[Shape, Content]:
    """One value as (shape, the content its leaves need)."""
    if isinstance(value, (dict, list)) and mode == "sharded":
        return to_store(value, mode), EMPTY
    if is_container(value):
        kind, items = items_of(value)
        shapes, content = split_items(items, mode)
        return Node(kind, shapes), content
    key = leaf_id(value)
    return Ref(key), {key: value}


def to_store(value: Mapping | list, mode: Mode = "unified") -> Store:
    """A dict or list as a Store."""
    if not isinstance(value, (Mapping, list)):
        raise TypeError(f"a Store holds a dict or a list, not a {type(value).__name__}")
    kind, items = items_of(value)
    shapes, content = split_items(items, mode)
    return Store(kind, shapes, content, mode)
