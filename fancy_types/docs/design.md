# fancy_types 2: design

Status: agreed in outline; phases 0, 1 and 2 done (see `docs/baseline.md`).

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
  a `Memo`); everything new follows it.
- **Rust first, Python as an interface.** The core is a Rust library that
  needs no Python. The Python API is a binding over it, and an important
  one: conflux's 257 tests, star_seed's 466 and fancy_types' own 147 keep
  passing against it, apart from tests that pin today's hash bytes.
- **Python is thin, and reads like the Rust.** A rule lives once, in the
  core; Python binds it and keeps only the extension points and the
  classes people hold. Names match across the two (`Store.hashes`,
  `Change.hash`, `apply_edit`), so a project can move from one to the
  other.
- **One word: hash.** A content address is a *hash* everywhere: the Rust
  type `Hash`, `hashes()`, `meta.hash`, `Change.hash()`.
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
hash = BLAKE3( recipe ‖ 0x00 ‖ kind ‖ 0x00 ‖ body )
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
  `Hash { recipe, bytes: [u8; 32] }`; in Python, still a `str` (so
  comparisons and dict keys keep working), with `is_hash(text)`. Python
  hashes two ways, named for what's hashed: `object_id(kind, content)`
  for content (fb1) and `json_hash(value, kind)` for structured content
  (fj1).

### Recipes worth adding later

- **A Merkle recipe:** each map and list node hashes its children's hashes,
  so a state's hash after an edit costs the path that changed, not the
  whole state.
- **A binary canonical encoding**, if canonical JSON is still a cost once
  nodes cache their bytes.

## 2. The compiled core

### What moved to Rust

`fancy_core`, module by module (each is the reference; Python calls it):

| module | what | phase |
|---|---|---|
| `recipe` | `fj1`, `fb1`, hashes, kinds | 0 |
| `change` | `Change`, clock order | 1 |
| `log` | the log under `Versioned`: storing, merging, retiring, rebasing, keyframes, the cached state; `write_change_checked` (a change that can't step is never written) | 1 |
| `value` | the persistent value, its canonical JSON, `Value`'s edits, `ValueRules`, `edit_to_write` (negative indices written as positions) | 2 |
| `required` | `find_required` for any rules, and `find_required_values` for Value rules by region | 2 |
| `horizon` | `horizon_of`, `snap_clock`, `agreed_clock`, `diverged_clocks` | 2 |
| `dependent` | `hash_of_node`, `find_components`, `component_hash`, `plan_updates` | 2 |
| `domains` | names, paths, `check_domain`, the line format (`domain_line`), `parse_domains`, `dump_domains`, `configure`, `configuration_id`, `parse_declared_value` | 2 |
| `rest` | heads; `save_log`, `load_log`, `take_head`, `settle_log`, `changes_of_head` for any log, through a `StateCodec` | 3 |

Still Python, on purpose: what is mostly Python objects or extension
points. `squash`'s `Run` and `combine_with` (a user's `diff`); `Memo`;
`StateCodec` and refs or stores of your own (`RefsLike`, `StoreLike`);
the classes people hold (`Value`, `Dependent` and its `become`,
`Domains`) and the dataclasses the core reads by attribute (`Domain`,
`Equation`, `KindRule`, `NodeSpec`); the domain kind registry
(`register_kind`, each kind's `show`) and the list edits (`add`,
`assign`, `remove`). Two checks stay on `Value`'s methods, since the
edits allow more: `+=` takes ints only, and `set_in` and `delete_in` need
a path (`["set_in", [], v]` replaces the whole value, as squash's
`replace_whole` does).

