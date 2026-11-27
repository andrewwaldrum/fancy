"""A dict-like store that keeps structure and content separately.

- content:   leaf values (str, int, None, ...), stored once under a hash key
- structure: the shape of each entry, with leaves replaced by Refs

Everything is immutable: set/delete/update return a new Store.

References can be kept in one of two layouts (the store's `mode`):

- "unified" (default): every leaf, however deeply nested, lives in the
  base store's content table.
- "sharded": a dict stored as a value becomes its own Store, with its own
  structure and content. This applies recursively, so dicts inside that
  dict are sharded too. (Dicts inside lists or dataclasses stay part of
  the enclosing store's structure.)

Requires Python 3.10+ (uses `X | Y` type unions at runtime).
"""

import sys

if sys.version_info < (3, 10):
    raise ImportError(f"store requires Python 3.10+, running {sys.version.split()[0]}")

from collections.abc import Mapping
from dataclasses import dataclass, field, fields, is_dataclass, replace
from functools import reduce
from hashlib import sha1
import json
from typing import Any, Iterator, Literal


@dataclass(frozen=True)
class Ref:
    """Points at a leaf value in the content table."""

    key: str

    def __getitem__(self, key: str | int) -> "Ref":
        raise TypeError("Ref does not support indexing")


@dataclass(frozen=True)
class Node:
    """A container: `kind` is dict, list, or a dataclass type."""

    kind: type
    children: Any  # dict[str, Ref | Node] for dict/dataclass, list[Ref | Node] for list

    def __getitem__(self, key: str | int) -> "Shape":
        return self.children[key]


Shape = Ref | Node  # or a nested Store, in sharded mode
Content = dict[str, Any]
Mode = Literal["unified", "sharded"]
MODES = ("unified", "sharded")


def leaf_key(value: Any) -> str:
    """Content address. The type name keeps 1, 1.0 and True apart."""
    return sha1(f"{type(value).__name__}:{value!r}".encode()).hexdigest()[:12]


def union(tables) -> Content:
    """Merge tables left to right (later wins), in linear time."""
    return {k: v for table in tables for k, v in table.items()}


def is_instance(value: Any) -> bool:
    return is_dataclass(value) and not isinstance(value, type)


def split(value: Any) -> tuple[Shape, Content]:
    """Break a value into (structure, content)."""
    if isinstance(value, dict):
        parts = {k: split(v) for k, v in value.items()}
        shape = Node(dict, {k: s for k, (s, _) in parts.items()})
        return shape, union(c for _, c in parts.values())

    if isinstance(value, list):
        parts = [split(v) for v in value]
        return Node(list, [s for s, _ in parts]), union(c for _, c in parts)

    if is_instance(value):
        parts = {f.name: split(getattr(value, f.name)) for f in fields(value)}
        shape = Node(type(value), {k: s for k, (s, _) in parts.items()})
        return shape, union(c for _, c in parts.values())

    key = leaf_key(value)
    return Ref(key), {key: value}


def join(shape: Shape, content: Content) -> Any:
    """Rebuild a value from (structure, content)."""
    if isinstance(shape, Store):
        return store_to_dict(shape)

    if isinstance(shape, Ref):
        return content[shape.key]

    if shape.kind is list:
        return [join(child, content) for child in shape.children]

    built = {k: join(child, content) for k, child in shape.children.items()}
    return built if shape.kind is dict else shape.kind(**built)


def refs(shape: Shape) -> set[str]:
    """Every content key a structure points at (in its own content table)."""
    if isinstance(shape, Store):
        return set()  # a shard keeps its references in its own content
    if isinstance(shape, Ref):
        return {shape.key}
    kids = (
        shape.children.values() if isinstance(shape.children, dict) else shape.children
    )
    return set().union(*map(refs, kids))


@dataclass(frozen=True)
class Store(Mapping):
    structure: dict[str, Shape] = field(default_factory=dict)
    content: Content = field(default_factory=dict)
    mode: Mode = "unified"

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}, got {self.mode!r}")

    # --- read-only dict interface ---
    def __getitem__(self, key: str) -> Any:
        return join(self.structure[key], self.content)

    def __iter__(self) -> Iterator[str]:
        return iter(self.structure)

    def __len__(self) -> int:
        return len(self.structure)

    # --- updates return a new Store ---
    def set(self, key: str, value: Any) -> "Store":
        if self.mode == "sharded" and isinstance(value, dict):
            shard = Store(mode=self.mode).update(value)
            return replace(self, structure={**self.structure, key: shard})
        shape, content = split(value)
        return replace(
            self,
            structure={**self.structure, key: shape},
            content={**self.content, **content},
        )

    def update(self, items: Mapping[str, Any]) -> "Store":
        return reduce(lambda store, kv: store.set(*kv), items.items(), self)

    def delete(self, key: str) -> "Store":
        return replace(
            self, structure={k: s for k, s in self.structure.items() if k != key}
        )

    def gc(self) -> "Store":
        """Drop content nothing points at any more."""
        live = set().union(*map(refs, self.structure.values()))
        return replace(
            self,
            structure={
                k: s.gc() if isinstance(s, Store) else s
                for k, s in self.structure.items()
            },
            content={k: v for k, v in self.content.items() if k in live},
        )

    def shards(self) -> dict[str, "Store"]:
        """The entries that are held in their own Store (sharded mode)."""
        return {k: s for k, s in self.structure.items() if isinstance(s, Store)}

    def with_mode(self, mode: Mode) -> "Store":
        """Rebuild the same values under a different reference layout."""
        return dict_to_store(store_to_dict(self), mode=mode)

    def __or__(self, other: "Store") -> "Store":
        return Store(
            {**self.structure, **other.structure},
            {**self.content, **other.content},
            self.mode,
        )


