"""Store: values broken down into a hashed, comparable, serializable structure.

A value (dicts and lists nested to any depth, dataclasses, scalar leaves) is
split into:

- content:   leaf values (str, int, float, bool, None, bytes), each stored
             once under its hash
- structure: the shape, with leaves replaced by Refs and containers by
             Nodes (or nested Stores)

Hashed state (Merkle): every part has an id. A leaf's key is the hash of its
serialized value; a container's id is the hash of its kind and its
children's ids. Equal ids mean equal data at any depth, so `diff` only walks
the parts whose ids differ, and a Store's `id` names its whole state.

Modes (how references are laid out):

- "unified" (default): every leaf, however deep, lives in the root store's
  content table.
- "sharded": every dict and list, at any depth, becomes its own Store with
  its own content table. (Dataclasses stay Nodes; their fields may be
  Stores.)

A Store's root may be a dict or a list. List stores behave as mappings from
index to value (`store[0]`, `list(store) == [0, 1, ...]`).

Serialization: each part is also a small JSON object named by its id
(`to_objects` / `from_objects`). `archive` bundles a store's objects into one
self-contained dict; objects.py writes them as git-like loose files or as a
single archive file.

Everything is immutable: set/delete/update return a new Store.

Requires Python 3.10+ (uses `X | Y` type unions at runtime).
"""

import sys

if sys.version_info < (3, 10):
    raise ImportError(f"store requires Python 3.10+, running {sys.version.split()[0]}")

import base64
import importlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, is_dataclass, replace
from difflib import SequenceMatcher
from functools import cached_property, lru_cache, reduce
from hashlib import sha1
from typing import Any, Callable, Iterable, Iterator, Literal

Content = dict[str, Any]
Mode = Literal["unified", "sharded"]
MODES = ("unified", "sharded")
Object = dict[str, Any]  # a serialized part
Objects = dict[str, Object]  # id -> object
Getter = Callable[[str], Object]
SCALARS = (str, int, float, bool, type(None))
ARCHIVE_FORMAT = "store-archive"
ARCHIVE_VERSION = 1


# ===================================================================
# Hashing
# ===================================================================


def canonical(obj: Object) -> bytes:
    """The one byte encoding of an object that its id is computed from."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def digest(obj: Object) -> str:
    return sha1(canonical(obj)).hexdigest()


def leaf_object(value: Any) -> Object | None:
    """Serialized form of a leaf, or None if it can't be serialized."""
    if isinstance(value, bytes):
        return {"type": "leaf", "bytes": base64.b64encode(value).decode()}
    if isinstance(value, SCALARS):
        return {"type": "leaf", "value": value}
    return None


def leaf_value(obj: Object) -> Any:
    return base64.b64decode(obj["bytes"]) if "bytes" in obj else obj["value"]


def leaf_key(value: Any) -> str:
    """Content address: the id of the leaf's object. JSON keeps 1, 1.0 and
    True apart. Other values (sets, ...) still get a key so they can live in
    memory, but can't be serialized."""
    obj = leaf_object(value)
    if obj is not None:
        return digest(obj)
    return sha1(
        f"unserializable:{type(value).__qualname__}:{value!r}".encode()
    ).hexdigest()


def kind_name(kind: type) -> str:
    return (
        kind.__name__
        if kind in (list, dict)
        else f"{kind.__module__}:{kind.__qualname__}"
    )


def kind_type(name: str) -> type:
    if name in ("list", "dict"):
        return {"list": list, "dict": dict}[name]
    module, _, qualname = name.partition(":")
    return reduce(getattr, qualname.split("."), importlib.import_module(module))


# ===================================================================
# Parts: Ref, Node, (Store below)
# ===================================================================


@dataclass(frozen=True)
class Ref:
    """Points at a leaf value in the content table."""

    key: str

    @property
    def id(self) -> str:
        return self.key

    def __getitem__(self, key: str | int) -> "Ref":
        raise TypeError("Ref does not support indexing")


