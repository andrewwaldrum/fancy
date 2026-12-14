"""Content-addressed objects: blobs, instances, changes, and commits.

Every object is stored once, under its id, as `kind + b"\\0" + body`:

    blob      A file's bytes.
    instance  A snapshot of files: path -> blob id. Its id depends only on
              the files, so one instance can be reached by many histories.
    change    One edit to the files (a `conflux.cfdt.Change`). Its id is the
              change's own digest, so ids agree with the CRDT core.
    commit    Links an instance to the history that makes it: the parent
              commits plus the changes this commit adds.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from conflux.cfdt import Change

Id = str
"""The SHA-256 hex digest that names an object."""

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


# ===================================================================
# Encoding
# ===================================================================


def canonical(value: Any) -> bytes:
    """Returns the one byte encoding of a JSON value that ids are taken of."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def object_id(kind: str, body: bytes) -> Id:
    """Returns the id of an object: the hash of its kind and body."""
    return sha256(kind.encode() + b"\0" + body).hexdigest()


def instance_body(files: Files) -> bytes:
    return canonical(dict(files))


def change_body(change: Change) -> bytes:
    return canonical(
        {
            "clock": change.clock,
            "replica": change.replica,
            "payload": change.payload.decode(),
        }
    )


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
    data = json.loads(body)
    return Change(data["clock"], data["replica"], data["payload"].encode())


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
    return objects / oid[:2] / oid[2:]


def has_object(objects: Path, oid: Id) -> bool:
    return object_path(objects, oid).is_file()


def write_raw(objects: Path, oid: Id, raw: bytes) -> Id:
    """Stores raw object bytes under `oid`, atomically. Existing ones are
    left alone: an id always names the same content."""
    path = object_path(objects, oid)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_bytes(raw)
        tmp.replace(path)
    return oid


def read_raw(objects: Path, oid: Id) -> bytes:
    try:
        return object_path(objects, oid).read_bytes()
    except (FileNotFoundError, IsADirectoryError):
        raise MissingObject(oid) from None


def write_object(objects: Path, oid: Id, kind: str, body: bytes) -> Id:
    return write_raw(objects, oid, kind.encode() + b"\0" + body)


def read_object(objects: Path, oid: Id) -> tuple[str, bytes]:
    """Returns an object's kind and body.

    Raises:
        MissingObject: If there's no object with that id.
    """
    kind, _, body = read_raw(objects, oid).partition(b"\0")
    return kind.decode(), body


def read_kind(objects: Path, oid: Id, kind: str) -> bytes:
    """Returns the body of an object that must be of `kind`.

    Raises:
        MissingObject: If there's no object with that id.
        CorruptObject: If it's another kind.
    """
    found, body = read_object(objects, oid)
    if found != kind:
        raise CorruptObject(f"{oid[:12]} is a {found}, not a {kind}")
    return body


def iter_objects(objects: Path) -> Iterator[Id]:
    """Yields the id of every stored object."""
    if not objects.is_dir():
        return
    for fan in sorted(objects.iterdir()):
        if fan.is_dir() and len(fan.name) == 2:
            for item in sorted(fan.iterdir()):
                if not item.name.endswith(".tmp"):
                    yield fan.name + item.name


def find_prefix(objects: Path, prefix: str) -> list[Id]:
    """Returns the ids that start with `prefix` (at least 4 hex digits)."""
    prefix = prefix.lower()
    if len(prefix) < 4 or any(c not in "0123456789abcdef" for c in prefix):
        return []
    fan = objects / prefix[:2]
    if not fan.is_dir():
        return []
    return sorted(
        prefix[:2] + item.name
        for item in fan.iterdir()
        if (prefix[:2] + item.name).startswith(prefix) and "." not in item.name
    )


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
    return write_object(objects, change.digest(), "change", change_body(change))


def load_change(objects: Path, oid: Id) -> Change:
    """Loads a change, checking it still hashes to its id.

    Raises:
        CorruptObject: If it doesn't.
    """
    change = parse_change(read_kind(objects, oid, "change"))
    if change.digest() != oid:
        raise CorruptObject(f"change {oid[:12]} doesn't match its id")
    return change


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
