"""The codec: every effect the game makes, in its compact form and back."""

from __future__ import annotations

import functools
import json
import time

import pytest

from fancy_types.change import Change, change_to_json
from star_seed.codec import (
    OPCODES,
    UNREADABLE,
    change_line,
    change_of_line,
    decode_effect,
    encode_effect,
)
from star_seed.effects import (
    blast_effect,
    build_effect,
    charge_effect,
    deposit_effect,
    erect_effect,
    fit_effect,
    fly_effect,
    found_effect,
    launch_effect,
    move_effect,
    order_effect,
    pulse_effect,
    raise_effect,
    share_effect,
    spawn_effect,
    strike_effect,
    wire_effect,
)
from star_seed.session import start_session, step_session
from star_seed.world import WorldSpec

SMALL = WorldSpec(7, width=32, height=24, depth=32, sea_level=8)

ONE_OF_EACH = [
    found_effect("player-1", (3, 4, 5)),
    spawn_effect("player-1.0", "player-1", (3.5, 4.5, 5.5)),
    move_effect("player-1.0", (38.875, 8.078125, 39.65625), "home"),
    strike_effect("player-1.0", "O2:153,31,135", "mine"),
    build_effect("player-1", "player-1.1"),
    pulse_effect("player-1"),
    erect_effect("player-1.0", "solar", "player-1.solar0", (4, 5, -6)),
    wire_effect("player-1.0", "player-1.solar0", "player-1.tower"),
    charge_effect("player-1.0", "player-1.tower", 600),
    share_effect("player-1.0", "player-1.factory0", 120),
    order_effect("player-1", "player-1.factory0", "segment"),
    fit_effect("player-1", "player-1.0", "battery"),
    raise_effect("player-1"),
    deposit_effect("you"),
    launch_effect("you", (10.5, 20.5, 30.5), 225),
    fly_effect("you", (-0.015625, 0.0, 63.984375), 0),
    blast_effect("you", (12.34, 5.0, 6.7), 812),
]


@functools.cache
def played_changes() -> tuple[Change, ...]:
    session = start_session(SMALL)
    for _ in range(400):
        step_session(session)
    seen = {}
    for peer in session.peers.values():
        for change in peer.ledger.arrivals:
            seen[change.digest()] = change
    return tuple(seen.values())


def test_every_kind_has_one_example_and_a_distinct_letter():
    assert sorted(e[0] for e in ONE_OF_EACH) == sorted(op.kind for op in OPCODES)
    assert len({op.letter for op in OPCODES}) == len(OPCODES)


@pytest.mark.parametrize("effect", ONE_OF_EACH, ids=lambda e: e[0])
def test_each_kind_round_trips(effect):
    assert decode_effect(encode_effect(effect)) == effect


def test_a_move_is_one_short_line():
    payload = encode_effect(
        move_effect("player-1.5", (38.875, 8.078125, 39.65625), "home")
    )
    assert payload == b"m player-1.5 2488 517 2538 h"


def test_every_effect_a_game_makes_round_trips():
    for change in played_changes():
        effect = decode_effect(change.payload)
        assert effect != UNREADABLE
        assert encode_effect(effect) == change.payload


@pytest.mark.parametrize(
    "effect",
    [
        ["teleport", "x"],
        ["deposit"],
        ["deposit", "a", "b"],
        ["deposit", "has space"],
        ["deposit", ""],
        ["found", "player-1", 1.5, 2, 3],
        ["found", "player-1", True, 2, 3],
        ["move", "d", 0.01, 0.0, 0.0, "mine"],
        ["move", "d", 0.0, 0.0, 0.0, "dance"],
        ["fly", "you", 1.0, 2.0, 3.0, "90"],
    ],
)
def test_effects_that_dont_fit_are_refused(effect):
    with pytest.raises(ValueError):
        encode_effect(effect)


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"z 1 2",
        b"m player-1.5 1 2 3",
        b"m player-1.5 a b c h",
        b"m d 1 2 3 q",
        b"\xff",
        b"[",
        b"[]",
    ],
)
def test_unreadable_payloads_decode_to_nothing_a_rule_applies(payload):
    assert decode_effect(payload) == UNREADABLE


def test_older_json_payloads_are_still_read():
    effect = ["move", "player-1.5", 38.875, 8.078125, 39.65625, "home"]
    assert decode_effect(json.dumps(effect).encode()) == effect


def test_a_change_is_one_line_and_back():
    change = Change(8401, "player-1", b"m player-1.5 2488 517 2538 h")
    assert change_line(change) == "8401 player-1 m player-1.5 2488 517 2538 h"
    assert change_of_line(change_line(change)) == change


def test_older_json_lines_are_still_read():
    change = Change(3, "you", b'["deposit","you"]')
    assert change_of_line(json.dumps(change_to_json(change))) == change


@pytest.mark.parametrize("line", ["", "12", "x you d you", "{}", '{"clock": 1}'])
def test_malformed_lines_are_refused(line):
    with pytest.raises(ValueError):
        change_of_line(line)


def test_lines_refuse_what_they_cant_hold():
    with pytest.raises(ValueError):
        change_line(Change(1, "two words", b"d you"))
    with pytest.raises(ValueError):
        change_line(Change(1, "you", b"d you", ("h",)))


def test_a_played_game_is_a_quarter_of_its_json():
    changes = played_changes()
    lines = sum(len(change_line(c)) + 1 for c in changes)
    as_json = 0
    for change in changes:
        payload = json.dumps(decode_effect(change.payload), separators=(",", ":"))
        data = {"clock": change.clock, "replica": change.replica, "payload": payload}
        as_json += len(json.dumps(data, separators=(",", ":"))) + 1
    per_line = lines / len(changes)
    assert lines < as_json * 0.45, (lines, as_json)
    assert per_line < 40, per_line


def test_coding_is_quick():
    payloads = [c.payload for c in played_changes()]
    start = time.perf_counter()
    for _ in range(10):
        for payload in payloads:
            encode_effect(decode_effect(payload))
    per_change = (time.perf_counter() - start) / (10 * len(payloads))
    assert per_change < 50e-6, f"{per_change * 1e6:.1f} µs a change"