@dataclass(frozen=True)
class Node:
    """A container: `kind` is dict, list, or a dataclass type."""

    kind: type
    children: Any  # dict[str, Shape] for dict/dataclass, list[Shape] for list

    def __getitem__(self, key: str | int) -> "Shape":
        return self.children[key]

    @cached_property
    def id(self) -> str:
        return digest(self.to_object())

    def to_object(self) -> Object:
        return {
            "type": "node",
            "kind": kind_name(self.kind),
            "children": child_ids(self.children),
        }


Shape = Ref | Node  # or a nested Store, in sharded mode
Structure = dict[str, Any] | list[Any]  # children, keyed or positional


def entries(structure: Structure) -> list[tuple[Any, Any]]:
    """(key, child) pairs; keys are indices for lists."""
    return (
        list(structure.items())
        if isinstance(structure, dict)
        else list(enumerate(structure))
    )


def map_structure(structure: Structure, f: Callable[[Any], Any]) -> Structure:
    if isinstance(structure, dict):
        return {k: f(v) for k, v in structure.items()}
    return [f(v) for v in structure]


def child_ids(structure: Structure) -> list:
    """Children as ids: [id, ...] for lists, [[key, id], ...] (order kept) otherwise."""
    if isinstance(structure, list):
        return [child.id for child in structure]
    return [[k, child.id] for k, child in structure.items()]


def kids(shape: Any) -> list:
    """Direct children of a Node or Store (none for a Ref)."""
    if isinstance(shape, Store):
        return [child for _, child in entries(shape.structure)]
    if isinstance(shape, Node):
        return [child for _, child in entries(shape.children)]
    return []


def union(tables: Iterable[Content]) -> Content:
    """Merge tables left to right (later wins), in linear time."""
    return {k: v for table in tables for k, v in table.items()}


def is_instance(value: Any) -> bool:
    return is_dataclass(value) and not isinstance(value, type)


# ===================================================================
# Splitting values into (structure, content) and joining them back
# ===================================================================


def split(value: Any, mode: Mode = "unified") -> tuple[Shape, Content]:
    """Break a value into (shape, content). In sharded mode, dicts and lists
    become Stores that hold their own content."""
    if isinstance(value, (dict, list)) and mode == "sharded":
        return to_store(value, mode), {}

    if isinstance(value, dict):
        parts = {k: split(v, mode) for k, v in value.items()}
        return Node(dict, {k: s for k, (s, _) in parts.items()}), union(
            c for _, c in parts.values()
        )

    if isinstance(value, list):
        parts = [split(v, mode) for v in value]
        return Node(list, [s for s, _ in parts]), union(c for _, c in parts)

    if is_instance(value):
        parts = {f.name: split(getattr(value, f.name), mode) for f in fields(value)}
        shape = Node(type(value), {k: s for k, (s, _) in parts.items()})
        return shape, union(c for _, c in parts.values())

    key = leaf_key(value)
    return Ref(key), {key: value}


def join(shape: Any, content: Content) -> Any:
    """Rebuild a value from (shape, content)."""
    if isinstance(shape, Store):
        return store_value(shape)
    if isinstance(shape, Ref):
        return content[shape.key]
    if shape.kind is list:
        return [join(child, content) for child in shape.children]
    built = {k: join(child, content) for k, child in shape.children.items()}
    return built if shape.kind is dict else shape.kind(**built)


def refs(shape: Any) -> set[str]:
    """Every content key a shape points at (in its own content table)."""
    if isinstance(shape, Store):
        return set()  # a shard keeps its references in its own content
    if isinstance(shape, Ref):
        return {shape.key}
    return set().union(*map(refs, kids(shape)))