Gone rather than moved, as nothing called them: `Dependent.stale` and
`update`, `stale`, `propagate`, `drift`, `source_hash`, `uses`,
`cyclic`, `hashes`, `depend_all` (re-pin a set with `plan` and each
node's `become`, as conflux does), and domains' `lookup`, `rule_of` and
`declared_value` (`configure` takes `value_of=None`).

### Values (phase 2)

`fancy_core::value::Value` is a JSON-like tree (null, bool, int, float,
string, list, map) plus sets of scalars, built from persistent structures
from the `imbl` crate: RRB vectors for lists, B-trees for maps and sets.
B-trees, not hash tries, because their keys come out sorted, which is the
canonical JSON order, and because two maps that share nodes compare by
skipping the shared ones. A clone is a pointer copy, and an edit copies
only the nodes on its path that are shared.

- **`Value` (Python) runs on it.** Its log is a `_core.ValueLog`: edits are
  decoded from their payload and applied in Rust, checkpoints and keyframes
  are clones, and nothing crosses into Python per change. A subclass picks
  its log by `_make_log`; `Dependent` and `Domains` inherit it.
- **Python sees plain values.** `log.current_state()` is the state converted once
  per write and shared until the next (read it, don't change it); `.value`
  and `v[key]` are new copies. `len`, `bool`, `in` on a dict, and indexing
  read the native value without converting it.
- **Equality is canonical** inside the core: `1`, `1.0` and `True` are
  three values, as are `0.0` and `-0.0`. `Value.__eq__` still answers as
  Python does; `same_value` is the native, stricter comparison.
- **Payloads are canonical JSON** (`encode_edit`), so the same edit is the
  same change everywhere.
- **Every edit is checked before it's written** (`ValueLog.write_edit`,
  which `Value.write_edit` and every edit method use): it's applied to the
  current state, and one that fails raises and leaves no change, so a bad
  edit can't sit in the log until the next read. The step is the one the
  next read would have made, so a write costs no more. A negative list
  index anywhere on its path is written as the position it means now
  (`del v[-1]` and `v.set_in(["a", -1], x)` too, not only `v[-1] = x`), so
  it names the same item after a merge.

Not done: caching each node's canonical bytes, so hashing a state reuses
unchanged subtrees. It belongs with the Merkle recipe (phase 4).

#### What changed for users

No backwards compatibility, so these are new rules, not regressions:

- A `Value` holds JSON values and sets of scalars only: dict keys are
  strings, ints fit in i64 or u64 (beyond, an edit raises OverflowError),
  floats are finite. Python allowed an int key in a dict; the core
  refuses it.
- In a set, `1`, `1.0` and `True` are different members.
- Domain names and kinds can't end in a newline (Python's `$` allowed one).
  Domain files split on `"\n"` only, and a value's candidates are distinct
  by their canonical JSON (`1` and `1.0` are two candidates).
- `hash_of_node` and `plan_updates` give the same hashes as before.

### The log (phase 1)

`fancy_core::log::Log` is the engine under `Versioned`. Its rules are four
functions, a trait in Rust and callables from Python:

```
key(change)            -> where it sorts (None from Python: clock, replica)
undoes(change)         -> the hash it cancels, or None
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
  `Value`'s edits are the core's, one copy (`value::apply_edit`, and
  `fancy_types.value.apply_edit` binds it).
- **The log is public.** `Versioned.log` is the core log, and
  `log.current_state()` its own state, not a copy; anything kept from it must be
  copied, since later steps change it. `.value` is a fresh copy.
  `at_rest` saves and loads through it.
- **Still Python:** the `Memo` (results kept by state key and change hash),
  and `combine_with`'s replay.

### required and squash (phase 2)

`find_required` keeps each offered change, in apply order, unless the target is
reached without it: the result is irredundant. That rule is the reference,
and the core computes it two ways (`fancy_core::required`):

- **For any rules:** the changes before the one on trial are decided, so
  their state is kept and stepped once, not replayed per trial. A trial
  replays the rest beside the state with the change kept, and stops when
  the two are equal: from there they step alike. They're compared at
  distances 1, 2, 4, …, so a state that never converges is compared a
  logarithmic number of times. Worst case (a counter): quadratic steps.
- **For Value rules:** each edit has a region, its path up to the first
  list index. An edit in an unrelated region (neither path a prefix of the
  other) acts the same with or without the change on trial, so a trial
  replays only related edits and compares only the region. A `set_in` that
  makes maps on its way widens the region to the topmost map it makes. An
  overwritten key costs the edits to that key in between.

Random runs check both against the rule as written (a full replay per
change). `drop_redundant` and `Versioned.required_changes` and
`minimal_changes` call the log's `find_required`; `change.find_required`
(with a `view`, for conflux) calls the generic one. A `Run` carries `required`, so a
squash method uses whichever the log has.

`Versioned.pull_changes`, `pull_required_changes`, `sync_changes` and
`sync_required_changes` compare the two logs natively
(`lacking_changes_from`): no hash strings are made. `missing_hashes`,
`hashes` and `get_changes` remain, for syncing across a network.

### The functions users pass

The extension points stay functions, at three levels of effort:

1. **None:** defaults: clock order, no undo, no memo, the whole state as
   the view, declared domain values.
2. **Python callables:** the core calls back into Python (`step`, `key`,
   `undoes`, `view`, `value_of`, a domain kind's `show`). Each call costs
   about a microsecond.
3. **Compiled rules:** a Rust implementation of `log::Rules`, with no
   crossing into Python. `value::ValueRules` is the first, and `Value` is
   built on it (with a Python `key` when the order is a callable).
   `required::find_required_values` is the matching compiled `find_required`.

In Rust the rules are a trait (`Rules`: `order_key`, `hash_undone_by`,
`step_state`, `snapshot_state`), and comparisons are closures (`required::Same`). The Python
bindings wrap callables in the same trait (`PyRules`), so a policy can
start as a lambda and become compiled code. A crate outside fancy_types
providing rules to Python (star_seed's) needs its own binding module for
now; a registry for that is later work.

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
Store   put_object(hash, object)      # content: immutable, by hash
        get_object(hash) -> object | None
        has_object(hash) -> bool
        hashes() -> [hash]

Refs    read_ref(name) -> hash | None # names: the only mutable state
        swap_ref(name, expected, new) -> bool  # compare-and-swap; new None removes
        list_names() -> [name]
```