def encode_dataclass(value: Any) -> dict[str, Any]:
    """json `default` hook: dataclass instances become JSON objects."""
    if is_instance(value):
        return {f.name: getattr(value, f.name) for f in fields(value)}
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def dict_to_store(items: Mapping[str, Any], mode: Mode = "unified") -> Store:
    return Store(mode=mode).update(items)


def json_to_dict(json_path: str) -> dict:
    import json

    with open(json_path, "r") as f:
        return json.load(f)


def store_to_dict(store: Store) -> dict[str, Any]:
    return {key: store[key] for key in store}


def store_to_json(store: Store, indent: int | None = None, width: int = 88) -> str:
    """Serialize store values, representing dataclasses as JSON objects.

    Compact single-line JSON by default; pass `indent` for the
    human-readable layout of `format_json`.
    """
    data = store_to_dict(store)
    if indent is None:
        return json.dumps(data, default=encode_dataclass)
    return format_json(data, indent=indent, width=width)


def ref_counts(shape: Shape) -> dict[str, int]:
    """How many times each content key is pointed at (not counting shards)."""
    if isinstance(shape, Store):
        return {}
    if isinstance(shape, Ref):
        return {shape.key: 1}
    kids = (
        shape.children.values() if isinstance(shape.children, dict) else shape.children
    )
    counts: dict[str, int] = {}
    for kid in kids:
        for k, n in ref_counts(kid).items():
            counts[k] = counts.get(k, 0) + n
    return counts


def format_json(
    value: Any,
    indent: int = 2,
    width: int = 88,
    default: Any = encode_dataclass,
) -> str:
    """Human-readable JSON: one line per member, indented by scope.

    A container that fits within `width` characters (counting its
    indentation and key) stays on one line, so `[]`, `{"_type": "Load"}`
    and short lists don't each take a screen. `width=0` expands
    everything, like `json.dumps(indent=...)`.
    """

    def compact(v: Any) -> str:
        return json.dumps(v, default=default)

    def fmt(v: Any, level: int, used: int) -> str:
        if not isinstance(v, (dict, list, str, int, float, bool, type(None))):
            v = default(v)
        if not isinstance(v, (dict, list)) or not v:
            return compact(v)
        one_line = compact(v)
        if used + len(one_line) <= width:
            return one_line
        pad, inner = " " * (indent * level), " " * (indent * (level + 1))
        if isinstance(v, dict):
            members = []
            for k, val in v.items():
                key = f"{json.dumps(str(k))}: "
                members.append(inner + key + fmt(val, level + 1, len(inner) + len(key)))
            open_, close = "{", "}"
        else:
            members = [inner + fmt(val, level + 1, len(inner)) for val in v]
            open_, close = "[", "]"
        return open_ + "\n" + ",\n".join(members) + "\n" + pad + close

    return fmt(value, 0, 0)


def show(store: Store, values: bool = True, references: bool = True) -> str:
    """Draw a store's structure as a tree.

    Refs show their content key (and the value, if `values`); shards show
    as nested Stores with their own entry and leaf counts. With `references`,
    each store's content table follows the tree: key, value, and how many
    places point at it (unused content, awaiting gc, shows ×0).
    """

    def header(s: Store) -> str:
        """Return a header string for a store, showing its mode and entry/leaf counts."""
        return f"Store[{s.mode}] ({len(s)} entries, {len(s.content)} leaves)"

    def label(shape: Shape, content: Content) -> str:
        """Return a string label for a shape, optionally including its value."""
        if isinstance(shape, Store):
            return header(shape)
        if isinstance(shape, Ref):
            shown = f" = {content[shape.key]!r}" if values else ""
            return f"→ {shape.key[:6]}{shown}"
        return shape.kind.__name__

    def items(shape: Shape):
        """Return the children of a shape and its own content if applicable."""
        if isinstance(shape, Store):
            return list(shape.structure.items()), shape.content
        if isinstance(shape, Node):
            kids = shape.children
            pairs = kids.items() if isinstance(kids, dict) else enumerate(kids)
            return [(f"[{k}]" if isinstance(k, int) else k, v) for k, v in pairs], None
        return [], None

    def walk(shape: Shape, content: Content, prefix: str) -> Iterator[str]:
        """Recursively walk the store's structure, yielding tree lines."""
        kids, own = items(shape)
        content = own if own is not None else content  # a shard owns its leaves
        for i, (name, child) in enumerate(kids):
            last = i == len(kids) - 1
            yield f"{prefix}{'└── ' if last else '├── '}{name}: {label(child, content)}"
            yield from walk(child, content, prefix + ("    " if last else "│   "))

    def tables(s: Store, path: str) -> Iterator[str]:
        """Generate reference tables for the given store."""
        counts = ref_counts(Node(dict, s.structure))
        yield ""
        yield f"references in {path} ({len(s.content)}):"
        if not s.content:
            yield "  (none)"
        width = max((len(repr(v)) for v in s.content.values()), default=0)
        for key, value in s.content.items():
            shown = f" = {value!r:<{width}}" if values else ""
            yield f"  {key[:6]}{shown}  ×{counts.get(key, 0)}"
        for name, shard in s.shards().items():
            yield from tables(shard, f"{path}.{name}")

    lines = [header(store), *walk(store, store.content, "")]
    if references:
        lines += tables(store, "<base>")
    return "\n".join(lines)
