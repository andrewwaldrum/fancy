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
| hash every change | 0.2 ms | 1.9 ms | 18.7 ms | 189.6 ms |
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
- **Change hashes are recomputed on every pass** (merge, squash, retire):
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
| hash every change | 0.6 ms (3×) | 6.5 ms (3×) | 65.8 ms (3×) |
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
  and hash strings for Python, and in Python's set operations. Phase 2
  keeps sync on the Rust side.
- star_seed: 3.4 ms a tick, as before (its ledger keeps its own state);
  fancy_types' Python is 0.1% of a tick, from 4%.

## After phase 2

`Value` runs on the core's persistent values, and `required`,
`drop_redundant`, horizon, the dependent graph and the domain rules are
the core's (`docs/design.md`, "Phase 2"). Same machine, same benchmark,
with four rows added (`bench/phase2_python.json`). In brackets, how many
times faster than the baseline, then than phase 1. The phase 1 numbers for
the added rows were measured afterwards, by running this benchmark against
the phase 1 commit (`bench/phase1_python_extra.json`).

| operation | n=1,000 | n=10,000 | n=100,000 |
|---|---|---|---|
| write changes | 1.4 ms (2×; phase 1: 1.7) | 14.3 ms (2×; phase 1: 14.4) | 146.3 ms (2×; phase 1: 158.8) |
| Value.append | 2.0 ms (1526×; phase 1: 3×) | 21.0 ms (phase 1: 5×) | 222.0 ms (phase 1: 3×) |
| read value (replay) | 0.3 ms (16×; phase 1: 0.3) | 3.0 ms (15×; phase 1: 3.1) | 42.5 ms (12×; phase 1: 50.9) |
| merge into a new replica | 0.3 ms (8×; phase 1: 0.4) | 2.0 ms (11×; phase 1: 2.6) | 22.7 ms (10×; phase 1: 31.3) |
| sync two replicas (n/2 each) | 1.8 ms (was 2.5; phase 1: 2.1) | 27.2 ms (was 23.7; phase 1: 28.0) | 269.1 ms (was 286.0; phase 1: 267.3) |
| Versioned.sync (n/2 each) | 0.2 ms (phase 1: 15×) | 3.3 ms (phase 1: 13×) | 75.6 ms (phase 1: 7×) |
| hash every change | 0.7 ms (3×; phase 1: 0.6) | 6.7 ms (3×; phase 1: 6.5) | 66.2 ms (3×; phase 1: 65.8) |
| squash, drop_redundant | 209.8 ms (2×; phase 1: 3×) | 21,348.1 ms (3×; phase 1: 3×) | — |
| squash, combine_with | 5.9 ms (was 11.1; phase 1: 5.6) | 56.6 ms (2×; phase 1: 56.8) | 600.3 ms (2×; phase 1: 633.9) |
| keyframe + rebase | 0.5 ms (15×; phase 1: 0.6) | 5.6 ms (12×; phase 1: 7.0) | 103.1 ms (7×; phase 1: 112.7) |
| hash a state, json + sha256 (n nodes) | 0.2 ms (was 0.1; phase 1: 0.1) | 1.0 ms (was 0.9; phase 1: 1.0) | 9.6 ms (was 9.2; phase 1: 9.2) |
| hash a state, core (n nodes) | 0.1 ms (was 0.1; phase 1: 0.1) | 0.7 ms (was 0.7; phase 1: 0.8) | 7.9 ms (was 6.7; phase 1: 7.2) |
| replace a big Value (n nodes) | 0.1 ms (4×; phase 1: 4×) | 1.2 ms (3×; phase 1: 4×) | 23.8 ms (was 44.0; phase 1: 2×) |
| Value.set_in, 100 keys | 2.0 ms (phase 1: 3.3) | 18.6 ms (phase 1: 33.4) | 194.1 ms (phase 1: 344.5) |
| Value merge into a new replica | 1.5 ms (phase 1: 2×) | 15.7 ms (phase 1: 2×) | 181.8 ms (phase 1: 2×) |
| Value squash, drop_redundant (100 keys) | 55.0 ms (phase 1: 19×) | 83.1 ms (phase 1: 1302×) | 900.4 ms (phase 1: over budget) |
- **`Value` is native.** Its edits are decoded and applied in Rust, on
  persistent maps and vectors, so checkpoints and keyframes cost a pointer
  copy. Appends and `set_in` are 2–5× faster than phase 1, and replacing a
  big value is 2× faster.