def assoc(structure: Structure, key: Any, shape: Any) -> Structure:
    """Structure with `key` set; for lists, key == len appends."""
    if isinstance(structure, dict):
        return {**structure, key: shape}
    if not isinstance(key, int) or not 0 <= key <= len(structure):
        raise IndexError(f"list store index out of range: {key!r}")
    return [*structure[:key], shape, *structure[key + 1 :]]


def dissoc(structure: Structure, key: Any) -> Structure:
    if isinstance(structure, dict):
        return {k: s for k, s in structure.items() if k != key}
    return [*structure[:key], *structure[key + 1 :]]


# ===================================================================
# Store
# ===================================================================


@dataclass(frozen=True)
class Store(Mapping):
    structure: Structure = field(default_factory=dict)
    content: Content = field(default_factory=dict)
    mode: Mode = "unified"

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}, got {self.mode!r}")
        if not isinstance(self.structure, (dict, list)):
            raise TypeError("a Store's structure must be a dict or a list")

    @property
    def kind(self) -> type:
        return list if isinstance(self.structure, list) else dict

    # --- hashed state ---
    @cached_property
    def id(self) -> str:
        """Hash of the whole state: equal ids mean equal stores."""
        return digest(self.to_object())

    def to_object(self) -> Object:
        return {
            "type": "store",
            "mode": self.mode,
            "kind": kind_name(self.kind),
            "entries": child_ids(self.structure),
        }

    # --- read-only mapping interface (list stores map index -> value) ---
    def __getitem__(self, key: Any) -> Any:
        try:
            shape = self.structure[key]
        except (IndexError, TypeError):
            raise KeyError(key) from None
        return join(shape, self.content)

    def __iter__(self) -> Iterator[Any]:
        return iter(range(len(self.structure)) if self.kind is list else self.structure)

    def __len__(self) -> int:
        return len(self.structure)

    def __contains__(self, key: object) -> bool:
        if self.kind is list:
            return isinstance(key, int) and 0 <= key < len(self.structure)
        return key in self.structure

    def value(self) -> Any:
        """The whole store as a plain dict or list."""
        return store_value(self)

    # --- updates return a new Store ---
    def set(self, key: Any, value: Any) -> "Store":
        shape, content = split(value, self.mode)
        return replace(
            self,
            structure=assoc(self.structure, key, shape),
            content={**self.content, **content},
        )

    def append(self, value: Any) -> "Store":
        if self.kind is not list:
            raise TypeError("append needs a list store")
        return self.set(len(self.structure), value)

    def extend(self, values: Iterable[Any]) -> "Store":
        return reduce(Store.append, values, self)

    def update(self, items: Mapping[Any, Any]) -> "Store":
        return reduce(lambda store, kv: store.set(*kv), items.items(), self)

    def delete(self, key: Any) -> "Store":
        return replace(self, structure=dissoc(self.structure, key))

    def gc(self) -> "Store":
        """Drop content nothing points at any more."""
        live = set().union(*map(refs, kids(self)))
        return replace(
            self,
            structure=map_structure(
                self.structure, lambda s: s.gc() if isinstance(s, Store) else s
            ),
            content={k: v for k, v in self.content.items() if k in live},
        )

    def shards(self) -> dict[Any, "Store"]:
        """The entries held in their own Store (sharded mode)."""
        return {k: s for k, s in entries(self.structure) if isinstance(s, Store)}

    def with_mode(self, mode: Mode) -> "Store":
        """Rebuild the same values under a different reference layout."""
        return to_store(self.value(), mode=mode)

    def __or__(self, other: "Store") -> "Store":
        """Merge dict stores (right wins) or concatenate list stores."""
        if self.kind is not other.kind:
            raise TypeError("can only combine stores of the same kind")
        structure = (
            [*self.structure, *other.structure]
            if self.kind is list
            else {**self.structure, **other.structure}
        )
        return Store(structure, {**self.content, **other.content}, self.mode)


