"""bench_fancy: times fancy_types' operations at growing sizes.

    python bench/bench_fancy.py [out.json]

Each operation runs at sizes 10², 10³, … until one run takes longer than
BUDGET seconds; bigger sizes are skipped, since they would only take
longer. Prints a markdown table and, given a path, writes the numbers as
JSON. The same operations will run against the Rust core, so the two can be
compared size for size.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fancy_types import Value, Versioned, combine_with  # noqa: E402
from fancy_types.value import replace_whole  # noqa: E402

try:
    from fancy_types import _core
except ImportError:
    _core = None

SIZES = (100, 1_000, 10_000, 100_000)
BUDGET = 3.0
"""Seconds: a run longer than this ends the operation's sizes."""


@dataclass(frozen=True)
class Timing:
    operation: str
    size: int
    seconds: float

    @property
    def per_item_us(self) -> float:
        return self.seconds / self.size * 1e6


Setup = Callable[[int], Callable[[], object]]
"""Given a size, prepares and returns the timed call."""


# region: subjects


def counter_log() -> Versioned:
    """A plain Versioned over an int: the cheapest apply, so the log's own
    costs show."""
    return Versioned(
        0,
        encode=lambda edit: str(edit).encode(),
        decode=lambda payload: int(payload),
        apply=lambda state, edit: state + edit,
    )


def written_log(size: int, replica: str = "a") -> Versioned:
    log = counter_log()
    for _ in range(size):
        log.write_edit(1, replica=replica)
    return log


def state_of(nodes: int) -> dict:
    """A JSON state of about `nodes` nodes, shaped like star_seed's."""
    bots = max(1, nodes // 10)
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


# endregion

# region: operations


def bench_write(size: int):
    log = counter_log()

    def run():
        for _ in range(size):
            log.write_edit(1, replica="a")

    return run


def bench_value_append(size: int):
    items = Value([], replica="a")

    def run():
        for i in range(size):
            items.append(i)

    return run


def bench_read_value(size: int):
    log = written_log(size)
    return lambda: log.value


def bench_merge(size: int):
    source = written_log(size)
    changes = source.changes()

    def run():
        counter_log().merge_changes(changes)

    return run


def bench_sync(size: int):
    a = written_log(size // 2, "a")
    b = written_log(size // 2, "b")

    def run():
        a.merge_changes(b.get_changes(a.missing_hashes(b.hashes())))
        b.merge_changes(a.get_changes(b.missing_hashes(a.hashes())))

    return run


def bench_versioned_sync(size: int):
    a = written_log(size // 2, "a")
    b = written_log(size // 2, "b")
    return lambda: a.sync_changes(b)


def bench_squash_drop_redundant(size: int):
    log = written_log(size)
    return lambda: log.squash_changes()


def bench_squash_combine(size: int):
    log = written_log(size)
    return lambda: log.squash_changes(
        method=combine_with(lambda before, after: after - before)
    )


def bench_keyframe_rebase(size: int):
    log = written_log(size)

    def run():
        log.rebase_onto(log.make_keyframe())

    return run


def bench_hash_changes(size: int):
    changes = written_log(size).changes()
    return lambda: [change.hash() for change in changes]


def bench_hash_python(size: int):
    """What fancy_types did before the core: json, then sha256."""
    state = state_of(size)

    def run():
        text = json.dumps(state, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()

    return run


def bench_hash_core(size: int):
    state = state_of(size)
    return lambda: _core.hash_value("state", state)


def bench_value_replace_whole(size: int):
    """A Value holding a big dict, edited by replacing it: the copy costs."""
    holder = Value(state_of(size), replica="a")
    after = state_of(size)
    after["tick"] += 1

    def run():
        holder.write_edit(replace_whole(holder.value, after), replica="a")

    return run


def keyed_value(size: int, replica: str = "a") -> Value:
    """A Value written `size` times over 100 keys: most writes overwritten."""
    held = Value({}, replica=replica)
    for i in range(size):
        held.set_in([f"k{i % 100}", "x"], i)
    return held


def bench_value_set_in(size: int):
    held = Value({}, replica="a")

    def run():
        for i in range(size):
            held.set_in([f"k{i % 100}", "x"], i)

    return run


def bench_value_merge(size: int):
    changes = keyed_value(size).changes()

    def run():
        fresh = Value({}, replica="b")
        fresh.merge_changes(changes)
        len(fresh)

    return run


def bench_value_drop_redundant(size: int):
    held = keyed_value(size)
    return lambda: held.squash_changes()


OPERATIONS: dict[str, Setup] = {
    "write changes": bench_write,
    "Value.append": bench_value_append,
    "read value (replay)": bench_read_value,
    "merge into a new replica": bench_merge,
    "sync two replicas (n/2 each)": bench_sync,
    "Versioned.sync (n/2 each)": bench_versioned_sync,
    "hash every change": bench_hash_changes,
    "squash, drop_redundant": bench_squash_drop_redundant,
    "squash, combine_with": bench_squash_combine,
    "keyframe + rebase": bench_keyframe_rebase,
    "hash a state, json + sha256 (n nodes)": bench_hash_python,
    "hash a state, core (n nodes)": bench_hash_core,
    "replace a big Value (n nodes)": bench_value_replace_whole,
    "Value.set_in, 100 keys": bench_value_set_in,
    "Value merge into a new replica": bench_value_merge,
    "Value squash, drop_redundant (100 keys)": bench_value_drop_redundant,
}


# endregion

# region: running


def timings_of(operation: str, setup: Setup) -> list[Timing]:
    timings = []
    for size in SIZES:
        run = setup(size)
        start = time.perf_counter()
        run()
        seconds = time.perf_counter() - start
        timings.append(Timing(operation, size, seconds))
        if seconds > BUDGET:
            break
    return timings


def table_of(timings: list[Timing]) -> str:
    header = "| operation | " + " | ".join(f"n={size:,}" for size in SIZES) + " |"
    rule = "|---|" + "---|" * len(SIZES)
    rows = []
    for operation in dict.fromkeys(t.operation for t in timings):
        cells = {t.size: t for t in timings if t.operation == operation}
        shown = [
            f"{cells[size].seconds * 1e3:,.1f} ms" if size in cells else "—"
            for size in SIZES
        ]
        rows.append(f"| {operation} | " + " | ".join(shown) + " |")
    return "\n".join([header, rule, *rows])


def bench_fancy(out: Path | None) -> None:
    timings = []
    for operation, setup in OPERATIONS.items():
        if setup is bench_hash_core and _core is None:
            continue
        timings.extend(timings_of(operation, setup))
        print(f"timed: {operation}", file=sys.stderr)
    print(table_of(timings))
    if out is not None:
        out.write_text(json.dumps([asdict(t) for t in timings], indent=1) + "\n")


# endregion

if __name__ == "__main__":
    bench_fancy(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
