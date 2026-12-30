# fancy_types

Conflict-free data types: values that replicas edit apart and merge. A
versioned value is an initial state plus a log of changes, each stamped
with a Lamport clock and its replica's name and named by its hash.
Replicas holding the same changes hold the same value, whatever order the
changes arrived in. conflux (cit, pedigree) and star_seed are built on it.

It runs on a Rust core, which is the reference, with Python as a binding
over it (`docs/design.md`). The core does the recipes hashes are taken
under (`docs/recipes.md`), `Change`, the log under `Versioned` (apply
order, the cached state, checkpoints), `Value`'s persistent state and
edits, `find_required` and `drop_redundant`, horizons, the dependent graph and
the domain rules. Python keeps the extension points (the functions you
pass) and the classes over the core. The package needs the core built:
run `scripts/build_core` first.

```
fancy_types/
  src/fancy_types/hashing.py      object_id (content), json_hash (structured content)
  src/fancy_types/change.py       Change (the core's): one edit, by hash; ordering, replay, required
  src/fancy_types/versioned.py    Versioned: a replica's log (public as .log) over a state; Memo
  src/fancy_types/squash.py       squash methods, Keyframe: making history smaller
  src/fancy_types/horizon.py      when history is final, and when all agree to forget it
  src/fancy_types/value.py        Value: edits like an int, dict, list, or set
  src/fancy_types/dependent.py    Dependent: a Value pinning what a thing depends on
  src/fancy_types/domains.py      Domain, Domains: named parts and their versions
  src/fancy_types/lists.py        as_list: one value or many, as a list
  src/fancy_types/store.py        Store, Refs: content by hash, names; packed, loose or in memory, composed
  src/fancy_types/at_rest.py      a Versioned at rest: save, load, settle under a ref; write-through
  crates/fancy_core/              the Rust core: recipes, Change, the log, values, required, horizon,
                                  dependent graphs, domains, the corpus checker; and where data lives:
                                  store.rs (the trait, objects, memory), pack.rs, loose.rs,
                                  compose.rs (cached, layered, placed, kept), refs.rs, rest.rs
  crates/fancy_py/                its Python binding, fancy_types._core
  corpus/                         golden cases pinning every recipe, byte for byte
  bench/                          benchmarks; docs/baseline.md has the numbers
  docs/                           design, recipes, baseline
  scripts/build_core              builds the binding into src/fancy_types/
  examples/                       runnable examples
  tests/                          unittest suite (pytest runs it too)
```

Run from this directory, in the checkout's venv (`../scripts/setup_python`
makes it; `source ../.venv/bin/activate`):

```sh
python examples/value_example.py
pytest
python -m unittest discover -s tests
```

Building the core needs cargo. `scripts/build_core` builds the binding
for the venv's Python, into `src/fancy_types/`:

```sh
scripts/build_core
cargo test                                    # the core, and the corpus
../scripts/test_performance fancy_types      # the timing tests, left out of both suites
cargo run --release -p fancy_core --bin fill_corpus -- corpus/recipes.jsonl
```

`fill_corpus` writes in what new corpus cases make, and refuses to
change a case that already says what it makes. Without the core built,
`import fancy_types` fails.

```python
>>> from fancy_types import Value
>>> alice, bob = Value(1, replica="alice"), Value(1, replica="bob")
>>> alice += 1
>>> bob += 1
>>> alice.sync(bob)
>>> alice.value, bob.value
(3, 3)
```

`sync_changes` leaves both replicas holding every change; `sync_required_changes` only
the changes each needs to reach the same state, skipping what was
overwritten. `pull_changes` and `pull_required_changes` are the one-way halves.

Any state works, given how to encode, decode and apply its edits:
`Versioned(initial, encode=, decode=, apply=)`, plus an `order`, an
`undoes`, or a `Memo` when they're wanted. A step that is costly or has
effects (a command that runs) can be remembered with
`Versioned(..., memo=Memo(key))`: each (state, change) steps once, and
`memo.remember_result(before, change, after)` records a step already carried
out. The core log is public as `log.log`.