def to_store(value: Mapping | list, mode: Mode = "unified") -> Store:
    """Any dict or list as a Store (built in one pass)."""
    if isinstance(value, Mapping):
        parts = {k: split(v, mode) for k, v in value.items()}
        return Store(
            {k: s for k, (s, _) in parts.items()},
            union(c for _, c in parts.values()),
            mode,
        )
    if isinstance(value, list):
        parts = [split(v, mode) for v in value]
        return Store([s for s, _ in parts], union(c for _, c in parts), mode)
    raise TypeError(f"a Store holds a dict or a list, not a {type(value).__name__}")


def store_value(store: Store) -> Any:
    if store.kind is list:
        return [join(s, store.content) for s in store.structure]
    return {k: join(s, store.content) for k, s in store.structure.items()}


# Older names, kept for callers.
dict_to_store = to_store
store_to_dict = store_value


# ===================================================================
# Serialization: Store <-> objects, and single-file archives
# ===================================================================


def iter_objects(
    shape: Any, content: Content, skip: Callable[[str], bool] = lambda oid: False
) -> Iterator[tuple[str, Object]]:
    """(id, object) for a shape and everything under it, children first, so
    a parent is only ever emitted after its children. `skip(id)` prunes a
    subtree (e.g. one already on disk)."""
    if skip(shape.id):
        return
    if isinstance(shape, Ref):
        obj = leaf_object(content[shape.key])
        if obj is None:
            raise TypeError(
                f"cannot serialize a {type(content[shape.key]).__name__} leaf"
            )
        yield shape.key, obj
        return
    own = shape.content if isinstance(shape, Store) else content
    for child in kids(shape):
        yield from iter_objects(child, own, skip)
    yield shape.id, shape.to_object()


def to_objects(store: Store) -> Objects:
    """Every object a store is made of, by id."""
    return dict(iter_objects(store, store.content))


def decoders(
    get: Getter,
) -> tuple[Callable[[str], tuple[Any, Content]], Callable[[str], "Store"]]:
    """(shape, store) decoders over one object source; shared subtrees are
    decoded once."""

    @lru_cache(maxsize=None)
    def shape(oid: str) -> tuple[Any, Content]:
        obj = get(oid)
        if obj["type"] == "leaf":
            return Ref(oid), {oid: leaf_value(obj)}
        if obj["type"] == "store":
            return store(oid), {}  # a shard owns its content
        if obj["type"] != "node":
            raise ValueError(f"object {oid} is a {obj['type']}, not part of a store")
        kind = kind_type(obj["kind"])
        structure, content = decode_children(kind is list, obj["children"])
        return Node(kind, structure), content

    def decode_children(positional: bool, children: list) -> tuple[Structure, Content]:
        if positional:
            parts = [shape(oid) for oid in children]
            return [s for s, _ in parts], union(c for _, c in parts)
        pairs = [(k, shape(oid)) for k, oid in children]
        return {k: s for k, (s, _) in pairs}, union(c for _, (_, c) in pairs)

    @lru_cache(maxsize=None)
    def store(oid: str) -> Store:
        obj = get(oid)
        if obj["type"] != "store":
            raise ValueError(f"object {oid} is a {obj['type']}, not a store")
        structure, content = decode_children(obj["kind"] == "list", obj["entries"])
        return Store(structure, content, obj["mode"])

    return shape, store


def from_objects(get: Getter, root: str) -> Store:
    """Rebuild a Store from its objects."""
    return decoders(get)[1](root)


def value_from_objects(get: Getter, oid: str) -> Any:
    """Rebuild the value of any store, node or leaf object."""
    return join(*decoders(get)[0](oid))


def object_children(obj: Object) -> list[str]:
    """Ids an object points at, read from the object alone."""
    if obj["type"] == "leaf":
        return []
    listed = obj["entries"] if obj["type"] == "store" else obj["children"]
    return [c if isinstance(c, str) else c[1] for c in listed]