- **`drop_redundant` on a Value is near linear:** 100,000 writes over 100
  keys squash in 0.9 s; phase 1 took 108 s for 10,000. A trial replays
  only the edits in paths related to the change on trial, and stops when
  the two states agree. (The 55 ms at n=1,000 is a pause from objects left
  by earlier rows: on its own it takes 8 ms.)
- **`drop_redundant` on a counter is still quadratic**, though 3× faster:
  21 s for 10,000 changes. A counter never converges, so every trial runs
  to the end. That's inherent to the greedy rule (keep a change unless the
  state is reached without it) for rules the core can't see into. A Python
  state that is overwritten converges early: 2,000 writes over 20 keys
  squash in about 0.2 s.
- **`Versioned.sync` compares the two logs natively** (`lacking_from`), so
  no hash strings are made: 75.6 ms at 100,000 changes, 7× faster than
  phase 1 and 3.8× faster than the baseline's hash-exchange sync. The
  "sync two replicas" row exchanges hash strings, as over a network,
  and is where it was: the time is in making 100,000 Python strings and
  sets.
- Hashes now hash by eight of their own bytes (`HashHasher`), not
  SipHash; that halved the cost of comparing logs.
- star_seed: 3.4 ms a tick, unchanged, with the same final hash.

### Squash, moved on

After phase 2, squash's last Python loops moved into the log: the run's
active changes (`Log.active_through`), retiring the run and merging what
replaces it (`Log.replace`), and the change that covers a run
(`Change.combining`). `combine_with` now reads the run's end state from the
log's checkpoints instead of replaying it. Best of three, same machine:

| operation | n=1,000 | n=10,000 | n=100,000 |
|---|---|---|---|
| squash, combine_with | 1.3 ms (was 5.9) | 12.8 ms (was 56.6) | 167.1 ms (was 600.3; 7.7× the baseline) |
| Value squash, drop_redundant (100 keys) | 5.2 ms (was 55.0) | 51.4 ms (was 83.1) | 578.2 ms (was 900.4) |

## After thinning the Python

Value's checks moved into the core (`Log::write_checked`,
`value::edit_to_write`), and so did saving and loading at rest
(`fancy_core::rest`). Measured 2026-12-29 on the checkout's venv (Python
3.15), best of 5 to 7 runs; `bench/thin_python.json` is the full benchmark
after.

| operation | before | after |
|---|---|---|
| 10k `v[i] = x` on a list, then a read | 21.4 ms | 21.4 ms |
| 10k `v[k] = x` on a dict, then a read | 22.8 ms | 23.5 ms |
| 10k `set_in`, then a read | 28.9 ms | 28.4 ms |
| replace a 100k-node Value, then a read | 39.4 ms | 39.8 ms |
| 11 saves, a load and `changes_at_rest`, 1k changes | 16.9 ms | 10.5 ms |
| the same, 10k changes | 184.5 ms | 111.8 ms |

"Before" for the writes is the old unchecked path (`Versioned.write`) with
the old Python checks left out, so the old methods were a little slower
still. A checked write costs nothing extra because its step is the one the
next read would have made. The first version of the check parsed the
payload to look for negative indices, and was 20–45% slower; it reads only
the path now.

Two rows of the full benchmark look slower, and aren't: "Value.set_in"
(194 → 407 ms at 100k) and "replace a big Value" (23 → 54 ms) write and
never read, so before, their steps never ran. Now each write runs its step.
Value merge and Value `drop_redundant` moved by up to 30% between runs
with no change to their code; this machine varies that much.

Saving is quadratic in the log's size over many saves, as before: a head
lists every change. A save now reads the head the ref names once (it read
it three times) and puts only the changes the store doesn't hold.
