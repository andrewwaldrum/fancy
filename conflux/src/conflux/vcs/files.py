"""The files CRDT: a tree of files that changes edit line by line.

A tree maps paths to file states. A text file is a sequence of lines, each
with a stable id; deleted lines stay as tombstones so later edits can still
anchor to them. Ids come from the change that inserted the line (its digest
plus a counter), so they are the same on every replica and need nothing in
the payload.

A change's payload is JSON: `{"files": {path: [op, ...]}}`, with ops

    ["create"]                    the file exists, as text
    ["remove"]                    the file doesn't exist
    ["binary", base64]            the file is these bytes
    ["delete", [line_id, ...]]    tombstone these lines
    ["insert", anchor, [text]]    insert lines after `anchor` (None: start)
    ["insert", anchor, [text], [line_id]]
                                  the same, with the lines' ids given: a line
                                  whose id is already in the file is kept
                                  where it is, and the lines after it follow
                                  it. Squashes use this to keep line
                                  identity (see squash.py).

Every op but "remove" also makes the file exist. Applied in one total order,
concurrent edits never conflict:

    - Edits to different lines both land.
    - Lines inserted after the same anchor all land; the insert applied
      later comes first.
    - Concurrent replacements of the same line keep both new lines.
    - Removing a file and editing it: whichever applies later wins.
    - Binary files are replaced whole: whichever applies later wins.

Inserts anchor to lines from earlier changes, so a history must apply in an
order that puts each change after the changes it saw (any order that sorts
by clock first does).
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from itertools import count
from typing import Any, NamedTuple

from fancy_types.change import Change
from fancy_types.hashing import short_of

LineId = str
Op = list  # [name, *args], JSON
FileOps = list[Op]
Edit = dict[str, Any]  # {"files": {path: FileOps}}

ID_LENGTH = 20  # hex digits of the change digest in a line id


class UnknownLine(LookupError):
    """An edit anchors to a line that isn't in the file.

    The history is missing a change, or its order puts a change before one
    it depends on.
    """


class Line(NamedTuple):
    id: LineId
    text: str
    alive: bool = True


@dataclass(frozen=True)
class FileState:
    """One file in a tree.

    Attributes:
        exists: Whether the file is present.
        lines: Every line ever inserted, in order, with tombstones.
        data: The file's bytes if it's binary; None for text.
    """

    exists: bool = False
    lines: tuple[Line, ...] = ()
    data: bytes | None = None


Tree = Mapping[str, FileState]
"""Paths to file states, including removed files."""

ABSENT = FileState()


# ===================================================================
# Content
# ===================================================================


def as_text(data: bytes) -> str | None:
    """Returns `data` as text, or None if it's binary."""
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def split_lines(text: str) -> list[str]:
    """Splits text into lines that keep their endings, so joining them
    gives back the text exactly."""
    return text.splitlines(keepends=True)


def live_lines(state: FileState) -> list[Line]:
    return [line for line in state.lines if line.alive]


def content(state: FileState) -> bytes:
    """Returns a file's bytes."""
    if state.data is not None:
        return state.data
    return "".join(line.text for line in live_lines(state)).encode()


def render(tree: Tree) -> dict[str, bytes]:
    """Returns the files a tree holds: path -> bytes, for existing files."""
    return {
        path: content(state) for path, state in sorted(tree.items()) if state.exists
    }


# ===================================================================
# Applying changes
# ===================================================================


def encode_edit(edit: Edit) -> bytes:
    return json.dumps(edit, sort_keys=True, separators=(",", ":")).encode()


def decode_edit(payload: bytes) -> Edit:
    return json.loads(payload)


def line_change(line_id: LineId) -> str:
    """The digest prefix of the change that first wrote a line."""
    return line_id.split(".", 1)[0]


def touched(change: Change) -> set[str]:
    """Returns the paths a change edits."""
    return set(decode_edit(change.payload)["files"])


def as_text_file(state: FileState) -> FileState:
    return replace(state, exists=True, data=None)


def index_of(lines: tuple[Line, ...], line_id: LineId) -> int:
    for i, line in enumerate(lines):
        if line.id == line_id:
            return i
    raise UnknownLine(line_id)


