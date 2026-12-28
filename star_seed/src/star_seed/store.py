"""Store: one peer's game on disk, as its recipe, a keyframe, and the changes.

Each peer has its own store, named by the hash of its recipe: what is
always true about it (its name, its world, whether it flies a ship, its
colony's strategy, and the rules its log was played under).

    <runs>/<recipe id>/recipe.json    the Recipe the id is the hash of
    <runs>/<recipe id>/keyframe.json  the state at the latest clock every
                                      peer agreed on: {"clock", "state"}
    <runs>/<recipe id>/changes.txt    the changes after it, one line each
                                      (codec.py), in the order they arrived
    <runs>/<recipe id>/lock           held while a process runs the peer

The same peer always finds the same store, and two different peers never
share one. A second process for the same peer finds the store locked and
stops before touching it (`lock_store`); the lock goes when its process
does, even if it crashes.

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

import fcntl
import json
from dataclasses import asdict, dataclass, field
from functools import partial
from pathlib import Path
from typing import IO

from fancy_types.change import Change
from fancy_types.hashing import json_hash, short_of
from fancy_types.squash import Keyframe

from .codec import change_line, change_of_line
from .effects import RULES_VERSION, apply_effect, empty_state
from .ledger import Journal, Ledger
from .world import World, WorldSpec, generate_world
from .config import PLANS, shared_digest

RECIPE_FILE = "recipe.json"
CHANGES_FILE = "changes.txt"
KEYFRAME_FILE = "keyframe.json"
LOCK_FILE = "lock"
RECIPE_ID_LENGTH = 16
"""Hex digits of the recipe's hash in its store's name."""


class StoreError(ValueError):
    """A store is missing, malformed, in use, or for another peer."""


@dataclass(frozen=True)
class Recipe:
    """What is always true about a peer. Its hash names the peer's store.

    Attributes:
        name: The peer's name (its replica name, and its colony's).
        spec: Its world: the seed and size.
        flies_ship: It has a ship, for a player (every peer has a colony).
        rules: The rules' version (effects.RULES_VERSION): a log made
            under other rules replays to another game, so it has its own
            store.
    """

    name: str
    spec: WorldSpec
    flies_ship: bool
    rules: int = RULES_VERSION
    strategy: str = field(default_factory=lambda: PLANS.default_strategy)
    """Its colony's strategy (plans.py): a name, or steps."""
    numbers: str = field(default_factory=shared_digest)
    """The digest of the config's shared numbers (config.shared_digest):
    a log made under others replays to another game, as for `rules`."""


def recipe_json(recipe: Recipe) -> dict:
    return asdict(recipe)


def recipe_of_json(data: dict) -> Recipe:
    return Recipe(
        data["name"],
        WorldSpec(**data["spec"]),
        bool(data["flies_ship"]),
        int(data.get("rules", 1)),  # from before rules had versions
        str(data.get("strategy", PLANS.default_strategy)),
        str(data.get("numbers", "")),  # from before the config
    )


def recipe_id(recipe: Recipe) -> str:
    return short_of(json_hash(recipe_json(recipe)), RECIPE_ID_LENGTH)


def store_of(runs: Path, recipe: Recipe) -> Path:
    """Where a peer's store is: the same path for the same recipe, always."""
    return runs / recipe_id(recipe)


def read_recipe(store: Path) -> Recipe | None:
    """The store's recipe, or None if it isn't a store.

    Raises:
        StoreError: If the recipe is malformed.
    """
    path = store / RECIPE_FILE
    if not path.is_file():
        return None
    try:
        return recipe_of_json(json.loads(path.read_text()))
    except (ValueError, KeyError, TypeError) as error:
        raise StoreError(f"{path}: {error}") from None


def open_store(store: Path, recipe: Recipe) -> None:
    """Makes a store for `recipe`, or checks an existing one is its own.

    Raises:
        StoreError: If the store holds another peer.
    """
    found = read_recipe(store)
    if found is None:
        store.mkdir(parents=True, exist_ok=True)
        text = json.dumps(recipe_json(recipe), indent=2) + "\n"
        (store / RECIPE_FILE).write_text(text)
    elif found != recipe:
        raise StoreError(f"{store} holds another peer: {found}")


def lock_store(store: Path) -> IO:
    """Takes the store for this process. Keep the returned file open while
    the peer runs; closing it (or exiting) lets the store go.

    Raises:
        StoreError: If another process holds it.
    """
    handle = (store / LOCK_FILE).open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise StoreError(f"{store} is in use by another process") from None
    return handle


def read_changes(store: Path) -> list[Change]:
    path = store / CHANGES_FILE
    if not path.is_file():
        return []
    try:
        return [change_of_line(line) for line in path.read_text().splitlines() if line]
    except ValueError as error:
        raise StoreError(f"{path}: {error}") from None


def journal_to(store: Path) -> Journal:
    """A journal that appends each change to the store's changes file. It
    opens the file for each change, so it follows a compacted file."""

    def write_change(change: Change) -> None:
        with (store / CHANGES_FILE).open("a") as out:
            out.write(change_line(change) + "\n")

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
    lines = "".join(change_line(change) + "\n" for change in ledger.arrivals)
    replace_file(store / CHANGES_FILE, lines)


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


def stores_by_world(stores: list[Path]) -> dict[WorldSpec, list[Path]]:
    """Stores grouped by the world they're for, so `replay runs/*` replays
    each world on its own.

    Raises:
        StoreError: If a path isn't a store.
    """
    groups: dict[WorldSpec, list[Path]] = {}
    for store in stores:
        recipe = read_recipe(store)
        if recipe is None:
            raise StoreError(f"not a store: {store}")
        groups.setdefault(recipe.spec, []).append(store)
    return groups


def replay_stores(stores: list[Path]) -> tuple[World, Ledger]:
    """The world and every change in the stores, replayed.

    Raises:
        StoreError: If a path isn't a store, they're for different worlds,
            or one was made under other shared numbers than the config's
            in use (replay it with its own --config).
    """
    groups = stores_by_world(stores)
    if len(groups) != 1:
        raise StoreError(f"not stores of one world: {[str(s) for s in stores]}")
    numbers = shared_digest()
    for store in stores:
        made_under = read_recipe(store).numbers
        if made_under and made_under != numbers:
            raise StoreError(f"made under other shared numbers ({made_under}): {store}")
    [spec] = groups
    world = generate_world(spec)
    ledger = make_ledger(world, "replay")
    keyframes = [k for k in map(read_keyframe, stores) if k is not None]
    if keyframes:
        ledger.rebase(max(keyframes, key=lambda k: k.clock))
    for store in stores:
        ledger.merge(read_changes(store))
    return world, ledger
