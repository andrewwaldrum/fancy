"""Content-addressed objects: blobs, instances, changes, and commits.

The objects are a fancy_types pack store (`fancy_types.store`), in
`objects/packs/<n>.pack`: each is appended once, under its id, as
`kind + b"\\0" + body`, and checked against its id whenever it's read.
Content is hashed as bytes (fb1), and structured content as a JSON value
(fj1):

    blob      fb1  A file's bytes.
    change    fb1  One edit to the files (a `fancy_types.change.Change`),
                   kept as the core's change body, so its id is the
                   change's own hash.
    instance  fj1  A snapshot of files: path -> blob id. Its id depends
                   only on the files, so one instance can be reached by
                   many histories.
    commit    fj1  Links an instance to the history that makes it: the
                   parent commits plus the changes this commit adds.
    state     fj1  A repository's state, for the journal (journal.py).
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from fancy_types.change import Change
from fancy_types.hashing import is_hash, json_hash, object_id, short_of
from fancy_types.store import Store, pack_store

Id = str
"""The hash that names an object (`fb1:<64 hex>` or `fj1:<64 hex>`)."""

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


def commit_value(commit: Commit) -> dict:
    return {
        "instance": commit.instance,
        "parents": list(commit.parents),
        "changes": list(commit.changes),
        "author": commit.author,
        "time": commit.time,
        "message": commit.message,
    }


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
    return json_hash(dict(files), "instance")


def blob_id(data: bytes) -> Id:
    """Returns the id a blob of `data` has, without storing it."""
    return object_id("blob", data)


# ===================================================================
# Store
# ===================================================================


@lru_cache(maxsize=64)
def store_at(objects: Path) -> Store:
    """The store in `objects`, a repository's `objects/`: opened once per
    process, so its packs are indexed once."""
    return pack_store(objects)


def has_object(objects: Path, oid: Id) -> bool:
    return is_hash(oid) and store_at(objects).has_object(oid)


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

    An fj1 object's body is a JSON value's canonical text: it is put as
    that value.

    Raises:
        CorruptObject: If `oid` isn't the object's id, or the kind is bad.
    """
    store = store_at(objects)
    try:
        if oid.startswith("fj1:"):
            made = store.put_value(json.loads(body), kind)
        else:
            made = store.put_object(body, kind)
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
    if not is_hash(oid):
        raise MissingObject(oid)
    try:
        found = store_at(objects).get_object(oid)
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
    yield from sorted(store_at(objects).hashes())


def find_prefix(objects: Path, prefix: str) -> list[Id]:
    """Returns the ids whose hex digits start with `prefix` (at least 4
    hex digits, optionally after a recipe: "9f2c" or "fb1:9f2c")."""
    recipe, _, digits = prefix.lower().rpartition(":")
    if len(digits) < 4 or any(c not in "0123456789abcdef" for c in digits):
        return []
    return sorted(
        oid
        for oid in store_at(objects).hashes()
        if oid.split(":")[1].startswith(digits)
        and (not recipe or oid.startswith(recipe + ":"))
    )


# ===================================================================
# Typed objects
# ===================================================================


def save_value(objects: Path, value: object, kind: str) -> Id:
    """Stores a JSON value as an object of `kind` (fj1)."""
    return store_at(objects).put_value(value, kind)


def save_blob(objects: Path, data: bytes) -> Id:
    return write_object(objects, blob_id(data), "blob", data)


def load_blob(objects: Path, oid: Id) -> bytes:
    return read_kind(objects, oid, "blob")


def save_instance(objects: Path, files: Files) -> Id:
    """Stores an instance of files whose blobs are already stored."""
    return save_value(objects, dict(files), "instance")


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
    return save_value(objects, commit_value(commit), "commit")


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
