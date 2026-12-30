"""Store: the pedigree kept in a folder, `.pp` by default, beside the code.

    .pp/pedigree.jsonl            one line per definition: its name,
                                  pedigree, content hash, and pins
    .pp/domains.jsonl             every thing's own version, one domain
                                  per line (as fancy_types.domains writes them);
                                  files are relative to the folder holding
                                  .pp, so it reads the same from anywhere
    .pp/events/<ab>/<hash>.jsonl  what happened to a pedigree: one event
                                  per line, only ever appended

Everything is lines of JSON, sorted or appended, so a version control
system diffs and merges it line by line: concurrent events on one hash
both land. `pedigree init` makes `.pp` a cit store (a nested repository
the project declares but doesn't carry in its commits), and every write
is then committed there, so `cit -C .pp log` is the pedigree's history
and `cit serve` syncs it.

Events carry tags: dotted names like "Tested.Unit" or "Dev.Good". Tags are
booleans, not levels: a pedigree has a tag while the latest event for it
says true. Events are tied to a pedigree hash, so they hold exactly as
long as the code, and everything it depends on, is unchanged; and code
that moves unchanged keeps them.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from conflux.vcs.cit_util import find_source_control
from fancy_data_store.source_control import SourceControlError
from fancy_types.dependent import Dependent, NodeSpec
from fancy_types.hashing import Hash, is_hash
from fancy_types.lists import as_list

from fancy_types import domains as dom

from .state import Pedigree, empty

DIR = ".pp"
STATE = "pedigree.jsonl"
VERSIONS = "domains.jsonl"
EVENTS = "events"
ENV = "PEDIGREE_PP"
"""Where the store is, when it isn't `.pp` in the project."""

Tag = str
"""A dotted name: "Tested.Unit", "Dev.Good"."""

TAG = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*(\.[A-Za-z][A-Za-z0-9_-]*)*$")


class StoreError(ValueError):
    """A store can't be read, or a tag or event is malformed."""


# ===================================================================
# Where
# ===================================================================


def find_project_root(start: Path) -> Path:
    """The root of the nearest repository (cit or git) at or above
    `start`; `start` itself if there is none."""
    try:
        return find_source_control(start).root
    except SourceControlError:
        return start.resolve()


def find_store(start: Path) -> Path:
    """The store to use: the nearest `.pp` at or above `start`, or else
    `.pp` at the project's root (made on the first write)."""
    start = start.resolve()
    for folder in (start, *start.parents):
        if (folder / DIR).is_dir():
            return folder / DIR
    return find_project_root(start) / DIR


def choose_store(environ: Mapping[str, str], start: Path) -> Path:
    """$PEDIGREE_PP if it's set, else `find_store(start)`."""
    custom = environ.get(ENV)
    return Path(custom).resolve() if custom else find_store(start)


# ===================================================================
# The pedigree
# ===================================================================


def node_line(name: str, node: Dependent) -> str:
    spec = node.spec()
    fields = {
        "name": name,
        "hash": spec.hash,
        "content": spec.content,
        "depends": dict(sorted(spec.depends.items())),
    }
    return json.dumps(fields, sort_keys=True, separators=(",", ":"))


def save(pp: Path, pedigree: Pedigree) -> None:
    """Writes the pedigree's snapshot (events are kept as they are)."""
    pp.mkdir(parents=True, exist_ok=True)
    lines = [node_line(n, node) for n, node in sorted(pedigree.nodes.items())]
    (pp / STATE).write_text("".join(f"{line}\n" for line in lines))
    root = pp.resolve().parent
    declared = [
        moved_source(d, lambda f: to_root(f, root)) for d in pedigree.domains.declared()
    ]
    (pp / VERSIONS).write_text(dom.dump_domains(declared))


def has_file_location(domain: dom.Domain) -> bool:
    """Its source is a file and line ("src/pkg/mod.py:12")."""
    path, _, line = (domain.source or "").rpartition(":")
    return bool(path) and line.isdigit() and domain.kind != "external"


def moved_source(domain: dom.Domain, move) -> dom.Domain:
    """The domain with its source file passed through `move`."""
    if not has_file_location(domain):
        return domain
    path, _, line = domain.source.rpartition(":")
    return replace(domain, source=f"{move(path)}:{line}")


def to_root(path: str, root: Path) -> str:
    """A path relative to here, as saved: relative to the project root."""
    return Path(os.path.relpath(Path(path).resolve(), root)).as_posix()


