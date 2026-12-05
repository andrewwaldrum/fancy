"""Display: drawing stores as trees, and JSON text for people."""

import json
from collections import Counter
from typing import Any, Callable, Iterator

from .build import is_instance
from .model import Content, Key, Ref, Shape, Store, content_of, own_refs, store_value
from .ops import shards

# ===================================================================
# JSON
# ===================================================================


def encode_dataclass(value: Any) -> dict[str, Any]:
    """json `default` hook: dataclass instances become JSON objects."""
    if is_instance(value):
        return {name: getattr(value, name) for name in value.__dataclass_fields__}
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def json_to_dict(json_path: str) -> Any:
    with open(json_path) as f:
        return json.load(f)


def store_to_json(store: Store, indent: int | None = None, width: int = 88) -> str:
    """A store's values as JSON (dataclasses become objects): compact by
    default, or the readable layout of `format_json` with `indent`."""
    data = store_value(store)
    if indent is None:
        return json.dumps(data, default=encode_dataclass)
    return format_json(data, indent=indent, width=width)


def format_json(
    value: Any,
    indent: int = 2,
    width: int = 88,
    default: Callable[[Any], Any] = encode_dataclass,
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
            keys = [f"{json.dumps(str(k))}: " for k in v]
            members = [
                inner + key + fmt(val, level + 1, len(inner) + len(key))
                for key, val in zip(keys, v.values())
            ]
            return "{\n" + ",\n".join(members) + "\n" + pad + "}"
        members = [inner + fmt(val, level + 1, len(inner)) for val in v]
        return "[\n" + ",\n".join(members) + "\n" + pad + "]"

    return fmt(value, 0, 0)


# ===================================================================
# Trees
# ===================================================================


def header(store: Store) -> str:
    return (
        f"Store[{store.mode}] #{store.id[:7]} "
        f"({len(store)} entries, {len(store.content)} leaves)"
    )


def key_name(key: Key) -> str:
    return f"[{key}]" if isinstance(key, int) else str(key)


def key_path(path: str, key: Key) -> str:
    return path + (key_name(key) if isinstance(key, int) else f".{key}")


def label(shape: Shape, content: Content, values: bool) -> str:
    if isinstance(shape, Store):
        return header(shape)
    if isinstance(shape, Ref):
        shown = f" = {content[shape.id]!r}" if values else ""
        return f"→ {shape.id[:6]}{shown}"
    return shape.kind.__name__


def tree_lines(
    shape: Shape, content: Content, prefix: str, values: bool
) -> Iterator[str]:
    """The branches under a shape, one line per child."""
    if isinstance(shape, Ref):
        return
    inner = content_of(shape, content)  # a shard owns its leaves
    items = list(shape.children.items())
    for i, (key, child) in enumerate(items):
        last = i == len(items) - 1
        branch, indent = ("└── ", "    ") if last else ("├── ", "│   ")
        yield f"{prefix}{branch}{key_name(key)}: {label(child, inner, values)}"
        yield from tree_lines(child, inner, prefix + indent, values)


def table_lines(store: Store, path: str, values: bool) -> Iterator[str]:
    """Each store's content: id, value, and how many places point at it
    (unused content, awaiting gc, shows ×0). Then each shard's."""
    counts = Counter(own_refs(store))
    width = max((len(repr(v)) for v in store.content.values()), default=0)
    yield ""
    yield f"references in {path} ({len(store.content)}):"
    if not store.content:
        yield "  (none)"
    for key, value in store.content.items():
        shown = f" = {value!r:<{width}}" if values else ""
        yield f"  {key[:6]}{shown}  ×{counts[key]}"
    for key, shard in shards(store).items():
        yield from table_lines(shard, key_path(path, key), values)


def show(store: Store, values: bool = True, references: bool = True) -> str:
    """Draw a store's structure as a tree.

    Stores show their mode, short id and counts; refs show their content id
    (and the value, if `values`). With `references`, each store's content
    table follows the tree.
    """
    lines = [header(store), *tree_lines(store, store.content, "", values)]
    if references:
        lines += table_lines(store, "<base>", values)
    return "\n".join(lines)
