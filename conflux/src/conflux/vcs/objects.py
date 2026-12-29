"""Content-addressed objects: blobs, instances, changes, and commits.

The objects are a fancy_types directory store (`fancy_types.store`): each is
kept once, under its id, as `kind + b"\\0" + body`, and checked against its
id whenever it's read:

    blob      A file's bytes.
    instance  A snapshot of files: path -> blob id. Its id depends only on
              the files, so one instance can be reached by many histories.
    change    One edit to the files (a `fancy_types.change.Change`), kept as
              the core's change body, so its id is the change's own digest.
    commit    Links an instance to the history that makes it: the parent
              commits plus the changes this commit adds.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from fancy_types.change import Change
from fancy_types.hashing import (
    canonical,
    hex_of,
    is_digest,
    object_id,
    recipe_of,
    short_of,
)
from fancy_types.store import Store, dir_store

Id = str
"""The digest that names an object (`fb1:<64 hex>`)."""

Files = Mapping[str, Id]
"""A snapshot's files: posix path -> blob id."""

KINDS = ("blob", "instance", "change", "commit", "state")


class MissingObject(KeyError):
    """An object id that isn't in the store."""


class CorruptObject(ValueError):
    """An object whose content doesn't match its id or kind."""


@dataclass(frozen=True)
class Commit:
    """A point in history: an instance and the history that makes it.

    Attributes:
        instance: The id of the files this commit holds.
        parents: The commits this one follows. Two or more for a merge.
        changes: The ids of the changes this commit adds to its parents'
            history, in apply order. Empty for a merge, whose history is the
            union of its parents'.
        author: Who made the commit.
        time: When, in seconds since the epoch.
        message: What the commit is for.
    """

    instance: Id
    parents: tuple[Id, ...] = ()
    changes: tuple[Id, ...] = ()
    author: str = ""
    time: int = 0
    message: str = ""

    @property
    def subject(self) -> str:
        """The message's first line."""
        return subject_of(self.message)


def subject_of(message: str) -> str:
    """A message's first line ("" for none)."""
    return message.splitlines()[0] if message else ""


# ===================================================================
# Encoding
# ===================================================================


def instance_body(files: Files) -> bytes:
    return canonical(dict(files))


def change_body(change: Change) -> bytes:
    return change.body()


def commit_body(commit: Commit) -> bytes:
    return canonical(
        {
            "instance": commit.instance,
            "parents": list(commit.parents),
            "changes": list(commit.changes),
            "author": commit.author,
            "time": commit.time,
            "message": commit.message,
        }
    )


def parse_change(body: bytes) -> Change:
    return Change.of_body(body)


def parse_commit(body: bytes) -> Commit:
    data = json.loads(body)
    return Commit(
        instance=data["instance"],
        parents=tuple(data["parents"]),
        changes=tuple(data["changes"]),
        author=data["author"],
        time=data["time"],
        message=data["message"],
    )


def instance_id(files: Files) -> Id:
    """Returns the id an instance of `files` has, without storing it."""
    return object_id("instance", instance_body(files))


def blob_id(data: bytes) -> Id:
    """Returns the id a blob of `data` has, without storing it."""
    return object_id("blob", data)


# ===================================================================
# Store
# ===================================================================


def object_path(objects: Path, oid: Id) -> Path:
    """Where an object is kept: `objects/<recipe>/<2 hex>/<62 hex>`.

    Raises:
        ValueError: If `oid` isn't a digest.
    """
    digits = hex_of(oid)
    return objects / recipe_of(oid) / digits[:2] / digits[2:]


@lru_cache(maxsize=64)
def store_at(objects: Path) -> Store:
    """The store whose objects are in `objects`, a repository's `objects/`."""
    return dir_store(objects.parent)


def has_object(objects: Path, oid: Id) -> bool:
    return is_digest(oid) and store_at(objects).has(oid)


def write_raw(objects: Path, oid: Id, raw: bytes) -> Id:
    """Stores raw object bytes (`kind + b"\\0" + body`) under `oid`.

    Raises:
        CorruptObject: If they aren't an object, or aren't the one `oid` names.
    """
    kind, separator, body = raw.partition(b"\0")
    if not separator:
        raise CorruptObject(f"{short_of(oid)}: not an object")
    return write_object(objects, oid, kind.decode(errors="replace"), body)


def read_raw(objects: Path, oid: Id) -> bytes:
    kind, body = read_object(objects, oid)
    return kind.encode() + b"\0" + body


