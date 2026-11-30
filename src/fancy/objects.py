"""Persist Stores two ways:

- loose objects, git-like: one file per object at <dir>/ab/cdef..., named
  by its id. Writing a store skips any subtree whose root is already on
  disk (children are always written before their parent, so a present
  object means its whole subtree is present).
- archives: a store and every object it needs in one JSON file
  (gzip-compressed when the name ends in .gz).

Both use the objects from store.py, so a store moves between them without
being decoded: export_archive and import_archive work at the object level.
"""

import gzip
import json
from functools import lru_cache, partial
from pathlib import Path
from typing import Callable, Iterator

from .store import (
    Object,
    Objects,
    Store,
    archive,
    bad_objects,
    canonical,
    digest,
    from_objects,
    iter_objects,
    make_archive,
    object_children,
    unarchive,
    value_from_objects,
)


class MissingObject(KeyError):
    """An id with no object behind it."""


# ===================================================================
# Loose objects
# ===================================================================


def object_path(objdir: Path, oid: str) -> Path:
    return objdir / oid[:2] / oid[2:]


def has_object(objdir: Path, oid: str) -> bool:
    return object_path(objdir, oid).is_file()


def write_object(objdir: Path, oid: str, obj: Object) -> None:
    """Write once: an id always names the same bytes. Written to a temp
    file and renamed, so a crash never leaves a half-written object."""
    path = object_path(objdir, oid)
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(canonical(obj))
    tmp.replace(path)


def write_objects(
    objdir: Path, objects: Iterator[tuple[str, Object]] | Objects
) -> None:
    """Write (id, object) pairs in the order given (children first)."""
    for oid, obj in objects.items() if isinstance(objects, dict) else objects:
        write_object(objdir, oid, obj)


def read_object(objdir: Path, oid: str) -> Object:
    path = object_path(objdir, oid)
    if not path.is_file():
        raise MissingObject(oid)
    return json.loads(path.read_bytes())


def save_object(objdir: Path, obj: Object) -> str:
    oid = digest(obj)
    write_object(objdir, oid, obj)
    return oid


def save_store(objdir: Path, store: Store) -> str:
    """Write a store as loose objects, skipping what's already there."""
    write_objects(
        objdir, iter_objects(store, store.content, skip=partial(has_object, objdir))
    )
    return store.id


def load_store(objdir: Path, oid: str) -> Store:
    return from_objects(lru_cache(maxsize=None)(partial(read_object, objdir)), oid)


def load_value(objdir: Path, oid: str):
    """The value of any store, node or leaf object."""
    return value_from_objects(
        lru_cache(maxsize=None)(partial(read_object, objdir)), oid
    )


def copy_objects(
    src: Path,
    dst: Path,
    root: str,
    links: Callable[[Object], list[str]] = object_children,
) -> int:
    """Copy `root` and what it links to from one object dir to another,
    children first, skipping what `dst` already has. Returns the count copied."""
    copied = 0

    def visit(oid: str) -> None:
        nonlocal copied
        if has_object(dst, oid):
            return
        obj = read_object(src, oid)
        for child in links(obj):
            visit(child)
        write_object(dst, oid, obj)
        copied += 1

    visit(root)
    return copied


def reachable(objdir: Path, root: str) -> Objects:
    """Every object under `root`, children first, read without decoding
    into a Store."""
    found: Objects = {}

    def visit(oid: str) -> None:
        if oid in found:
            return
        obj = read_object(objdir, oid)
        for child in object_children(obj):
            visit(child)
        found[oid] = obj

    visit(root)
    return found


def verify_objects(objdir: Path, root: str) -> list[str]:
    """Ids under `root` whose files don't hash to their name."""
    return bad_objects(reachable(objdir, root))


# ===================================================================
# Archives (one file)
# ===================================================================


def dump_archive(data: Object, path: Path, indent: int | None = None) -> None:
    text = json.dumps(data, indent=indent, ensure_ascii=False).encode()
    path.write_bytes(gzip.compress(text, mtime=0) if path.suffix == ".gz" else text)


def load_archive_data(path: Path) -> Object:
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)


def write_archive(store: Store, path: Path, indent: int | None = None) -> str:
    dump_archive(archive(store), path, indent)
    return store.id


def read_archive(path: Path, verify: bool = True) -> Store:
    return unarchive(load_archive_data(path), verify)


def export_archive(
    objdir: Path, root: str, path: Path, indent: int | None = None
) -> None:
    """Loose objects under `root` -> one archive file."""
    dump_archive(make_archive(root, reachable(objdir, root)), path, indent)


def import_archive(objdir: Path, path: Path, verify: bool = True) -> str:
    """Archive file -> loose objects. Returns the root id."""
    data = load_archive_data(path)
    if verify and (bad := bad_objects(data["objects"])):
        raise ValueError(f"archive has {len(bad)} corrupt object(s), e.g. {bad[0]}")
    write_objects(objdir, data["objects"])
    return data["root"]
