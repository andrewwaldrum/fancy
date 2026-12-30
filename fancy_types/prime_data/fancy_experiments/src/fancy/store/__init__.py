"""Store: values broken down into a hashed, comparable, serializable structure.

A value (dicts and lists nested to any depth, dataclasses, scalar leaves)
becomes a Store: a shape of Refs, Nodes and nested Stores, plus a content
table holding each leaf value once, by id. Every part has a Merkle id, so
equal ids mean equal data and comparisons skip whatever is equal.

Modules, one concern each, lowest first:

    encoding   canonical bytes, ids, leaf objects, kind names
    model      the types (Ref, Node, Store, ...) and reading values back
    build      values -> Stores (`to_store`, `split`), unified or sharded
    ops        updates: Store -> new Store (`assoc`, `dissoc`, `gc`, ...)
    serial     Stores <-> objects, and single-dict archives
    diff       changes between two stores or values
    display    `show` trees, and readable JSON

Everything is immutable. Everything public is importable from here.

Requires Python 3.10+.
"""

import sys

if sys.version_info < (3, 10):
    raise ImportError(f"store requires Python 3.10+, running {sys.version.split()[0]}")

from .build import is_container, is_instance, split, to_store
from .diff import Change, diff, diff_shapes, diff_values, format_change, format_changes
from .display import (
    encode_dataclass,
    format_json,
    json_to_dict,
    show,
    store_to_json,
)
from .encoding import (
    Id,
    Leaf,
    Object,
    Objects,
    canonical,
    digest,
    kind_name,
    kind_type,
    leaf_id,
    leaf_object,
    leaf_value,
)
from .model import (
    EMPTY,
    MODES,
    Children,
    Container,
    Content,
    Key,
    Kind,
    Mode,
    Node,
    Ref,
    Shape,
    Store,
    freeze,
    join,
    own_refs,
    ref_ids,
    store_value,
    union,
)
from .ops import (
    append,
    assoc,
    dissoc,
    extend,
    gc,
    merge,
    refs,
    shards,
    update,
    with_mode,
)
from .serial import (
    Getter,
    archive,
    bad_objects,
    from_objects,
    iter_objects,
    make_archive,
    object_children,
    to_objects,
    unarchive,
    value_from_objects,
)