An object is a kind and a body, kept as `kind ‖ 0 ‖ body`: with its recipe
in front, exactly the bytes its hash hashes, so every copy can be checked
(the directory store checks each read; a store you supply is checked by the
binding). A store never hashes: `store::put_object(store, recipe, kind, body)` names
the object and puts it, refusing fj1 bodies that aren't canonical JSON, and
`put_change` keeps a change as an `fb1` object of kind `change`, named by
its own hash. From Python, `Store.put_object(body, kind)`, `put_value(value,
kind)` and `put_change(change)` do the naming (`fancy_types/store.py`).

A ref name is parts split by `/`, each of ASCII letters, digits, `.`, `_`
and `-`, none empty, none starting with `.` or ending in `.lock`: always a
safe relative path, and never a lock file.

### The default is git-like

Data at rest is in files; data in use is in memory; between them is a thin
layer that loads what is asked for.

```
<root>/packs/<n>.pack    objects, appended one after another
<root>/packs/lock        held while appending or repacking
<root>/refs/<name>       a hash, as text
```

- **Objects** are packed: `repository(root)` is a `pack_store`. A pack is a
  header (`fpack 1\n`), then records, each `u32 LE size ‖ recipe byte ‖
  32-byte hash ‖ kind ‖ 0 ‖ body`. A put is one append to an open file;
  an object already held isn't written again. Nothing is compressed by
  default.
- **The index** (hash to pack and offset) is in memory. It is built by
  reading the packs the first time it's needed, and brought up to date by
  reading only what was appended since, whenever a hash isn't found. So
  processes can share a store: appends take `packs/lock`, and each sees
  what the others put.
- **A crash** mid-append leaves a record cut short at the end of a pack.
  Reading stops there, and the next put starts a new pack, so nothing after
  it is lost. A pack past 64 MiB is full, and the next put starts a new one
  too. A damaged record (a recipe byte that isn't one) is an error; a
  damaged body is found when it's read, as every object is checked against
  its hash.
- **Dropping** is `retain_objects(keep)`, on every store: `keep(meta)` sees each
  object's kind, size, and a change's clock and replica, and what it's false
  of goes. A pack store writes what it keeps to a new pack, syncs it, and
  removes the old ones, so retaining also packs a store's files together.
  It's the one way anything leaves a store.
- **The layout is passed in.** `repository(root, store_at)` takes the
  function that makes the store in `root`, `pack_store` by default, so a
  `Versioned` and how it lies on disk aren't tied together. Loose objects,
  one file each as git keeps them, are `repository(root, dir_store)`:
  `<root>/objects/<recipe>/<2 hex>/<62 hex>`, written to a temporary file
  and renamed into place.
- **In Rust** each sits in its own module: `store` (the trait, objects,
  `Meta`, the memory store), `pack`, `loose`, `compose` (`CachedStore`,
  `LayeredStore`, `PlacedStore`, `KeptStore`), `refs`, and `rest` (logs at rest). Python's
  `fancy_types.store` gathers them in one place.
- **Refs** are swapped the way git does it: a lock file, a re-read to check
  the expected hash, then a rename.
- **In memory** is only what is in use: a log's working state, the changes
  after its base keyframe, and its memo.
- **Hydration** is light by default: an object is read and decoded when
  something asks for it, and kept in a small cache bounded by bytes. The
  only index is a pack store's, in memory; there is no database and nothing
  running in the background.
- **With no root**, a store is memory only, as every `Versioned` is today.
- **Cost** (phase 3, `tests/test_store.py`): putting 10,000 changes takes
  about 2 ms in memory, 61 ms packed and 1.7 s loose (a file each);
  reading them back takes 9 ms, 19 ms and 230 ms, or 10 ms through
  `cached_store`. In Rust, 10,000 small objects put in 78 ms, a fresh store
  indexes them in 0.5 ms, and keeping half of them takes 26 ms.

### More, composed with functions

Nothing beyond the default is an option; it is a function or a store you
pass:

- `layered_store(fast, slow)`: read through the fast store, write to both;
- `placed_store(choose, stores)`: `choose(meta) -> store` decides where each item
  goes;
- `kept_store(keep, store)`: `keep(meta) -> bool` decides what stays resident;
- wrappers for compression or encryption, each a store over a store;
- databases (SQLite, Postgres, an object store) as stores you supply: an
  object with the methods above, or four functions.

What a placement function sees: an item's kind, size, clock, whether it's
final (from the horizon), when it was last read, and its replica.

### History in a log

A `Versioned` goes at rest by functions (`fancy_types/at_rest.py`, over
`fancy_core/src/rest.rs`), not options:

- `write_through(log, store)` puts every change the log holds, and from
  then on each one it takes: written, merged, squashed in or loaded.
- `save_log(log, home, name)` puts the changes, the log's start state (kind
  `log-state`) and a **head** (kind `head`: clock, base, the changes in
  apply order, retired hashes, the state's hash, and the head it
  replaced), then swaps the ref `name` to it. It first takes whatever head
  the ref names, so two replicas saving under one name merge there, and if
  another save swaps first it takes that one too and goes again. A save
  with nothing new leaves the ref alone.
