# fancy_types 2: design

Status: agreed in outline; phases 0 and 1 done (see `docs/baseline.md`).

fancy_types today is about 2,000 lines of standard-library Python: content
hashes, changes, versioned logs, squashing, horizons, values, dependents and
domains. conflux and star_seed are built on it. This document proposes what
it becomes next:

1. a compiled core (Rust), with the Python API kept;
2. control over where data lives: in memory, in a database, at rest;
3. tools over source code: comments pulled out of the syntax tree, and the
   functional tree of a file separated from its names.

It ends with a plan in phases and the questions still open.

## Principles
- **A reactive architecture**, each recipe is hashed and the hash is the key to the result.  
- **A hash is the hash of content under a recipe.** The same content under
  the same recipe always gives the same hash. A hash never changes; if it
  would have to, the recipe was wrong, and the fix is a new recipe, not a
  new hash for old content.
- **Minimal tools, extended with functions.** Every policy is a function
  parameter with a small default. Little effort gets the default; more
  effort (a Python function, then a compiled one) gets more. Versioned
  already works this way (`encode`, `decode`, `apply`, `order`, `undoes`,
  `key`); everything new follows it.
- **Rust first, Python as an interface.** The core is a Rust library that
  needs no Python. The Python API is a binding over it, and an important
  one: conflux's 257 tests, star_seed's 466 and fancy_types' own 147 keep
  passing against it, apart from tests that pin today's hash bytes.
- **Measure first, then decide.** Every phase starts and ends with
  benchmarks.

## 1. Hashes and recipes

### Decisions

- **The Rust core is the reference.** What it does is the definition; the
  pure-Python code is retired as each part moves.
- **No backwards compatibility.** Today's SHA-256 hashes are not kept,
  verified or migrated. Everything stored (conflux repositories, `.pp`,
  star_seed `runs/`) is made again under the new recipes.
- **Rust's JSON standards.** Canonical JSON is what `serde_json` writes,
  with the few rules below that make it one encoding per value.

### Recipes

A recipe is an encoding plus a hash function. Every new hash names its
recipe, and the recipe's name is also mixed into the hashed bytes:

```
digest = BLAKE3( recipe ‖ 0x00 ‖ kind ‖ 0x00 ‖ body )
written  <recipe>:<64 lower-case hex digits>      e.g. fj1:9f2c…
```

`kind` says what the body is (`value`, `blob`, `change`, `keyframe`,
`commit`, …), so the same bytes as two kinds give two hashes. That replaces
today's `object_id`, and every hash gets it, not only conflux's objects.

| recipe | body                                   | used for                          |
|--------|----------------------------------------|-----------------------------------|
| `fj1`  | the canonical JSON of a value          | states, edits, configs, objects   |
| `fb1`  | bytes as given                         | file content, encoded payloads    |

Canonical JSON (`fj1`):

- `serde_json`'s compact output (`serde_json::to_vec`), from a
  `serde_json::Value` whose maps are sorted by key bytes;
- integers are those that fit `i64` or `u64`; floats are written as
  `serde_json` writes them (shortest round trip, so `1` and `1.0` differ);
- NaN and the infinities are refused, not turned into `null`;
- map keys must be strings (Python's `json` turned `1` into `"1"`, so
  `{1: …}` and `{"1": …}` collided; now the first is refused);
- strings must be valid Unicode; non-ASCII is written as itself, and only
  `"`, `\\` and control characters are escaped.

A change hashes as kind `change` with recipe `fb1`, its body the canonical
JSON of `[clock, replica, covers]`, a newline, then the payload. Canonical
JSON never contains a raw newline, so the split is unambiguous.

### Known, not guessed

- **The spec is content.** `docs/recipes.md` defines each recipe and kind.
  The golden corpus (`corpus/`) pins the exact bytes and hash for each
  case. A change to either is a new recipe, never an edit.
- **The `Hash` type knows its recipe.** In Rust it's
  `Digest { recipe, bytes: [u8; 32] }`; in Python, still a `str` (so
  comparisons and dict keys keep working), with `recipe_of(hash)`.

### Recipes worth adding later

- **A Merkle recipe:** each map and list node hashes its children's hashes,
  so a state's hash after an edit costs the path that changed, not the
  whole state.
- **A binary canonical encoding**, if canonical JSON is still a cost once
  nodes cache their bytes.

## 2. The compiled core

### What moves to Rust

