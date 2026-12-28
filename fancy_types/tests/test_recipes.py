"""The Rust reference's recipes, through the Python binding."""

import enum
import json
import time
from collections import OrderedDict
from pathlib import Path

import pytest

core = pytest.importorskip("fancy_types._core", reason="scripts/build_core")

CORPUS = Path(__file__).resolve().parents[1] / "corpus" / "recipes.jsonl"
# split("\n"), not splitlines(): the corpus holds U+2028 inside strings.
CASES = [json.loads(line) for line in CORPUS.read_text().split("\n") if line.strip()]


# region: the corpus


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_corpus_case_through_the_binding(case):
    if "json" in case:
        if case.get("refused"):
            with pytest.raises(ValueError):
                core.canonical_of_text(case["json"])
            return
        canonical = case["canonical"].encode()
        assert core.canonical_of_text(case["json"]) == canonical
        # The same value made in Python encodes and hashes the same.
        value = json.loads(canonical)
        assert core.canonical_json(value) == canonical
        assert core.hash_value(case["kind"], value) == case["digest"]
    elif "hex" in case:
        assert (
            core.hash_bytes(case["kind"], bytes.fromhex(case["hex"])) == case["digest"]
        )
    else:
        change = case["change"]
        args = (
            change["clock"],
            change["replica"],
            change["covers"],
            bytes.fromhex(change["payload_hex"]),
        )
        if case.get("refused"):
            with pytest.raises(ValueError):
                core.hash_change(*args)
            return
        assert core.hash_change(*args) == case["digest"]


def test_corpus_covers_every_form():
    forms = {next(k for k in ("json", "hex", "change") if k in case) for case in CASES}
    assert forms == {"json", "hex", "change"}
    assert sum(1 for case in CASES if case.get("refused")) >= 10


# endregion

# region: Python values


class Color(enum.IntEnum):
    RED = 1


@pytest.mark.parametrize(
    "value, canonical",
    [
        (None, b"null"),
        (True, b"true"),
        (False, b"false"),
        (1, b"1"),
        (1.0, b"1.0"),
        (-0.0, b"-0.0"),
        (2**63 - 1, b"9223372036854775807"),
        (-(2**63), b"-9223372036854775808"),
        (2**64 - 1, b"18446744073709551615"),
        (Color.RED, b"1"),
        ((1, (2,)), b"[1,[2]]"),
        (OrderedDict([("b", 1), ("a", 2)]), b'{"a":2,"b":1}'),
        ({"é": "😀"}, '{"é":"😀"}'.encode()),
        ([True, 1, 1.0], b"[true,1,1.0]"),
    ],
)
def test_python_values_encode(value, canonical):
    assert core.canonical_json(value) == canonical


@pytest.mark.parametrize(
    "value, error",
    [
        (float("nan"), ValueError),
        (float("inf"), ValueError),
        (float("-inf"), ValueError),
        (2**64, ValueError),
        (-(2**63) - 1, ValueError),
        ("\ud800", ValueError),
        ({"\udfff": 1}, ValueError),
        ({1: 2}, TypeError),
        ({None: 1}, TypeError),
        (b"x", TypeError),
        ({1, 2}, TypeError),
        (object(), TypeError),
        ([1, [2, {"a": float("nan")}]], ValueError),
    ],
)
def test_python_values_without_a_canonical_form_are_refused(value, error):
    with pytest.raises(error):
        core.canonical_json(value)
    with pytest.raises(error):
        core.hash_value("value", value)


def nested(depth):
    value = []
    for _ in range(depth - 1):
        value = [value]
    return value


def test_depth_limit_matches_what_text_reads():
    assert core.MAX_DEPTH == 127
    at = core.canonical_json(nested(core.MAX_DEPTH))
    assert core.canonical_of_text(at.decode()) == at
    with pytest.raises(ValueError):
        core.canonical_json(nested(core.MAX_DEPTH + 1))
    with pytest.raises(ValueError):
        core.canonical_json({"a": nested(core.MAX_DEPTH)})


def test_equal_values_equal_digests_whatever_the_insertion_order():
    one = {"a": 1, "b": [1, 2], "c": {"x": None, "y": 2.5}}
    two = {"c": {"y": 2.5, "x": None}, "b": [1, 2], "a": 1}
    assert core.hash_value("value", one) == core.hash_value("value", two)
    assert core.hash_value("value", one) != core.hash_value("state", one)


def test_1_and_1_0_differ_but_true_is_not_1():
    digests = {core.hash_value("value", v) for v in (1, 1.0, True)}
    assert len(digests) == 3


# endregion

# region: kinds and digests


@pytest.mark.parametrize("kind", ["", "a\0b"])
def test_bad_kinds_are_refused(kind):
    with pytest.raises(ValueError):
        core.hash_value(kind, 1)
    with pytest.raises(ValueError):
        core.hash_bytes(kind, b"")


def test_recipe_of_reads_only_digests():
    assert core.recipe_of(core.hash_value("value", 1)) == "fj1"
    assert core.recipe_of(core.hash_bytes("blob", b"")) == "fb1"
    good = core.hash_bytes("blob", b"")
    for bad in [
        "",
        "fb1:",
        good.upper(),
        "sha256:" + good[4:],
        good[:-1],
        good + "0",
        "0" * 64,
    ]:
        with pytest.raises(ValueError):
            core.recipe_of(bad)


def test_change_covers_must_be_digests():
    with pytest.raises(ValueError):
        core.hash_change(1, "a", ["0" * 64], b"")
    with pytest.raises(OverflowError):
        core.hash_change(-1, "a", [], b"")
    with pytest.raises(OverflowError):
        core.hash_change(2**64, "a", [], b"")


def test_change_digest_depends_on_every_field():
    base = (1, "a", [], b"x")
    cover = core.hash_bytes("blob", b"")
    variants = [
        base,
        (2, "a", [], b"x"),
        (1, "b", [], b"x"),
        (1, "a", [cover], b"x"),
        (1, "a", [], b"y"),
    ]
    assert len({core.hash_change(*v) for v in variants}) == len(variants)


# endregion

# region: performance


def big_state(bots):
    return {
        "tick": 1000,
        "bots": [
            {
                "id": f"b{i}",
                "at": [i * 0.5, -i, i % 7],
                "carry": {"ore": i % 5},
                "ok": True,
            }
            for i in range(bots)
        ],
    }


def test_performance_hashing_a_state(capsys):
    """Not a pass/fail speed test: it prints the numbers, and fails only if
    the core takes twice as long as the standard library's json and sha256
    (what fancy_types did before the core)."""
    import hashlib

    state = big_state(10_000)  # about 100,000 nodes

    def best_of_three(run):
        """The quickest of three runs: a collector pause hits one, not all."""
        timings = []
        for _ in range(3):
            start = time.perf_counter()
            run()
            timings.append(time.perf_counter() - start)
        return min(timings)

    def stdlib():
        text = json.dumps(state, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()

    rust = best_of_three(lambda: core.hash_value("state", state))
    python = best_of_three(stdlib)
    with capsys.disabled():
        print(
            f"\nhash a 100k-node state: core {rust * 1e3:.1f} ms, "
            f"json + sha256 {python * 1e3:.1f} ms"
        )
    assert rust < 2 * python


# endregion