- `load_log(log, home, name)` takes what the ref's head holds: it rebases onto
  the head's keyframe if that's newer, then merges its changes, retires
  what it retired, and moves the clock.
- `settle_log(log, home, name, clock)` saves, rebases onto the keyframe at
  `clock`, and saves again: the folded changes leave memory and stay at
  rest, listed by the head before. `head_history` walks the heads back;
  `changes_of_head` reads a head's changes when something asks.

The functions are `fancy_core::rest`'s, on any log; Python's are one
call each, on `versioned.log`. A Python refs object (`RefsLike`: `read_ref`,
`swap_ref`, `list_names`) works as a store of your own does, and what it raises
reaches the caller.

States are kept as JSON: as they are by default (no codec; a Value's is
converted natively), or through a `StateCodec(to_json, of_json)` for
other states. Cost
(`tests/test_at_rest.py`): a Value of 100,000 changes saves in memory in
about 140 ms, saves again with nothing new in 160 ms, and loads in 210 ms;
10,000 in a directory (packed) save in 73 ms, again in 17 ms, and load in
28 ms. They took 1.9 s and 230 ms as a file a change.

conflux's objects are a pack store (`.cc/objects/packs/`) and its refs are
refs now, with a change kept as the core's change body, every read
checked against its id, and refs swapped. Each star_seed peer's store is a
repository: changes put as they arrive, refs to its recipe and keyframe.
When the peers agree on a newer keyframe it's put, the ref moved, and the
store retains only what the refs name and the changes after the keyframe:
a store is a handful of files whatever the game's length, and a restarted
peer reads only what it needs.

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
- **Change hashes** cost 1.9 µs in Python and are recomputed on every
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

Where phase 2 landed (`docs/baseline.md`, "After phase 2"):

| target | result |
|---|---|
| linear in the changes touched | met for writes, appends, merge, replay, keyframes, sync |
| reading O(1) after a write | met: a write that sorts last applies one edit; the Python view is converted once per write |
| `drop_redundant` n log n | met for Value (100k writes: 0.9 s); a Python counter is still quadratic (10k: 21 s, 3× faster), since it never converges |
| merge, replay 10× | met: 10×, 12× at 100k |
| sync 10× | not met: `Versioned.sync` is 3.8× the baseline (7× phase 1); the time left is merging 100k changes and Python's `Change` objects |

## 6. Plan

| phase | what | done when |
|-------|------|-----------|
| 0 | Baseline benchmarks of the current Python. The recipe spec. `fj1` and `fb1` in `fancy_core`, with their golden corpus. `fancy_py` builds and hashes from Python. | Done: Rust and the binding reproduce the corpus; baseline numbers recorded. |
| 1 | `Change` and the log under `Versioned` in the core; hashing, conflux and star_seed on the new recipes. | Done: all tests pass, with those that pinned old hash bytes updated. |
| 2 | Persistent values; squash (with `drop_redundant` no longer quadratic), horizon, `Value`, dependent and domains in the core; callbacks at all three levels. | Done: all tests pass; targets met but for sync (3.8×) and `drop_redundant` on a counter (see Performance). |
| 3 | `Store`/`Refs`: directory and memory stores, the hydration cache, `layered`, `placed`, `kept`; lazily loaded logs. | conflux and star_seed run on it, their stores made afresh. Done: stores, refs and compositions (`store.rs`, `loose.rs`, `compose.rs`, `refs.rs`, `store.py`); the packed store and `retain` (`pack.rs`); logs at rest (`rest.rs`, `at_rest.py`); conflux's objects and refs, and star_seed's peer stores, on them, star_seed's dropping what its keyframes fold in. |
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