- hashing and recipes;
- `Change`, ordering, `replay`, `active`, `required`, `memoized`;
- the `Versioned` log: storing, merging, retiring, rebasing, keyframes and
  `missing_hashes`/`required_changes`;
- squash runs, horizons and marks;
- `Value`'s edits (`apply_edit`, `assoc_in`, `dissoc_in`) over a native
  value type;
- the dependency graph functions in `dependent.py` (`components`, `plan`,
  `propagate`);
- domains parsing and configuration.

### Values (phase 2)

The state type is a JSON-like tree (null, bool, number, string, list, map)
built from **persistent structures** (hash-array mapped tries for maps, RRB
vectors for lists). A copy is a pointer copy, and an edit copies only the
path it changes. This removes the biggest cost found in star_seed: deep
copies of whole states for every checkpoint and rollback. star_seed had
already made those copies cheaper by hand (`copy_json`) and keeps a native
mirror of its marks; with persistent values neither is needed.

Each node can cache its canonical bytes, so hashing a state reuses the
subtrees that didn't change. Under a Merkle recipe it would reuse their
hashes.

### The log (phase 1)

`fancy_core::log::Log` is the engine under `Versioned`. Its rules are four
functions, a trait in Rust and callables from Python:

```
key(change)            -> where it sorts (None from Python: clock, replica)
undoes(change)         -> the digest it cancels, or None
step(state, change)    -> the next state; may change the state it's given
snapshot(state)        -> a copy later steps can't change (deepcopy)
```

- **The current state is cached.** A change that sorts after every other
  one is applied on the next read, once. Anything else (a late arrival, an
  undo, a retirement) sends the log back to the checkpoint before the first
  change that differs, and it replays from there.
- **Checkpoints are taken by cost:** once the steps since the last one
  took as long as its copy did (and at least 64 changes went by). Copying
  never costs more than stepping, for small states or large.
- **Steps may edit in place.** The log owns the state it steps and copies
  only checkpoints, and a start that is shared, before its first step.
  `Value` now edits in place (`apply_edit_in_place`).
- **The shared state.** `Versioned._current()` is the log's own state, not
  a copy; anything kept from it must be copied, since later steps change
  it. `.value` is still a fresh copy.
- **Still Python, until phase 2:** squash and `required` orchestration, the
  memo (`key`, `results`), and `Value`'s edits.

### The functions users pass

The extension points stay functions, at three levels of effort:

1. **None:** defaults, as now (clock order, no undo, no memo).
2. **Python callables:** the core calls back into Python. Each call costs
   about a microsecond, the same as today's pure Python.
