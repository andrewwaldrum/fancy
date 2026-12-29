"""Keyframes in the game: peers forget the history they all agree on, and
a game started again from a keyframe is the same game."""

from __future__ import annotations

import functools
import time

import pytest

from fancy_types.change import Change
from fancy_types.squash import Keyframe
from star_seed.effects import found_effect
from star_seed.ledger import Ledger
from star_seed.net import (
    Remote,
    batch_since,
    diverged_from,
    keep_keyframes,
    pull_from,
    take_batch,
)
from star_seed.session import (
    YOU,
    certified_digest,
    local_fetch,
    start_session,
    step_session,
    sync_session,
)
from star_seed.store import (
    Recipe,
    KEYFRAME_REF,
    RECIPE_REF,
    StoreError,
    point,
    home_of,
    read_recipe,
    compact_store,
    journal_to,
    load_store,
    make_ledger,
    open_store,
    read_changes,
    read_keyframe,
    replay_stores,
)
from star_seed.world import WorldSpec
from star_seed.config import RUNTIME

SMALL = WorldSpec(7, width=32, height=24, depth=32, sea_level=8)


def run_session(ticks, isolate_at=None):
    """A session of `ticks`, every change any peer ever held collected."""
    session = start_session(SMALL)
    everything: dict[str, Change] = {}

    def collect(change):
        everything[change.digest()] = change

    for peer in session.peers.values():
        for change in peer.ledger.arrivals:
            collect(change)
        peer.ledger.journal = collect
    for tick in range(ticks):
        if tick == isolate_at:
            session.isolated = True
        step_session(session)
    return session, everything


def settle(session):
    session.isolated = False
    for _ in range(3):
        sync_session(session)


@pytest.fixture(scope="module")
def played():
    session, everything = run_session(900)
    settle(session)
    return session, everything


@functools.cache
def history(ticks=500):
    session, everything = run_session(ticks)
    return session.world, tuple(everything.values())


def played_ledger():
    """A ledger holding a whole session's history, with no keyframe yet."""
    world, everything = history()
    ledger = make_ledger(world, "player-1")
    ledger.merge(everything)
    assert ledger.base is None and ledger.latest_clock() > 440
    return ledger


# --- the ledger ---


def test_a_mark_is_the_state_there():
    ledger = played_ledger()
    clock = 200
    digest = ledger.mark_keyframe(clock)
    assert digest == ledger.digest_at_clock(clock)
    assert ledger.keyframe_at(clock).state == ledger.state_at_clock(clock)


def test_only_the_latest_marks_are_kept():
    ledger = played_ledger()
    for clock in range(40, 40 * (RUNTIME.marks_kept + 3), 40):
        ledger.mark_keyframe(clock)
    assert (
        sorted(ledger.marks) == list(range(40, 40 * (RUNTIME.marks_kept + 3), 40))[-4:]
    )


def test_rebasing_to_a_mark_keeps_the_state_and_forgets_before_it():
    ledger = played_ledger()
    before, count, clock = ledger.digest(), ledger.arrival_count(), 400
    ledger.mark_keyframe(clock)
    ledger.rebase_to_mark(clock)
    assert ledger.digest() == before
    assert ledger.state == ledger.log.value
    assert ledger.arrival_count() == count  # cursors still count from the start
    assert ledger.arrivals_start > 0
    assert all(entry[0] > clock for entry in ledger._sorted)


def test_rebasing_onto_a_keyframe_from_elsewhere_replays_onto_it():
    source = played_ledger()
    ledger = played_ledger()
    before = ledger.digest()
    ledger.rebase(Keyframe(400, source.state_at_clock(400)))
    assert ledger.digest() == before
    assert ledger.state == ledger.log.value


def test_changes_before_the_base_are_ignored():
    ledger = played_ledger()
    ledger.mark_keyframe(400)
    ledger.rebase_to_mark(400)
    before = ledger.digest()
    late = Change(5, "stranger", b'{"kind":"found","owner":"x","cube":[0,0,0]}')
    assert ledger.merge([late]) == 0
    assert ledger.digest() == before


def test_the_state_before_the_base_is_gone():
    ledger = played_ledger()
    ledger.mark_keyframe(400)
    ledger.rebase_to_mark(400)
    with pytest.raises(ValueError):
        ledger.state_at_clock(399)
    with pytest.raises(ValueError):
        ledger.rebase(Keyframe(360, {}))
    with pytest.raises(KeyError):
        ledger.rebase_to_mark(440)


def test_writes_after_a_rebase_sort_after_the_base():
    ledger = played_ledger()
    ledger.rebase(Keyframe(ledger.latest_clock() + 100, ledger.state))
    ledger.write(found_effect("late", (1, 1, 1)))
    assert ledger.latest_clock() > ledger.base_clock