def write_object(objects: Path, oid: Id, kind: str, body: bytes) -> Id:
    """Stores an object under `oid`. Existing ones are left alone: an id
    always names the same content.

    Raises:
        CorruptObject: If `oid` isn't the object's id, or the kind is bad.
    """
    try:
        made = store_at(objects).put(body, kind)
    except ValueError as error:
        raise CorruptObject(f"{short_of(oid)}: {error}") from None
    if made != oid:
        raise CorruptObject(f"{short_of(oid)} isn't the id of that {kind}")
    return oid


def read_object(objects: Path, oid: Id) -> tuple[str, bytes]:
    """Returns an object's kind and body.

    Raises:
        MissingObject: If there's no object with that id.
        CorruptObject: If what's kept under it isn't it.
    """
    if not is_digest(oid):
        raise MissingObject(oid)
    try:
        found = store_at(objects).get(oid)
    except ValueError as error:
        raise CorruptObject(str(error)) from None
    if found is None:
        raise MissingObject(oid)
    return found


def read_kind(objects: Path, oid: Id, kind: str) -> bytes:
    """Returns the body of an object that must be of `kind`.

    Raises:
        MissingObject: If there's no object with that id.
        CorruptObject: If it's another kind.
    """
    found, body = read_object(objects, oid)
    if found != kind:
        raise CorruptObject(f"{short_of(oid)} is a {found}, not a {kind}")
    return body


def iter_objects(objects: Path) -> Iterator[Id]:
    """Yields the id of every stored object, sorted."""
    yield from sorted(store_at(objects).digests())


def fans_of(objects: Path) -> Iterator[tuple[str, Path]]:
    """Each recipe's two-hex-digit folders, with the recipe's name."""
    if not objects.is_dir():
        return
    for recipe in sorted(objects.iterdir()):
        if recipe.is_dir():
            for fan in sorted(recipe.iterdir()):
                if fan.is_dir() and len(fan.name) == 2:
                    yield recipe.name, fan


def find_prefix(objects: Path, prefix: str) -> list[Id]:
    """Returns the ids whose hex digits start with `prefix` (at least 4
    hex digits, optionally after a recipe: "9f2c" or "fb1:9f2c")."""
    recipe, _, digits = prefix.lower().rpartition(":")
    if len(digits) < 4 or any(c not in "0123456789abcdef" for c in digits):
        return []
    found = []
    for name, fan in fans_of(objects):
        if fan.name != digits[:2] or (recipe and name != recipe):
            continue
        found.extend(
            f"{name}:{fan.name}{item.name}"
            for item in fan.iterdir()
            if (fan.name + item.name).startswith(digits) and "." not in item.name
        )
    return sorted(found)


# ===================================================================
# Typed objects
# ===================================================================


def save_blob(objects: Path, data: bytes) -> Id:
    return write_object(objects, blob_id(data), "blob", data)


def load_blob(objects: Path, oid: Id) -> bytes:
    return read_kind(objects, oid, "blob")


def save_instance(objects: Path, files: Files) -> Id:
    """Stores an instance of files whose blobs are already stored."""
    return write_object(objects, instance_id(files), "instance", instance_body(files))


def load_instance(objects: Path, oid: Id) -> dict[str, Id]:
    return json.loads(read_kind(objects, oid, "instance"))


def save_change(objects: Path, change: Change) -> Id:
    return store_at(objects).put_change(change)


def load_change(objects: Path, oid: Id) -> Change:
    """Loads a change (checked against its id as it's read).

    Raises:
        MissingObject: If there's no object with that id.
        CorruptObject: If it isn't a change.
    """
    read_kind(objects, oid, "change")
    try:
        return store_at(objects).get_change(oid)
    except ValueError as error:
        raise CorruptObject(str(error)) from None


def save_commit(objects: Path, commit: Commit) -> Id:
    body = commit_body(commit)
    return write_object(objects, object_id("commit", body), "commit", body)


def load_commit(objects: Path, oid: Id) -> Commit:
    return parse_commit(read_kind(objects, oid, "commit"))


def object_links(objects: Path, oid: Id) -> list[Id]:
    """Returns the ids an object refers to (parents first for commits)."""
    kind, body = read_object(objects, oid)
    if kind == "commit":
        commit = parse_commit(body)
        return [*commit.parents, *commit.changes, commit.instance]
    if kind == "instance":
        return sorted(set(json.loads(body).values()))
    return []