3. **Compiled functions:** a Rust implementation of the same signature,
   from a crate (star_seed's rules could be one). There's no crossing into
   Python at all.

In Rust, each extension point is a trait with a blanket implementation for
closures. The Python bindings wrap any callable in the same trait, so a
policy can start as a lambda and become compiled code without the caller
changing.

### Tooling and layout

- **PyO3 and maturin** for the bindings (installed).
- **A Cargo workspace** in `fancy_types/`:
  - `crates/fancy_core`: no Python, usable from Rust alone;
  - `crates/fancy_py`: the bindings, built into the `fancy_types._core`
    module;
  - later, star_seed's `star_core` can
    join once it uses `fancy_core`'s values.
- **The pure-Python code is retired** module by module as the core takes
  each over. It is not kept as a fallback: two implementations of one
  reference would drift.

## 3. Where data lives

### Two interfaces

Nearly everything fancy_types stores is named by its hash: changes,
keyframes, objects, values. Content-addressed data never changes, so it can
be copied, cached and moved between tiers freely, with nothing to
invalidate. Only a few things change: names that point at hashes (a
replica's head, a branch, the latest keyframe). So storage splits into two
interfaces:

```
Store   put(bytes, recipe) -> Hash      # content: immutable, by hash
        get(Hash) -> bytes | None
        has(Hash) -> bool
        hashes() -> Iterable[Hash]

Refs    read(name) -> Hash | None       # names: the only mutable state
        swap(name, expected, new) -> bool   # compare-and-swap
```

### The default is git-like

Data at rest is in files; data in use is in memory; between them is a thin
layer that loads what is asked for.

```
<root>/objects/<recipe>/<2 hex>/<62 hex>    one file per object, never changed
<root>/refs/<name>                          a hash, as text
```

- **Objects** are written once: to a temporary file, then renamed into
  place. A file already there is left alone, since same name means same
  content. Nothing is compressed by default.
- **Refs** are swapped the way git does it: a lock file, a re-read to check
  the expected hash, then a rename.
- **In memory** is only what is in use: a log's working state, the changes
  after its base keyframe, and its memo.
- **Hydration** is light by default: an object is read and decoded when
  something asks for it, and kept in a small cache bounded by bytes. There
  is no index, no database and nothing running in the background.
- **With no root**, a store is memory only, as every `Versioned` is today.

### More, composed with functions

Nothing beyond the default is an option; it is a function or a store you
pass:

- `layered(fast, slow)`: read through the fast store, write to both;
- `placed(choose, stores)`: `choose(meta) -> store` decides where each item
  goes;
- `kept(keep, store)`: `keep(meta) -> bool` decides what stays resident;
- wrappers for compression, packing many objects into one file, or
  encryption, each a store over a store;
- databases (SQLite, Postgres, an object store) as stores you supply: an
  object with the methods above, or four functions.

What a placement function sees: an item's kind, size, clock, whether it's
final (from the horizon), when it was last read, and its replica.

### History in a log

With a store passed, a `Versioned`:

- writes changes through to the store as they arrive;
- turns history before the horizon into a keyframe in the store, and lets
  those changes leave memory (horizon.py already decides when history is
  final, and when every replica agrees to forget it);
- loads older changes and keyframes only when something asks for them (a
  sync partner asking for `missing_hashes`, or a replay).

conflux's object store and star_seed's `runs/` stores become instances of
the same `Store`/`Refs` pair, made afresh.

## 4. Code tools

These belong to pedigree, not fancy_types: finding the functional sections
of a codebase and hashing each one's quality instance (what it is, what it
depends on, the purpose it fulfils). See
`conflux/src/conflux/pedigree/design.md`. fancy_types gives them their
recipes and kinds, and nothing in the core depends on them.

## 5. Performance

Measured in phase 0 (`docs/baseline.md`):

- **The costs are algorithmic first.** Every `Value` edit replays the whole
  log (1,000 appends: 3 s), and `drop_redundant` replays once per change
  (10,000 changes: 54 s). The core keeps a current state that a write
  applies one edit to, and persistent values make copies, keyframes and
  rollback cost nothing.
- **Change digests** cost 1.9 µs in Python and are recomputed on every
  pass; in Rust they cost 0.2 µs, once.
- **Crossing from Python** is most of the cost of hashing a Python state
  (100k nodes: Rust 1.9 ms, binding 6.7 ms, current Python 9.2 ms), so states
  belong in the core, not converted for each call.
- **star_seed spends about 4% of a tick in fancy_types**, mostly
  `rebase`'s deep copies. Its own ledger is the larger cost; it gains most
  when its state becomes the core's values.

Targets for phases 1–2, checked by `bench/bench_fancy.py` at the same
sizes: every operation linear in the changes it touches; reading a value
O(1) after a write; `drop_redundant` no worse than n log n; merge, sync and
replay at least 10× faster than the baseline.

## 6. Plan

| phase | what | done when |
|-------|------|-----------|
| 0 | Baseline benchmarks of the current Python. The recipe spec. `fj1` and `fb1` in `fancy_core`, with their golden corpus. `fancy_py` builds and hashes from Python. | Done: Rust and the binding reproduce the corpus; baseline numbers recorded. |
| 1 | `Change` and the log under `Versioned` in the core; hashing, conflux and star_seed on the new recipes. | Done: all tests pass, with those that pinned old hash bytes updated. |
| 2 | Persistent values; squash (with `drop_redundant` no longer quadratic), horizon, `Value`, dependent and domains in the core; callbacks at all three levels. | Tests pass; benchmarks meet the targets. |
| 3 | `Store`/`Refs`: directory and memory stores, the hydration cache, `layered`, `placed`, `kept`; lazily loaded logs. | conflux and star_seed run on it, their stores made afresh. |
| 4 | A Merkle recipe, and a binary encoding if still needed. | Their corpora; measured speedups. |
| 5 | pedigree's quality instances (its own design). | See `pedigree/design.md`. |

Phase 5 needs only phase 0's recipes, so it can run beside phases 1–4.

## Open questions

None for the core at present.

Settled on 2026-12-28:

- Rust is the reference; Python is a binding, important but secondary.
- No backwards compatibility: old hashes and stores are made again, never
  migrated.
- Canonical JSON follows `serde_json`.
- Storage defaults to files at rest and memory in use, with light
  hydration; databases are user-supplied stores.
- maturin and PyO3 are installed.
- The code tools are pedigree's (quality instances), with `self`
  attributes counted as bound names, for now.