def from_root(path: str, root: Path) -> str:
    """A saved path, relative to here again if it's under here, else
    absolute."""
    full = (root / path).resolve()
    if full.is_relative_to(Path.cwd()):
        return full.relative_to(Path.cwd()).as_posix()
    return full.as_posix()


def load(pp: Path, replica: str = "local") -> Pedigree:
    """The saved pedigree; empty if there's none.

    Raises:
        StoreError: If a file is malformed.
    """
    pedigree = empty(replica)
    try:
        if (pp / VERSIONS).is_file():
            root = pp.resolve().parent
            saved = dom.parse_domains((pp / VERSIONS).read_text(), VERSIONS)
            here = [moved_source(d, lambda f: from_root(f, root)) for d in saved]
            pedigree.domains.declare(here)
        for line in read_lines(pp / STATE):
            fields = json.loads(line)
            node = Dependent(replica=replica)
            node.become(NodeSpec(fields["content"], fields["depends"]))
            pedigree.nodes[fields["name"]] = node
    except (ValueError, KeyError, TypeError) as error:
        raise StoreError(f"{pp}: {error}") from None
    return pedigree


def read_lines(path: Path) -> list[str]:
    if not path.is_file():
        return []
    return [line for line in path.read_text().splitlines() if line.strip()]


def read_hashes(pp: Path) -> dict[str, Hash]:
    """Each saved definition's pedigree, read straight from the snapshot."""
    return {f["name"]: f["hash"] for f in map(json.loads, read_lines(pp / STATE))}


# ===================================================================
# Events
# ===================================================================


@dataclass(frozen=True)
class Event:
    """Something that happened to a pedigree: a tag set or cleared."""

    tag: Tag
    value: bool = True
    time: int = 0
    author: str = ""
    note: str = ""
    """Anything else: the revision, the command that ran."""


Stamp = dict[str, str | int]
"""Who did something, and when: {"author": ..., "time": ...}."""


def stamp_now() -> Stamp:
    """The user and the time now, for an event or a commit."""
    return {"author": getpass.getuser(), "time": int(time.time())}


def check_tag(tag: Tag) -> Tag:
    """
    Raises:
        StoreError: If it isn't a dotted name.
    """
    if not TAG.match(tag):
        raise StoreError(f"a tag is a dotted name like Tested.Unit: {tag!r}")
    return tag


def event_path(pp: Path, hash: Hash) -> Path:
    """Where a pedigree's events are kept: `events/<recipe>/<2 hex>/<hex>.jsonl`.

    Raises:
        ValueError: If it isn't a hash.
    """
    if not is_hash(hash):
        raise ValueError(f"not a hash: {hash!r}")
    recipe, _, digits = hash.partition(":")
    return pp / EVENTS / recipe / digits[:2] / f"{digits}.jsonl"


def add_event(pp: Path, hashes: Hash | Iterable[Hash], event: Event) -> int:
    """Appends an event for one pedigree or several. Returns how many."""
    check_tag(event.tag)
    line = json.dumps(asdict(event), sort_keys=True, separators=(",", ":"))
    count = 0
    for hash in sorted(set(as_list(hashes))):
        path = event_path(pp, hash)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as out:
            out.write(f"{line}\n")
        count += 1
    return count


def read_events(pp: Path, hash: Hash) -> list[Event]:
    """A pedigree's events, oldest first (by time; ties in file order).

    Raises:
        StoreError: If one is malformed.
    """
    try:
        found = [Event(**json.loads(line)) for line in read_lines(event_path(pp, hash))]
    except (ValueError, TypeError) as error:
        raise StoreError(f"{event_path(pp, hash)}: {error}") from None
    return sorted(found, key=lambda e: e.time)


def latest_tag_values(found: Iterable[Event]) -> dict[Tag, bool]:
    """Each tag's value: what its latest event says."""
    return {e.tag: e.value for e in found}


def current_tags(pp: Path, hash: Hash) -> set[Tag]:
    """The tags a pedigree has now."""
    return {tag for tag, on in latest_tag_values(read_events(pp, hash)).items() if on}


def names_with_tag(pp: Path, names: Mapping[str, Hash], tag: Tag) -> list[str]:
    """The names whose pedigree has a tag."""
    return [
        name for name, hash in sorted(names.items()) if tag in current_tags(pp, hash)
    ]