def insert_with_ids(
    lines: tuple[Line, ...],
    anchor: LineId | None,
    texts: list[str],
    ids: list[LineId],
) -> tuple[Line, ...]:
    """Inserts lines with given ids as a chain after `anchor`.

    Each line goes right after the one before it in the chain. A line whose
    id is already present stays where it is and the chain continues from
    it, so applying the same insert twice changes nothing.
    """
    known = {line.id for line in lines}
    for line_id, text in zip(ids, texts, strict=True):
        if line_id not in known:
            at = 0 if anchor is None else index_of(lines, anchor) + 1
            lines = lines[:at] + (Line(line_id, text),) + lines[at:]
            known.add(line_id)
        anchor = line_id
    return lines


def apply_op(state: FileState, op: Op, new_ids: Iterator[LineId]) -> FileState:
    """Returns a file state after one op. `new_ids` names inserted lines."""
    name, *args = op
    if name == "create":
        return as_text_file(state)
    if name == "remove":
        return replace(state, exists=False)
    if name == "binary":
        return replace(state, exists=True, data=base64.b64decode(args[0]))
    if name == "delete":
        dead = set(args[0])
        lines = tuple(
            line._replace(alive=False) if line.id in dead else line
            for line in state.lines
        )
        return replace(as_text_file(state), lines=lines)
    if name == "insert" and len(args) == 3:
        return replace(as_text_file(state), lines=insert_with_ids(state.lines, *args))
    if name == "insert":
        anchor, texts = args
        at = 0 if anchor is None else index_of(state.lines, anchor) + 1
        new = tuple(Line(next(new_ids), text) for text in texts)
        lines = state.lines[:at] + new + state.lines[at:]
        return replace(as_text_file(state), lines=lines)
    raise ValueError(f"unknown file op: {name!r}")


def apply_change(tree: Tree, change: Change) -> Tree:
    """Returns a tree after one change: the replay step for histories."""
    prefix = short_of(change.digest(), ID_LENGTH)
    new_ids = (f"{prefix}.{n}" for n in count())
    files = decode_edit(change.payload)["files"]
    edited = {}
    for path in sorted(files):  # sorted, so ids are assigned the same way
        state = tree.get(path, ABSENT)
        for op in files[path]:
            state = apply_op(state, op, new_ids)
        edited[path] = state
    return {**tree, **edited}


# ===================================================================
# Making changes: the ops that turn a tree into given files
# ===================================================================


def line_ops(old: list[Line], new: list[str]) -> FileOps:
    """Returns the ops that turn live lines `old` into texts `new`."""
    matcher = SequenceMatcher(None, [line.text for line in old], new, autojunk=False)
    ops: FileOps = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("delete", "replace"):
            ops.append(["delete", [line.id for line in old[i1:i2]]])
        if tag in ("insert", "replace"):
            anchor = old[i1 - 1].id if i1 else None
            ops.append(["insert", anchor, new[j1:j2]])
    return ops


def file_ops(state: FileState, data: bytes | None) -> FileOps:
    """Returns the ops that turn a file state into `data` (None: absent)."""
    if data is None:
        return [["remove"]] if state.exists else []
    text = as_text(data)
    live = live_lines(state) if state.data is None else []
    if text is None:
        if state.exists and state.data == data:
            return []
        dead = [line.id for line in live_lines(state)]
        delete = [["delete", dead]] if dead else []
        return [*delete, ["binary", base64.b64encode(data).decode()]]
    ops = line_ops(live, split_lines(text))
    if state.exists and state.data is None:
        return ops
    return [["create"], *ops]


def tree_edit(tree: Tree, files: Mapping[str, bytes]) -> Edit | None:
    """Returns the edit that turns `tree` into exactly `files`, or None if
    it already holds them."""
    paths = sorted(set(files) | {p for p, s in tree.items() if s.exists})
    edits = {
        path: ops
        for path in paths
        if (ops := file_ops(tree.get(path, ABSENT), files.get(path)))
    }
    return {"files": edits} if edits else None