def make_archive(root: str, objects: Objects) -> Object:
    return {
        "format": ARCHIVE_FORMAT,
        "version": ARCHIVE_VERSION,
        "root": root,
        "objects": objects,
    }


def archive(store: Store) -> Object:
    """A store and every object it needs, in one self-contained dict."""
    return make_archive(store.id, to_objects(store))


def bad_objects(objects: Objects) -> list[str]:
    """Ids whose object doesn't hash to its id (corrupt or tampered)."""
    return [oid for oid, obj in objects.items() if digest(obj) != oid]


def unarchive(data: Object, verify: bool = True) -> Store:
    if data.get("format") != ARCHIVE_FORMAT:
        raise ValueError("not a store archive")
    if verify and (bad := bad_objects(data["objects"])):
        raise ValueError(f"archive has {len(bad)} corrupt object(s), e.g. {bad[0]}")
    return from_objects(data["objects"].__getitem__, data["root"])


# ===================================================================
# Diff: walk only where ids differ
# ===================================================================


@dataclass(frozen=True)
class Change:
    """One difference. `path` is the keys/indices from the root; removed
    list items use their old index, added and changed ones their new index."""

    path: tuple
    op: Literal["added", "removed", "changed"]
    old: Any = None
    new: Any = None


def container_kind(shape: Any) -> type | None:
    return None if isinstance(shape, Ref) else shape.kind


def children_of(shape: Any, content: Content) -> tuple[Structure, Content]:
    if isinstance(shape, Store):
        return shape.structure, shape.content
    return shape.children, content


def diff(a: Store, b: Store) -> list[Change]:
    """Differences from a to b, down to the leaves. Subtrees with equal ids
    are skipped without being looked at; list items are aligned by id, so an
    insertion shows as one added item, not every later item changing."""
    return list(diff_shapes(a, a.content, b, b.content, ()))


def diff_values(a: Any, b: Any) -> list[Change]:
    """diff() for any two values (scalars, containers, dataclasses)."""
    return list(diff_shapes(*split(a, "sharded"), *split(b, "sharded"), ()))


def diff_shapes(
    a: Any,
    ca: Content,
    b: Any,
    cb: Content,
    path: tuple,
) -> Iterator[Change]:
    if a.id == b.id:
        return
    kind = container_kind(a)
    if kind is None or kind is not container_kind(b):
        yield Change(path, "changed", join(a, ca), join(b, cb))
        return
    xa, ca = children_of(a, ca)
    xb, cb = children_of(b, cb)
    yield from (diff_lists if kind is list else diff_keyed)(xa, ca, xb, cb, path)


def diff_keyed(
    xa: dict,
    ca: Content,
    xb: dict,
    cb: Content,
    path: tuple,
) -> Iterator[Change]:
    for k in [*xa, *(k for k in xb if k not in xa)]:
        if k not in xb:
            yield Change((*path, k), "removed", old=join(xa[k], ca))
        elif k not in xa:
            yield Change((*path, k), "added", new=join(xb[k], cb))
        else:
            yield from diff_shapes(xa[k], ca, xb[k], cb, (*path, k))


def diff_lists(
    xa: list,
    ca: Content,
    xb: list,
    cb: Content,
    path: tuple,
) -> Iterator[Change]:
    matcher = SequenceMatcher(
        None, [s.id for s in xa], [s.id for s in xb], autojunk=False
    )
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        paired = min(i2 - i1, j2 - j1) if tag == "replace" else 0
        for n in range(paired):
            yield from diff_shapes(xa[i1 + n], ca, xb[j1 + n], cb, (*path, j1 + n))
        for i in range(i1 + paired, i2):
            yield Change((*path, i), "removed", old=join(xa[i], ca))
        for j in range(j1 + paired, j2):
            yield Change((*path, j), "added", new=join(xb[j], cb))


