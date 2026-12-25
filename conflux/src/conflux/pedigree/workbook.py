"""Workbook: the pedigree's quality state as CSV, to edit and read back.

One row per definition, one column per tag:

    name,kind,where,pedigree,note,Dev.Good,Tested.Unit
    pkg.core.helper,function,pkg/core.py:8,3f2a...,,1,1
    pkg.core.user,function,pkg/core.py:13,9c41...,,,1

A tag cell is 1 (the tag is set), 0 (it was cleared), or blank (it never
was). Open it in a spreadsheet, change cells, add a column for a new tag
("Review.Done"), and fill the note column to say why; then ingest it. Only
what differs from the store becomes events, on each row's `pedigree`: the
code as it was when the workbook was written, so a review of old code
stays with that code. A blank cell changes nothing (write 0 to clear a
tag), and name, kind, and where are only for reading.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from fancy_types.hashing import Hash

from . import store as st
from .store import Tag

FIXED = ("name", "kind", "where", "pedigree", "note")
STARTING_TAGS: tuple[Tag, ...] = ("Dev.Good", "Tested.Unit")
TRUE = frozenset({"1", "true", "yes", "y", "x"})
FALSE = frozenset({"0", "false", "no", "n"})
HASH = re.compile(r"^[0-9a-f]{64}$")

Cell = bool | None
"""A tag's value: set, cleared, or never set."""


@dataclass(frozen=True)
class Row:
    name: str
    kind: str
    where: str
    pedigree: Hash
    tags: Mapping[Tag, Cell] = field(default_factory=dict)
    note: str = ""


@dataclass(frozen=True)
class Edit:
    """A cell that differs from the store: an event to add."""

    name: str
    pedigree: Hash
    tag: Tag
    value: bool
    note: str = ""


# ===================================================================
# Writing
# ===================================================================


def cell_text(value: Cell) -> str:
    return "" if value is None else ("1" if value else "0")


def columns(rows: Iterable[Row], extra: Iterable[Tag] = STARTING_TAGS) -> list[Tag]:
    """The tag columns: the starting ones and every tag any row has."""
    return sorted({*extra, *(t for row in rows for t in row.tags)})


def write(rows: Sequence[Row], extra: Iterable[Tag] = STARTING_TAGS) -> str:
    """The rows as CSV text."""
    tags = columns(rows, extra)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([*FIXED, *tags])
    for row in rows:
        fixed = [row.name, row.kind, row.where, row.pedigree, row.note]
        writer.writerow([*fixed, *(cell_text(row.tags.get(t)) for t in tags)])
    return out.getvalue()


# ===================================================================
# Reading
# ===================================================================


def cell_value(text: str, where: str) -> Cell:
    """
    Raises:
        StoreError: If it isn't 1, 0, blank, or a word for one.
    """
    word = text.strip().lower()
    if not word:
        return None
    if word in TRUE:
        return True
    if word in FALSE:
        return False
    raise st.StoreError(f"{where}: {text!r} isn't 1, 0, or blank")


def read(text: str) -> list[Row]:
    """Rows from CSV text, as written by `write` and perhaps edited.

    Raises:
        StoreError: If a column is missing, a tag column isn't a tag, or a
            cell can't be read.
    """
    reader = csv.DictReader(io.StringIO(text))
    header = reader.fieldnames or []
    missing = [c for c in ("name", "pedigree") if c not in header]
    if missing:
        raise st.StoreError(f"the workbook has no {', '.join(missing)} column")
    tags = [st.check_tag(c.strip()) for c in header if c not in FIXED and c.strip()]
    rows = []
    for number, record in enumerate(reader, 2):
        digest = (record.get("pedigree") or "").strip()
        if not HASH.match(digest):
            raise st.StoreError(f"line {number}: {digest!r} isn't a pedigree")
        get = lambda c: (record.get(c) or "").strip()  # noqa: E731
        rows.append(
            Row(
                get("name"),
                get("kind"),
                get("where"),
                get("pedigree"),
                {t: cell_value(get(t), f"line {number}, {t}") for t in tags},
                get("note"),
            )
        )
    return rows


# ===================================================================
# Against the store
# ===================================================================


def current(pp: Path, digest: Hash) -> dict[Tag, bool]:
    return st.latest_tag_values(st.read_events(pp, digest))


def rows_of(
    pp: Path, names: Iterable[str], digests: Mapping[str, Hash], kinds, wheres
) -> list[Row]:
    """A row for each name: its pedigree and its tags in the store."""
    return [
        Row(n, kinds.get(n, ""), wheres.get(n, ""), digests[n], current(pp, digests[n]))
        for n in sorted(names)
    ]


def edits(pp: Path, rows: Iterable[Row]) -> list[Edit]:
    """The cells that differ from the store (blank cells never do)."""
    found = []
    for row in rows:
        held = current(pp, row.pedigree)
        for tag, value in sorted(row.tags.items()):
            if value is not None and held.get(tag) != value:
                found.append(Edit(row.name, row.pedigree, tag, value, row.note))
    return found


def apply(pp: Path, found: Iterable[Edit], *, author: str, time: int) -> int:
    """Adds an event for each edit. Returns how many."""
    count = 0
    for e in found:
        event = st.Event(e.tag, e.value, time, author, e.note or "workbook")
        count += st.add_event(pp, e.pedigree, event)
    return count


def stale(rows: Iterable[Row], digests: Mapping[str, Hash]) -> list[Row]:
    """Rows whose pedigree isn't the name's recorded one any more: the code
    changed since the workbook was written (their events still apply, to
    the code as it was)."""
    return [r for r in rows if digests.get(r.name) != r.pedigree]