## Making history smaller

A `Versioned` grows with every change. Two operations shrink it:

```python
log.squash(through=clock)                              # drop_redundant (default)
log.squash(through=clock, method=combine_with(diff))   # one change for the run
log.rebase(log.keyframe(through=clock))                # forget it: start from the state
```

- `drop_redundant` keeps only the changes the state needs. It makes no new
  change, so each replica drops its own, and it never takes them back.
  For a `Value` it costs about what the writes did (an overwritten key
  costs the edits to it in between); for other states, a change that's
  overwritten is found quickly, and one that never is (a counter's) costs
  a replay.
- `combine_with(diff)` writes one change that does the run's work and
  *covers* it (`Change.covers`). Wherever that change arrives, the
  originals are dropped, so the squash spreads by ordinary sync.
  `value.replace_whole` is the diff for a `Value`.
- `make_keyframe` gives the state at a clock. `rebase_onto` starts from one and forgets
  every change at or before it, ignoring any that arrive later.

All three are safe only below a horizon, a clock no change can still
arrive at or before. Below it every replica holds the same changes, so
each makes the same squash and the same keyframe *on its own*. Replicas
need to agree only on when, never on what. `horizon.py` covers the when:

1. **Final.** A clock only grows, so once a replica has taken everything
   another held, nothing that one writes later can sort earlier. The lowest
   such clock across every replica is final (`horizon_of`).
2. **Marked.** Each replica keyframes at the same snapped clocks below its
   horizon (`snap_clock`), and advertises *marks* (clock → state hash) with
   the sync it already does.
3. **Agreed.** The latest clock every replica has marked with the same
   hash (`agreed_clock`) is held in full by all of them. Each one rebases
   there whenever it learns of the agreement. A hash that differs is
   divergence, and that clock is never agreed (`diverged_clocks`).

No extra round of messages and no coordinator. A replica that is down holds
every horizon back, so nothing is forgotten without it. A new replica can
start from a peer's keyframe and pull the rest.

## Where data lives

Content is named by its hash and never changes, so a `Store` is put,
get, has and the hashes held; `Refs` are the names that point at hashes,
changed only by compare-and-swap. The default is git-like:

```python
from fancy_types import repository
from fancy_types.store import cached_store, layered_store, placed_store, kept_store

home = repository("data")          # data/packs/<n>.pack, data/refs/<name>
hash = home.store.put_value({"tick": 3})
home.refs.swap_ref("heads/you", None, hash)      # True: it wasn't there

fast = cached_store(home.store, 64 << 20)            # a hydration cache, by bytes
by_size = placed_store(lambda meta: int(meta.size > 4096), [fast, big_store])
home.store.retain_objects(lambda meta: meta.kind != "change" or meta.clock > 800)
```

Objects are packed, appended many to a file, so a put is one write and a
store of a million changes is a few files. `retain_objects(keep)` is the one way
anything leaves a store; on a pack store it also packs the files together.
How objects lie on disk is passed in, so the data model and its layout
stay apart: `repository("data", dir_store)` keeps a file per object
instead, as git's loose objects, and any function from a directory to a
store will do.

A log goes at rest under a ref: `save_log(log, home, "heads/you")` puts its
changes and a head and swaps the ref (merging first whatever the ref
named), `load_log` fills a fresh log from it, and `settle_log` folds history into a
keyframe that leaves memory but stays in the store (`fancy_types/at_rest.py`).

`repository()` with no root is memory only. Each composition takes the
core's stores or any object with `put_object(hash, kind, body)`, `get_object(hash)`,
`has_object(hash)` and `hashes()` (a database, say), and what it gives back is
checked against the hash asked for. See `docs/design.md`, "Where data
lives".