# --- sync ---


def test_batches_carry_marks_and_the_base_only_when_needed():
    ledger = played_ledger()
    ledger.mark_keyframe(400)
    ledger.rebase_to_mark(400)
    early = batch_since(ledger, "e", 0)
    assert early["marks"] == [[400, ledger.marks[400]]]
    assert early["base"]["clock"] == 400
    assert "base" not in batch_since(ledger, "e", ledger.arrivals_start)


def test_a_new_peer_starts_from_the_base():
    source = played_ledger()
    source.mark_keyframe(400)
    source.rebase_to_mark(400)
    fresh = make_ledger(start_session(SMALL).world, "new")
    remote = Remote("source", local_fetch_of(source))
    pull_from(fresh, remote)
    assert fresh.base_clock == 400
    assert fresh.digest() == source.digest()
    assert remote.marks == source.marks


def local_fetch_of(ledger):
    return lambda cursor, marked=(): batch_since(ledger, "e", cursor, marked)


def test_an_older_base_in_a_batch_is_ignored():
    ledger = played_ledger()
    ledger.mark_keyframe(400)
    ledger.rebase_to_mark(400)
    old = {"epoch": "e", "clock": 0, "changes": [], "next": 0, "more": False}
    take_batch(ledger, Remote("x", None), {**old, "base": {"clock": 40, "state": {}}})
    assert ledger.base_clock == 400


def test_nothing_is_forgotten_until_every_peer_marks_the_same():
    ledger = played_ledger()
    remotes = [Remote("a", None, clock=10_000), Remote("b", None, clock=10_000)]
    remotes[0].marks = {}
    assert not keep_keyframes(ledger, remotes)
    point = max(ledger.marks)
    remotes[0].marks = {point: ledger.marks[point]}
    remotes[1].marks = {point: "different"}
    assert not keep_keyframes(ledger, remotes)
    assert diverged_from(ledger, remotes) == [point]
    remotes[1].marks = {point: ledger.marks[point]}
    assert keep_keyframes(ledger, remotes)
    assert ledger.base_clock == point


# --- a whole game ---


def test_every_peer_forgets_and_still_agrees(played):
    session, everything = played
    ledgers = [p.ledger for p in session.peers.values()]
    assert all(ledger.base_clock >= RUNTIME.keyframe_every for ledger in ledgers)
    assert len({ledger.base_clock for ledger in ledgers}) == 1
    assert len({ledger.digest() for ledger in ledgers}) == 1
    assert all(ledger.state == ledger.log.value for ledger in ledgers)


def test_forgetting_doesnt_change_the_game(played):
    session, everything = played
    reference = make_ledger(session.world, "reference")
    reference.merge(everything.values())
    assert reference.digest() == session.peers[YOU].ledger.digest()


def test_forgetting_keeps_the_ledgers_small(played):
    session, everything = played
    held = max(p.ledger.change_count() for p in session.peers.values())
    assert held < len(everything) / 2


def test_certified_digests_agree_after_forgetting(played):
    session, _ = played
    digests = {certified_digest(session, name) for name in session.peers}
    assert len(digests) == 1


def test_a_peer_cut_off_holds_everyone_back():
    session, _ = run_session(900, isolate_at=150)
    bases = {p.ledger.base_clock for p in session.peers.values()}
    assert max(bases) <= 400
    settle(session)
    for _ in range(40):
        step_session(session)
    settle(session)
    ledgers = [p.ledger for p in session.peers.values()]
    assert min(ledger.base_clock for ledger in ledgers) > max(bases)
    assert len({ledger.digest() for ledger in ledgers}) == 1


# --- the store ---


def test_a_compacted_store_loads_the_same_game(played, tmp_path):
    session, _ = played
    ledger = session.peers["player-2"].ledger
    open_store(tmp_path, Recipe("x", SMALL, False))
    compact_store(tmp_path, ledger)
    assert read_keyframe(tmp_path).clock == ledger.base_clock
    after = [c for c in ledger.arrivals if c.clock > ledger.base_clock]
    assert len(read_changes(tmp_path)) == len(after)
    fresh = make_ledger(session.world, "player-2")
    load_store(tmp_path, fresh)
    assert fresh.digest() == ledger.digest()


def test_replay_starts_from_the_newest_keyframe(played, tmp_path):
    session, _ = played
    stores = []
    for name, peer in session.peers.items():
        store = tmp_path / name
        open_store(store, Recipe(name, SMALL, name == YOU))
        compact_store(store, peer.ledger)
        stores.append(store)
    world, ledger = replay_stores(stores)
    assert ledger.base_clock == session.peers[YOU].ledger.base_clock
    assert ledger.digest() == session.peers[YOU].ledger.digest()