def format_path(path: tuple) -> str:
    return (
        "".join(f"[{k}]" if isinstance(k, int) else f".{k}" for k in path).lstrip(".")
        or "<root>"
    )


def format_changes(changes: Iterable[Change]) -> str:
    def line(c: Change) -> str:
        if c.op == "added":
            return f"+ {format_path(c.path)}: {c.new!r}"
        if c.op == "removed":
            return f"- {format_path(c.path)}: {c.old!r}"
        return f"~ {format_path(c.path)}: {c.old!r} -> {c.new!r}"

    return "\n".join(map(line, changes))


# ===================================================================
# JSON and display
# ===================================================================


def encode_dataclass(value: Any) -> dict[str, Any]:
    """json `default` hook: dataclass instances become JSON objects."""
    if is_instance(value):
        return {f.name: getattr(value, f.name) for f in fields(value)}
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def json_to_dict(json_path: str) -> Any:
    with open(json_path, "r") as f:
        return json.load(f)


def store_to_json(
    store: Store,
    indent: int | None = None,
    width: int = 88,
) -> str:
    """Serialize store values, representing dataclasses as JSON objects.

    Compact single-line JSON by default; pass `indent` for the
    human-readable layout of `format_json`.
    """
    data = store_value(store)
    if indent is None:
        return json.dumps(data, default=encode_dataclass)
    return format_json(data, indent=indent, width=width)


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


def ref_counts(shape: Any) -> dict[str, int]:
    """How many times each content key is pointed at (not counting shards)."""
    if isinstance(shape, Store):
        return {}
    if isinstance(shape, Ref):
        return {shape.key: 1}
    counts: dict[str, int] = {}
    for kid in kids(shape):
        for k, n in ref_counts(kid).items():
            counts[k] = counts.get(k, 0) + n
    return counts


def show(store: Store, values: bool = True, references: bool = True) -> str:
    """Draw a store's structure as a tree.

    Stores show their mode, short id and counts; refs show their content key
    (and the value, if `values`). With `references`, each store's content
    table follows the tree: key, value, and how many places point at it
    (unused content, awaiting gc, shows ×0).
    """

    def header(s: Store) -> str:
        return (
            f"Store[{s.mode}] #{s.id[:7]} ({len(s)} entries, {len(s.content)} leaves)"
        )

    def name(key: Any) -> str:
        return f"[{key}]" if isinstance(key, int) else str(key)

    def label(shape: Any, content: Content) -> str:
        if isinstance(shape, Store):
            return header(shape)
        if isinstance(shape, Ref):
            shown = f" = {content[shape.key]!r}" if values else ""
            return f"→ {shape.key[:6]}{shown}"
        return shape.kind.__name__

    def walk(shape: Any, content: Content, prefix: str) -> Iterator[str]:
        if isinstance(shape, Ref):
            return
        structure, content = children_of(shape, content)  # a shard owns its leaves
        items = entries(structure)
        for i, (key, child) in enumerate(items):
            last = i == len(items) - 1
            yield f"{prefix}{'└── ' if last else '├── '}{name(key)}: {label(child, content)}"
            yield from walk(child, content, prefix + ("    " if last else "│   "))

    def tables(s: Store, path: str) -> Iterator[str]:
        counts = ref_counts(Node(s.kind, s.structure))
        yield ""
        yield f"references in {path} ({len(s.content)}):"
        if not s.content:
            yield "  (none)"
        width = max((len(repr(v)) for v in s.content.values()), default=0)
        for key, value in s.content.items():
            shown = f" = {value!r:<{width}}" if values else ""
            yield f"  {key[:6]}{shown}  ×{counts.get(key, 0)}"
        for key, shard in s.shards().items():
            yield from tables(
                shard, f"{path}{name(key) if isinstance(key, int) else '.' + key}"
            )

    lines = [header(store), *walk(store, store.content, "")]
    if references:
        lines += tables(store, "<base>")
    return "\n".join(lines)
