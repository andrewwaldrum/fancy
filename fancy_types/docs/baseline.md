# Baseline: fancy_types before the core, and after phase 1

Measured 2026-12-28 on this machine (Apple silicon, Python 3.12), at phase
0, before anything but the recipes moved to Rust. Re-run with:

```
python bench/bench_fancy.py bench/baseline_python.json
cargo run --release -p fancy_core --bin bench_recipes
```

## Python operations

A counter log (`Versioned` over an int) unless named otherwise. Sizes stop
growing once one run passes 3 s.

| operation | n=100 | n=1,000 | n=10,000 | n=100,000 |
|---|---|---|---|---|
| write changes | 0.3 ms | 2.8 ms | 29.1 ms | 304.6 ms |
| Value.append | 28.5 ms | 3,041.3 ms | — | — |
| read value (replay) | 0.4 ms | 4.6 ms | 45.3 ms | 503.1 ms |
| merge into a new replica | 0.2 ms | 2.1 ms | 21.7 ms | 227.9 ms |
| sync two replicas (n/2 each) | 0.3 ms | 2.5 ms | 23.7 ms | 286.0 ms |
| digest every change | 0.2 ms | 1.9 ms | 18.7 ms | 189.6 ms |
| squash, drop_redundant | 5.3 ms | 493.8 ms | 54,161.7 ms | — |
| squash, combine_with | 1.2 ms | 11.1 ms | 117.1 ms | 1,287.4 ms |
| keyframe + rebase | 0.7 ms | 7.0 ms | 66.6 ms | 744.1 ms |
| hash a state, json + sha256 (n nodes) | 0.0 ms | 0.1 ms | 0.9 ms | 9.2 ms |
| hash a state, core (n nodes) | 1.6 ms | 0.1 ms | 0.7 ms | 6.7 ms |
| replace a big Value (n nodes) | 0.1 ms | 0.5 ms | 4.1 ms | 44.0 ms |

(The core's 1.6 ms at n=100 is its first call, not its speed.)

## Recipes in Rust alone

The same state shape, with no Python in the way.

| n nodes | canonical JSON | + hash | hash bytes only | changes hashed (n) |
|---|---|---|---|---|
| 100 | 0.001 ms | 0.003 ms | 0.001 ms | 0.022 ms |
| 1000 | 0.013 ms | 0.020 ms | 0.007 ms | 0.508 ms |
| 10000 | 0.297 ms | 0.390 ms | 0.093 ms | 3.718 ms |
| 100000 | 1.539 ms | 1.862 ms | 0.395 ms | 21.548 ms |
| 1000000 | 21.884 ms | 26.721 ms | 3.721 ms | 221.450 ms |

## What it says

- **Quadratic paths dominate, not constant factors.**
  - `Value.append` and the other `Value` edits read the value first, and a
    read replays the whole log: 1,000 appends take 3 s.
  - `drop_redundant` replays once per change: 54 s for 10,000 changes.
  - A compiled core that kept these algorithms would still be slow. The
    fixes are a cached current state (a write applies one edit to it), and
    persistent values so caching and rollback cost nothing.
- **Change digests are recomputed on every pass** (merge, squash, retire):
  1.9 µs each in Python, against 0.2 µs in Rust. The core computes each
  once, when the change is made.
- **Hashing a state through the binding is mostly crossing.** For 100k
  nodes, Rust alone takes 1.9 ms, the binding 6.7 ms, and the current
  Python 9.2 ms. Once states live in the core, the crossing goes away.
- **star_seed spends about 4% of a tick in fancy_types** (cumulative, 300
  ticks after 1,000 of warm-up, seed 7, native geometry): `rebase` 2.7%
  (deep copies of keyframe states), `write` 0.8%, `merge` 0.5%. The rest is
  star_seed's own Python. Porting fancy_types alone won't make star_seed
  much faster; moving star_seed's ledger state into the core's persistent
  values would.

## After phase 1

The log under `Versioned` is the core's (`docs/design.md`, "The log"):
cached state, checkpoints by cost, in-place `Value` edits. Same machine,
same benchmark (`bench/phase1_python.json`); in brackets, how many times
faster than the baseline.

| operation | n=1,000 | n=10,000 | n=100,000 |
|---|---|---|---|
| write changes | 1.7 ms (2×) | 14.4 ms (2×) | 158.8 ms (2×) |
| Value.append | 5.7 ms (530×) | 96.4 ms (was over budget) | 619.3 ms (was over budget) |
| read value (replay) | 0.3 ms (15×) | 3.1 ms (15×) | 50.9 ms (10×) |
| merge into a new replica | 0.4 ms (6×) | 2.6 ms (8×) | 31.3 ms (7×) |
| sync two replicas (n/2 each) | 2.1 ms (was 2.5) | 28.0 ms (was 23.7) | 267.3 ms (was 286.0) |
| digest every change | 0.6 ms (3×) | 6.5 ms (3×) | 65.8 ms (3×) |
| squash, drop_redundant | 581.2 ms (was 493.8) | 60,496.8 ms (was 54,161.7) | — |
| squash, combine_with | 5.6 ms (2×) | 56.8 ms (2×) | 633.9 ms (2×) |
| keyframe + rebase | 0.6 ms (12×) | 7.0 ms (9×) | 112.7 ms (7×) |
| hash a state, json + sha256 (n nodes) | 0.1 ms (was 0.1) | 1.0 ms (was 0.9) | 9.2 ms (was 9.2) |
| hash a state, core (n nodes) | 0.1 ms (was 0.1) | 0.8 ms (was 0.7) | 7.2 ms (was 6.7) |
| replace a big Value (n nodes) | 0.5 ms (was 0.5) | 4.3 ms (was 4.1) | 48.6 ms (was 44.0) |

- `Value.append` is linear: 100,000 appends in 0.6 s. Before, 1,000 took
  3 s, and the cost grew with the square of the length.
- Reading the value, merging, and keyframe + rebase are 7–15× faster.
- `drop_redundant` is still quadratic, and about 10% slower: one replay
  per change, through Python's `required`. It is squash's work in phase 2.
- Syncing is about where it was: the time is in making `Change` objects
  and digest strings for Python, and in Python's set operations. Phase 2
  keeps sync on the Rust side.
- star_seed: 3.4 ms a tick, as before (its ledger keeps its own state);
  fancy_types' Python is 0.1% of a tick, from 4%.
