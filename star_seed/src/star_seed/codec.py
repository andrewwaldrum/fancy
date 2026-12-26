"""Codec: each kind of effect in a fixed, compact form, and a change as one
line of text.

An effect is a list: its kind, then its fields in order (effects.py). The
kinds are known, so each has an Opcode: one letter, and a type for each
field. A payload is the letter, then each field in its shortest exact form,
separated by spaces:

    ["move","bot-1.5",38.875,8.078125,39.65625,"home"]    JSON: 50 bytes
    m bot-1.5 2488 517 2538 h                             here: 25 bytes

Positions sit on the 1/64 grid (motion.QUANTUM), so they're written as
whole sixty-fourths, and a task is one letter. Every peer applies the
effect decoded from the payload (not the one it wrote), so all of them
apply exactly the same thing. A payload that can't be read decodes to an
effect no rule knows, which changes nothing.

A change is one line, in stores and in sync batches:

    <clock> <replica> <payload>          8401 bot-1 m bot-1.5 2488 517 2538 h

Older stores hold JSON: JSON-list payloads and JSON-object lines are
still read.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fancy_types.change import Change, change_from_json

from .motion import QUANTUM

Effect = list
UNREADABLE: Effect = ["unreadable"]
"""What a payload that can't be read decodes to: no rule applies it."""


@dataclass(frozen=True)
class Field:
    """How one field of an effect is written and read back."""

    write: Callable[[Any], str]
    read: Callable[[str], Any]


def write_name(value: Any) -> str:
    """A name or key as it is: it must be text, non-empty, without spaces."""
    if not isinstance(value, str) or not value or " " in value or "\n" in value:
        raise ValueError(f"not a name: {value!r}")
    return value


def write_int(value: Any) -> str:
    if type(value) is not int:
        raise ValueError(f"not an int: {value!r}")
    return str(value)


def write_sixtyfourths(value: Any) -> str:
    """A coordinate on the 1/64 grid, as whole sixty-fourths."""
    scaled = value * QUANTUM
    if type(value) not in (int, float) or scaled != int(scaled):
        raise ValueError(f"not on the 1/{QUANTUM} grid: {value!r}")
    return str(int(scaled))


def read_sixtyfourths(text: str) -> float:
    return int(text) / QUANTUM


TASK_LETTERS = {
    "seek": "s",
    "mine": "m",
    "forage": "f",
    "pick": "p",
    "dig": "d",
    "home": "h",
    "roam": "r",
    "charge": "c",
    "courier": "v",
    "build": "b",
}
TASKS_BY_LETTER = {letter: task for task, letter in TASK_LETTERS.items()}

NAME = Field(write_name, str)
INT = Field(write_int, int)
AT = Field(write_sixtyfourths, read_sixtyfourths)
TASK = Field(TASK_LETTERS.__getitem__, TASKS_BY_LETTER.__getitem__)


@dataclass(frozen=True)
class Opcode:
    """One kind of effect: its letter, and its fields in order."""

    kind: str
    letter: str
    fields: tuple[Field, ...]


OPCODES = (
    Opcode("found", "f", (NAME, INT, INT, INT)),  # owner, cube
    Opcode("spawn", "s", (NAME, NAME, AT, AT, AT)),  # drone, owner, point
    Opcode("move", "m", (NAME, AT, AT, AT, TASK)),  # drone, point, task
    Opcode("strike", "k", (NAME, NAME, TASK)),  # drone, cell key, task
    Opcode("build", "b", (NAME, NAME)),  # owner, new drone
    Opcode("pulse", "p", (NAME,)),  # owner
    Opcode("erect", "e", (NAME, NAME, NAME, INT, INT, INT)),  # drone, kind, id, cube
    Opcode("wire", "w", (NAME, NAME, NAME)),  # drone, one end, the other
    Opcode("charge", "c", (NAME, NAME, INT)),  # carrier, source, power
    Opcode("share", "h", (NAME, NAME, INT)),  # drone, target, power
    Opcode("order", "o", (NAME, NAME, NAME)),  # owner, factory, part
    Opcode("fit", "t", (NAME, NAME, NAME)),  # owner, drone, add-on
    Opcode("raise", "r", (NAME,)),  # owner
    Opcode("deposit", "d", (NAME,)),  # carrier
    Opcode("launch", "l", (NAME, AT, AT, AT, INT)),  # ship, point, yaw
    Opcode("fly", "y", (NAME, AT, AT, AT, INT)),  # ship, point, yaw
    Opcode("blast", "x", (NAME, AT, AT, AT, INT)),  # ship, point, tick
)
BY_KIND = {op.kind: op for op in OPCODES}
BY_LETTER = {op.letter: op for op in OPCODES}


def encode_effect(effect: Effect) -> bytes:
    """An effect's payload.

    Raises:
        ValueError: If the kind is unknown, or a field doesn't fit its type
            (a bug in whoever made the effect).
    """
    kind, *values = effect
    op = BY_KIND.get(kind)
    if op is None:
        raise ValueError(f"unknown effect: {kind!r}")
    if len(values) != len(op.fields):
        raise ValueError(f"{kind} takes {len(op.fields)} fields, got {len(values)}")
    try:
        words = [field.write(value) for field, value in zip(op.fields, values)]
    except KeyError as error:
        raise ValueError(f"{kind}: unknown value {error}") from None
    return " ".join([op.letter, *words]).encode()


def decode_effect(payload: bytes) -> Effect:
    """The effect in a payload; UNREADABLE if it can't be read."""
    if payload.startswith(b"["):
        return decode_json_effect(payload)
    try:
        letter, *words = payload.decode().split(" ")
        op = BY_LETTER[letter]
        if len(words) != len(op.fields):
            return UNREADABLE
        return [op.kind, *(field.read(w) for field, w in zip(op.fields, words))]
    except (ValueError, KeyError, UnicodeDecodeError):
        return UNREADABLE


def decode_json_effect(payload: bytes) -> Effect:
    """An older store's payload, a JSON list."""
    try:
        effect = json.loads(payload)
    except ValueError:
        return UNREADABLE
    return effect if isinstance(effect, list) and effect else UNREADABLE


# ===================================================================
# Changes as lines
# ===================================================================


def change_line(change: Change) -> str:
    """A change as one line (without the newline).

    Raises:
        ValueError: If the replica name has a space, or the change covers
            others (the game never squashes).
    """
    if change.covers:
        raise ValueError("the game's changes never cover others")
    return f"{change.clock} {write_name(change.replica)} {change.payload.decode()}"


def change_of_line(line: str) -> Change:
    """A change from its line (an older store's JSON object too).

    Raises:
        ValueError: If the line is malformed.
    """
    if line.startswith("{"):
        try:
            return change_from_json(json.loads(line))
        except (KeyError, TypeError, AttributeError) as error:
            raise ValueError(f"malformed change: {error}") from None
    clock, replica, payload = line.split(" ", 2)
    return Change(int(clock), replica, payload.encode())