def test_the_journal_puts_each_change_before_and_after_a_compaction(played, tmp_path):
    session, _ = played
    ledger = session.peers[YOU].ledger
    open_store(tmp_path, Recipe("x", SMALL, False))
    journal = journal_to(tmp_path)
    late = ledger.latest_clock() + 1
    before, after = Change(late, "a", b"before"), Change(late + 1, "a", b"after")
    journal(before)
    compact_store(tmp_path, ledger)
    journal(after)
    journal(after)  # twice is once
    kept = [change.digest() for change in read_changes(tmp_path)]
    assert kept[-2:] == [before.digest(), after.digest()]
    assert len(kept) == len(set(kept))


def test_a_compaction_drops_what_the_keyframe_folds_in(played, tmp_path):
    session, _ = played
    ledger = session.peers[YOU].ledger
    open_store(tmp_path, Recipe("x", SMALL, False))
    old = Change(ledger.base_clock, "old", b"x")  # at the keyframe: folded in
    journal_to(tmp_path)(old)
    first = Keyframe(ledger.base_clock - 1, {"an": "older keyframe"})
    point(
        tmp_path, KEYFRAME_REF, {"clock": first.clock, "state": first.state}, "keyframe"
    )
    before = home_of(tmp_path).refs.read(KEYFRAME_REF)
    compact_store(tmp_path, ledger)
    store = home_of(tmp_path).store
    assert old.digest() not in store
    assert before not in store, "the keyframe before it"
    assert home_of(tmp_path).refs.read(RECIPE_REF) in store
    after = {c.digest() for c in ledger.arrivals if c.clock > ledger.base_clock}
    changes = {d for d in store.digests() if store.get(d)[0] == "change"}
    assert changes == after
    assert len(store.digests()) == len(after) + 2  # the recipe and the keyframe
    packs = list((tmp_path / "packs").glob("*.pack"))
    assert len(packs) == 1, "one file, whatever the game's length"


def test_a_resumed_peer_reads_only_the_live_window(played, tmp_path):
    session, _ = played
    ledger = session.peers[YOU].ledger
    open_store(tmp_path, Recipe("x", SMALL, False))
    journal = journal_to(tmp_path)
    for change in ledger.arrivals:
        journal(change)
    compact_store(tmp_path, ledger)
    fresh = make_ledger(session.world, YOU)
    load_store(tmp_path, fresh)
    assert fresh.digest() == ledger.digest()
    live = [c for c in ledger.arrivals if c.clock > ledger.base_clock]
    assert len(read_changes(tmp_path)) == len(live)


def test_a_damaged_store_says_where(tmp_path):
    open_store(tmp_path, Recipe("x", SMALL, False))
    pack = tmp_path / "packs" / "1.pack"
    pack.write_bytes(pack.read_bytes()[:-2] + b"!}")  # the recipe's last bytes
    with pytest.raises(StoreError, match="recipe"):
        read_recipe(tmp_path)
    (tmp_path / "refs" / RECIPE_REF).write_text("not a digest")
    with pytest.raises(StoreError, match="recipe"):
        read_recipe(tmp_path)


def test_a_store_without_a_keyframe_loads_as_before(tmp_path):
    open_store(tmp_path, Recipe("x", SMALL, False))
    assert read_keyframe(tmp_path) is None
    ledger = make_ledger(start_session(SMALL).world, "x")
    load_store(tmp_path, ledger)
    assert ledger.base is None


# --- performance ---


def test_rebasing_is_quick(played):
    session, _ = played
    ledger = session.peers[YOU].ledger
    clock = ledger.latest_clock() // RUNTIME.keyframe_every * RUNTIME.keyframe_every
    start = time.perf_counter()
    ledger.mark_keyframe(clock)
    ledger.rebase_to_mark(clock)
    elapsed = time.perf_counter() - start
    assert elapsed < 1.0, f"mark and rebase took {elapsed:.3f}s"


def test_peers_that_agree_never_send_each_other_a_keyframe(monkeypatch):
    """Agreement means every peer already holds what the others forget, so
    no batch has to carry a base. Forgetting at a peer's own horizon would
    also stay correct (a peer behind takes the base), but costs whole
    states sent over the wire, and gives up checking digests first."""
    taken = []
    rebase = Ledger.rebase
    monkeypatch.setattr(
        Ledger, "rebase", lambda self, k: taken.append(k) or rebase(self, k)
    )
    session, _ = run_session(900)
    assert all(p.ledger.base_clock > 0 for p in session.peers.values())
    assert taken == []
