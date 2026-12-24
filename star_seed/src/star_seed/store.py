"""Store: a peer's game on disk, as the seed, a keyframe, and the changes.

    <store>/world.json      the WorldSpec: the seed and the world's size
    <store>/keyframe.json   the state at the agreed keyframe, if the peers
                            have agreed on one: {"clock", "state"}
    <store>/changes.jsonl   every change this peer holds after it, one per
                            line, in the order it arrived (conflux's JSON)

The world is generated from the spec, and the state is the keyframe (or
the empty state) with the changes replayed. The same spec, keyframe and
changes always give the same final state, on any machine; `replay_stores`
merges several peers' stores (in any order) and replays them from the
newest keyframe among them.

When the peers agree on a newer keyframe, `compact_store` writes it, then
rewrites the changes without the ones it folds in. Each file is replaced
whole (written aside, then renamed), so a crash between the two leaves a
keyframe and changes it already holds, which are ignored.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from functools import partial
from pathlib import Path

from conflux.change import Change, change_from_json, change_to_json
from conflux.squash import Keyframe

from .effects import apply_effect, empty_state
from .ledger import Journal, Ledger
from .world import World, WorldSpec, generate_world

SPEC_FILE = "world.json"
CHANGES_FILE = "changes.jsonl"
KEYFRAME_FILE = "keyframe.json"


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


def change_line(change: Change) -> str:
    return json.dumps(change_to_json(change), separators=(",", ":")) + "\n"


def journal_to(store: Path) -> Journal:
    """A journal that appends each change to the store's changes file. It
    opens the file for each change, so it follows a compacted file."""

    def write_change(change: Change) -> None:
        with (store / CHANGES_FILE).open("a") as out:
            out.write(change_line(change))

    return write_change


def read_keyframe(store: Path) -> Keyframe | None:
    """The store's keyframe, or None if it has none.

    Raises:
        StoreError: If it is malformed.
    """
    path = store / KEYFRAME_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
        return Keyframe(int(data["clock"]), data["state"])
    except (ValueError, KeyError, TypeError) as error:
        raise StoreError(f"{path}: {error}") from None


def replace_file(path: Path, text: str) -> None:
    """Writes `text` aside, then renames it over `path`."""
    aside = path.with_name(path.name + ".new")
    aside.write_text(text)
    aside.replace(path)


def compact_store(store: Path, ledger: Ledger) -> None:
    """Keeps the ledger's base as the keyframe, and only the changes it
    still holds. Call it while nothing else writes to the ledger."""
    if ledger.base is None:
        return
    base = {"clock": ledger.base.clock, "state": ledger.base.state}
    replace_file(store / KEYFRAME_FILE, json.dumps(base, separators=(",", ":")))
    replace_file(store / CHANGES_FILE, "".join(map(change_line, ledger.arrivals)))


def load_store(store: Path, ledger: Ledger) -> None:
    """Brings a ledger up to what the store holds.

    Raises:
        StoreError: If the store is malformed.
    """
    keyframe = read_keyframe(store)
    if keyframe is not None:
        ledger.rebase(keyframe)
    ledger.merge(read_changes(store))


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
    keyframes = [k for k in map(read_keyframe, stores) if k is not None]
    if keyframes:
        ledger.rebase(max(keyframes, key=lambda k: k.clock))
    for store in stores:
        ledger.merge(read_changes(store))
    return world, ledger
