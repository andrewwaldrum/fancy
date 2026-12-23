"""Store: a peer's game on disk, as the seed and the changes.

    <store>/world.json      the WorldSpec: the seed and the world's size
    <store>/changes.jsonl   every change this peer has held, one per line,
                            in the order it arrived (conflux's JSON form)

Nothing else is kept: the world is generated from the spec, and the state
is the changes replayed. The same spec and the same changes always give
the same final state, on any machine; `replay_stores` merges several
peers' stores (in any order) and replays them.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from functools import partial
from pathlib import Path

from conflux.change import Change, change_from_json, change_to_json

from .effects import apply_effect, empty_state
from .ledger import Journal, Ledger
from .world import World, WorldSpec, generate_world

SPEC_FILE = "world.json"
CHANGES_FILE = "changes.jsonl"


class StoreError(ValueError):
    """A store is missing, malformed, or for another world."""


def read_spec(store: Path) -> WorldSpec | None:
    path = store / SPEC_FILE
    if not path.is_file():
        return None
    return WorldSpec(**json.loads(path.read_text()))


def open_store(store: Path, spec: WorldSpec) -> WorldSpec:
    """Makes a store for `spec`, or checks an existing one is for it.

    Raises:
        StoreError: If the store holds another world.
    """
    found = read_spec(store)
    if found is None:
        store.mkdir(parents=True, exist_ok=True)
        (store / SPEC_FILE).write_text(json.dumps(asdict(spec), indent=2) + "\n")
        return spec
    if found != spec:
        raise StoreError(f"{store} holds another world: {found}")
    return found


def read_changes(store: Path) -> list[Change]:
    path = store / CHANGES_FILE
    if not path.is_file():
        return []
    try:
        return [
            change_from_json(json.loads(line))
            for line in path.read_text().splitlines()
            if line.strip()
        ]
    except (ValueError, KeyError) as error:
        raise StoreError(f"{path}: {error}") from None


def journal_to(store: Path) -> Journal:
    """A journal that appends each change to the store's changes file."""
    out = (store / CHANGES_FILE).open("a")

    def write_change(change: Change) -> None:
        out.write(json.dumps(change_to_json(change), separators=(",", ":")) + "\n")
        out.flush()

    return write_change


def make_ledger(world: World, replica: str, journal: Journal | None = None) -> Ledger:
    return Ledger(
        empty_state(),
        replica=replica,
        apply_in_place=partial(apply_effect, world),
        journal=journal,
    )


def replay_stores(stores: list[Path]) -> tuple[World, Ledger]:
    """The world and every change in the stores, replayed.

    Raises:
        StoreError: If a store is missing, or they're for different worlds.
    """
    specs = {read_spec(s) for s in stores}
    if None in specs or len(specs) != 1:
        raise StoreError(f"not stores of one world: {[str(s) for s in stores]}")
    world = generate_world(specs.pop())
    ledger = make_ledger(world, "replay")
    for store in stores:
        ledger.merge(read_changes(store))
    return world, ledger
