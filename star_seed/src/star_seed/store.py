"""Store: one peer's game on disk, as its recipe, a keyframe, and the changes.

Each peer has its own store, named by the hash of its recipe: what is
always true about it (its name, its world, whether it flies a ship, its
colony's strategy, and the rules its log was played under). A store is a
fancy_types repository (`fancy_types.store`), git-like:

    <runs>/<recipe id>/packs/<n>.pack    the recipe, the keyframe and the
                                         changes after it, appended to one
                                         file, by digest
    <runs>/<recipe id>/refs/recipe       the Recipe the id is the hash of
    <runs>/<recipe id>/refs/keyframe     the state at the latest clock every
                                         peer agreed on: {"clock", "state"}
    <runs>/<recipe id>/lock              held while a process runs the peer

The same peer always finds the same store, and two different peers never
share one. A second process for the same peer finds the store locked and
stops before touching it (`lock_store`); the lock goes when its process
does, even if it crashes.

Each change is put as it arrives (`journal_to`): one append, so a crash
loses none.
The world is generated from the spec, and the state is the keyframe (or
the empty state) with the changes after it replayed. The same spec,
keyframe and changes always give the same final state, on any machine;
`replay_stores` merges several peers' stores (in any order) and replays
them from the newest keyframe among them.

When the peers agree on a newer keyframe, `compact_store` puts it, moves
the keyframe ref to it, and drops what it folds in: the changes at or
before its clock and the keyframe before it. So a store holds what the
rolling sync still needs and no more, and loading reads only that.
"""

from __future__ import annotations

import fcntl
from dataclasses import asdict, dataclass, field
from functools import lru_cache, partial
from pathlib import Path
from typing import IO

from fancy_types.change import Change
from fancy_types.hashing import json_hash, short_of
from fancy_types.squash import Keyframe
from fancy_types.store import Repository, repository

from .effects import RULES_VERSION, apply_effect, empty_state
from .ledger import Journal, Ledger
from .world import World, WorldSpec, generate_world
from .config import PLANS, shared_digest

RECIPE_REF = "recipe"
KEYFRAME_REF = "keyframe"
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


def home_of(store: Path) -> Repository:
    """The repository a store is: opened once per process, so what it
    holds is indexed once."""
    return _home_at(Path(store).absolute())


@lru_cache(maxsize=None)
def _home_at(store: Path) -> Repository:
    return repository(store)


def read_value(store: Path, ref: str) -> object | None:
    """The JSON value a store's ref names, or None if there's no such ref.

    Raises:
        StoreError: If the ref or what it names is damaged or missing.
    """
    home = home_of(store)
    try:
        digest = home.refs.read(ref)
        if digest is None:
            return None
        value = home.store.get_value(digest)
    except (OSError, ValueError) as error:
        raise StoreError(f"{store}: {ref}: {error}") from None
    if value is None:
        raise StoreError(f"{store}: {ref} names {digest}, which isn't there")
    return value


def point(store: Path, ref: str, value: object, kind: str) -> None:
    """Puts a value and points a ref at it."""
    home = home_of(store)
    digest = home.store.put_value(value, kind)
    while True:
        current = home.refs.read(ref)
        if home.refs.swap(ref, current, digest):
            return  # else it moved between the read and the swap: go again


def read_recipe(store: Path) -> Recipe | None:
    """The store's recipe, or None if it isn't a store.

    Raises:
        StoreError: If the recipe is malformed.
    """
    data = read_value(store, RECIPE_REF)
    if data is None:
        return None
    try:
        return recipe_of_json(data)
    except (ValueError, KeyError, TypeError) as error:
        raise StoreError(f"{store}: recipe: {error}") from None


def open_store(store: Path, recipe: Recipe) -> None:
    """Makes a store for `recipe`, or checks an existing one is its own.

    Raises:
        StoreError: If the store holds another peer.
    """
    found = read_recipe(store)
    if found is None:
        point(store, RECIPE_REF, recipe_json(recipe), "recipe")
    elif found != recipe:
        raise StoreError(f"{store} holds another peer: {found}")


def lock_store(store: Path) -> IO:
    """Takes the store for this process. Keep the returned file open while
    the peer runs; closing it (or exiting) lets the store go.

    Raises:
        StoreError: If another process holds it.
    """
    store.mkdir(parents=True, exist_ok=True)
    handle = (store / LOCK_FILE).open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise StoreError(f"{store} is in use by another process") from None
    return handle


def read_changes(store: Path) -> list[Change]:
    """The changes after the store's keyframe (all of them without one), in
    clock order.

    Raises:
        StoreError: If one is damaged.
    """
    keyframe = read_keyframe(store)
    after = -1 if keyframe is None else keyframe.clock
    objects = home_of(store).store
    changes = []
    try:
        for digest in objects.digests():
            kind, body = objects.get(digest)
            if kind == "change":
                change = Change.of_body(body)
                if change.clock > after:
                    changes.append(change)
    except (OSError, ValueError) as error:
        raise StoreError(f"{store}: {error}") from None
    return sorted(changes, key=lambda c: (c.clock, c.replica, c.digest()))


def journal_to(store: Path) -> Journal:
    """A journal that puts each change in the store as it arrives."""
    objects = home_of(store).store
    return objects.put_change


def read_keyframe(store: Path) -> Keyframe | None:
    """The store's keyframe, or None if it has none.

    Raises:
        StoreError: If it is malformed.
    """
    data = read_value(store, KEYFRAME_REF)
    if data is None:
        return None
    try:
        return Keyframe(int(data["clock"]), data["state"])
    except (ValueError, KeyError, TypeError) as error:
        raise StoreError(f"{store}: keyframe: {error}") from None


def compact_store(store: Path, ledger: Ledger) -> None:
    """Keeps the ledger's base as the store's keyframe, and every change it
    holds (those the journal put already are left alone). Then drops what
    the keyframe folds in: the changes at or before its clock, and every
    object no ref names (the keyframe before it)."""
    if ledger.base is None:
        return
    home = home_of(store)
    home.store.put_changes(ledger.arrivals)
    keyframe = {"clock": ledger.base.clock, "state": ledger.base.state}
    point(store, KEYFRAME_REF, keyframe, "keyframe")
    named = {home.refs.read(ref) for ref in home.refs.names()}
    base = ledger.base.clock
    home.store.retain(
        lambda meta: meta.digest in named
        or (meta.kind == "change" and meta.clock > base)
    )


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
