# Plan: one Python, then a thinner fancy_types


| file | change |
|---|---|
| `fancy_types/scripts/build_core` | no arguments: build for `.venv/bin/python` (or `maturin develop`); drop the per-Python target dirs |
| `fancy_types/src/fancy_types/_core.cpython-312-darwin.so` | delete it; the build hook checks every `_core*.so`, so a stale one blocks tests |
| `.claude/hooks/check_native_built` | the build command it prints loses its Python argument |
| `.claude/hooks/format_file` | drop the `python3.12 -m black` fallback |
| `.claude/skills/*` | `build_core` without arguments; `python3.12` becomes `.venv/bin/python` |
| `CLAUDE.md` | "Scripts run on python3.12, pytest may run on another" becomes "one venv, `.venv`, Python 3.15" |
| `conflux/scripts/ez_pytest_python` | delete it |
| `star_seed/scripts/star_seed` | your edit; I'd leave it for you. With the editable install, the PYTHONPATH export goes, and `python3.12` becomes the venv's python (or just `.venv/bin/star_seed`) |
| `star_seed/tests/conftest.py` | the `sys.path` change goes (its TODO asks for this) |
| `init.sh`, `conflux/init.sh`, the READMEs | `PYTHONPATH=... python3.12` becomes `source .venv/bin/activate` |

### Claude Code's PATH

VS Code started from the Dock doesn't have `/opt/homebrew/bin` on PATH, so
in Claude's shell `pytest`, `cargo` and `python3.*` aren't found by name.
Either start VS Code from a terminal (`code .`), or add this to
`.claude/settings.json`:

```json
"env": {
  "PATH": "/Users/andrew/Dev/fancy/.venv/bin:/opt/homebrew/bin:/Users/andrew/.cargo/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
}
```

With `.venv/bin` first, `python` and `pytest` are the venv's everywhere.

## Part 2: a thinner fancy_types

**Done** (2026-12-29), steps 1–4, with these differences from the plan:

- Step 1: the check is generic, `Log::write_checked`, and every negative
  index on an edit's path is written as a position (`value::payload_to_write`),
  not only `v[-1] = x`'s. `+=` (ints only) and `set_in`/`delete_in` (a path
  is needed) keep their Python checks: the edits themselves allow more.
- Step 2: refs of your own (`RefsLike`) work too, as stores do. The at-rest
  methods keep the thread attached: a log's rules may be Python.
- Step 3: `stale`, `propagate`, `drift`, `update` and `source_hash` were
  deleted, as suggested; the tests re-pin with `plan` and `become`.
- Step 4: `as_dict` stays: conflux's tests use it.

Following the move-to-rust skill: measure first, write each move in the core
with tests, bind it thinly, delete the Python, then run fancy_types, conflux
and star_seed and update `docs/design.md`, `docs/baseline.md` and `README.md`.

The Python is about 2,100 lines. Conflux and star_seed use a small part of
what fancy_types exports:

- **dependent:** `Dependent` (`become`, `spec`), `Spec`, `Drift`, `plan`.
- **domains:** `Domain`, `Domains`, `KindRule`, `register_kind`,
  `KIND_RULES`, `show_value`, `parse`, `dump`, `configure`, `by_name`,
  `described`, `equation_text`, `configuration_id`, `parse_value`; and
  `add`, `assign` and `remove` for conflux's domain files.
- **everything else:** `change`, `hashing`, `versioned`, `squash.Keyframe`,
  `horizon`, `store`, `lists.as_list`.

### 1. Value's checks move into the core

`__setitem__`, `append`, `add`, `+=`, `set_in` and `delete_in` each check
the edit in Python (the kind, a list index's range, a negative index made
positive, a set member being a scalar), then encode it and write. The core's
`apply_edit` already knows these rules, so they live in two places.

- Core: `ValueLog::write_edit(replica, edit)`. It makes a negative list index
  positive (recorded as the position it means now), applies the edit to the
  current state, and writes the change only if that worked, under the same
  error types as today (IndexError, TypeError, ValueError).
- Python: each method becomes `self.log.write_edit(self._replica, [...])`.
  `encode_edit` stays only as the `encode` that `Versioned` needs.
- `Value.__init__`'s `encode` and `decode` stay, for `Versioned` and squash's
  `Run`.
- Tests: every bad edit raises and writes nothing (no change in the log).

### 2. at_rest's logic moves into the core

`save` loops (read the ref, take it, check whether anything is new, save,
swap, repeat). `take` decides whether to rebase onto the head's keyframe or
to check that both logs started from the same state. `changes_at_rest`
looks for a missing change by hand. All of it is plain logic over the store,
the refs and the log, which are all core objects already.

- Core: `Log::save_at(store, refs, name, state_json)` and
  `Log::take_at(store, head)`, which returns the head's keyframe to rebase
  onto (if any), and a `changes_at_rest(store, head)` that errors on a
  missing change. Both log types (`Log`, `ValueLog`) get them through the
  existing macro.
- Python stays: `StateCodec` (the extension point), and functions of a line
  or two each that call `codec.to_json` or `codec.of_json` and the core.
- About 240 lines become about 100.

### 3. dependent.py keeps what's used

- Delete (used only inside the module, or not at all): `uses`, `cyclic`,
  `hashes`, `as_tuples` (the core reads `.content` and `.depends` by
  attribute instead), `depend_all` (folded into `become`).
- Decide: `stale`, `propagate`, `Dependent.stale` and `Dependent.update`,
  `drift`, `source_hash`. Only tests use them. They're what makes Dependent
  "reactive", and the design doc keeps them in Python on purpose. My
  suggestion: delete them now, and bring `propagate` back in the core when
  pedigree needs it. `pin_changes` stays inside `become`.
- `Node` stays, as the protocol `plan` takes.

### 4. domains.py stops converting tuples

- The core reads `Domain` fields by attribute and takes `KIND_RULES` as it
  is, so `as_tuple` and `rules_table` go, along with the
  `Domain(*fields)` rebuilds where possible.
- `configure(domains, value_of=None)` replaces the `declared_value`
  sentinel.
- Delete: `lookup` and `as_dict` (tests only; conflux has its own `lookup`),
  and `rule_of`, folded into `equation_text`, its only caller.
- `Domains` (the Value) loses the copied `held` dicts: `declare` and `remove`
  ask the log (`self.log.has`, `self.log.item`) instead.

### Not now

- `Memo`, `squash.Run` and `combine_with`, and the kind registry: these are
  Python on purpose, since users pass them in.
- `Versioned.trace` replays in Python through the user's `apply`; it stays.

### Order

1, 2, 3, 4. Steps 1 and 2 are core work with measurements; 3 and 4 are mostly
deletions and can go together. Each ends with all three suites passing.

## Part 3: names in the Rust core

Status: done. All suites pass (star_seed's two config failures are the
user's `game_config.json` edits); clippy is clean; `scripts/test_performance`
passes.

Changed from the table while doing it:

- `Change.of_body` and `change.body()` stay (`x_of`, and the read it pairs
  with). `value::canonical_of` and `step_value` stay too.
- `Versioned.value` and `Value.value` stay: a plain read. Python's own
  container names (`append`, `add`) stay.
- `Log::active`/`active_through`/`undone` became `applied_changes`,
  `applied_changes_through` and `undone_hashes`, the names Python used
  (`Versioned.applied`), rather than `find_*`.
- `Versioned.write` and `Value.write` are `write_edit` (they write an edit;
  the core log's `write_change` writes a payload).
- The rest: `Versioned` `trace_changes`, `squash_changes`, `make_keyframe`,
  `pull_changes`, `pull_required_changes`, `sync_changes`,
  `sync_required_changes`; `Memo.remember_result`; the core log's
  `missing_hashes`, `lacking_changes`, `lacking_changes_from`,
  `get_changes`, `current_state`, `find_required`; `ValueLog`'s
  `copy_state`, `state_type_name`, `state_length`, `is_state_truthy`,
  `state_item`, `has_state_key`, `has_same_state`.
- The clashes became `x_of`: `recipe::hash_of_body` against
  `dependent::hash_of_node`, and `recipe::serde_value_of_json` against
  `value::value_of_json`.
- rest: `take_head`, `load_log`, `save_log`, `settle_log`, `head_history`,
  `changes_of_head`, `hash_head`, `put_log_changes`,
  `changes_missing_from_log` (Rust, the Python log methods and
  `at_rest`). The private `take_head` became `take_read_head`.
- Not renamed: conflux's and star_seed's own APIs (conflux commands,
  star_seed's `Ledger.write/merge/rebase`), and `change.ordered` and
  `replay`.

### The rules used

1. A function or method that does something is `verb_object`; on a type or
   in a module, the type or module is the subject (`log.merge_changes`,
   `rest::save_log`, `store.put_object`).
2. A boolean is `is_...` or `has_...`.
3. Kept as they are:
   - a read of what a thing holds is a noun (`change.clock()`,
     `log.changes()`, `log.hashes()`, `log.len()`), as Rust does;
   - `new`, `x_of(y)` ("the x of y": `hash_of`, `domain_of`, `horizon_of`),
     and std trait methods (`fmt`, `eq`, `from_str`);
   - type names that are nouns (`Change`, `Hash`, `Log`, `Value`, `Head`).
4. One name per thing: where Rust and the binding differ now, both take
   the clearer one. Two functions never share a name across modules.

### Renames

| where | now | becomes | why |
|---|---|---|---|
| store `Store` | `put` / `get` / `has` | `put_object` / `get_object` / `has_object` | says what is put; matches `put_change`, `get_change` |
| store `Store` | `retain` | `retain_objects` | |
| store | `checked` | `check_object_hash` | adjective, said nothing |
| store `Meta` | `of` | `of_object` | |
| compose | `Cached`, `Layered`, `Placed`, `Kept` | `CachedStore`, `LayeredStore`, `PlacedStore`, `KeptStore` | like `DirStore`, `PackStore`; Python `cached()` etc. become `cached_store()` etc., like `dir_store()` |
| compose | `Choose`, `Keep` | `ChooseStore`, `KeepObject` | |
| compose `KeptStore` | `resident` | `resident_count` | like `pack_count` |
| pack | `HEADER` | `PACK_HEADER` | |
| refs `Refs` | `read` / `swap` / `names` | `read_ref` / `swap_ref` / `list_names` | Python's `RefsLike` too |
| change `Change` | `combining` | `combine_run` | |
| change `Change` | `body` / `of_body` | `encode_body` / `decode_body` | `body` hides that it builds bytes |
| change `ClockOrder` | `of` | `of_change` | |
| log `Log` | `write` / `write_checked` | `write_change` / `write_change_checked` | |
| log `Log` | `merge` | `merge_changes` | |
| log `Log` | `see` | `see_clock` | it moves the clock past one seen elsewhere |
| log `Log` | `retire` | `retire_change` | |
| log `Log` | `replace` | `replace_run` | |
| log `Log` | `rebase` | `rebase_onto` | |
| log `Log` | `get` / `holds` | `get_change` / `has_change` | |
| log `Log` | `undone` / `active` / `active_through` | `find_undone` / `find_active` / `find_active_through` | computed, not held |
| log `Log` | `retired_at` | `retired_with_clocks` | |
| log `Log` | `value` | `state` | the binding says `state` already, and `state_through` |
| log `Rules` | `key` / `undoes` / `step` / `snapshot` | `order_key` / `hash_undone_by` / `step_state` / `snapshot_state` | Python rules people write change too |
| recipe | `hash_of` | `hash_body` | clashed with `dependent::hash_of` |
| recipe | `value_of_json` | `parse_recipe_json` | clashed with `value::value_of_json` |
| recipe | `change_body` | `encode_change_body` | |
| value | `value_of_json` | `parse_value_json` | |
| value | `canonical_of` | `encode_canonical` | |
| value | `step_value` | `step_value_state` | `step_state` for Value, by rule 1 |
| dependent | `components` | `find_components` | |
| dependent | `cyclic` | `is_cyclic` | |
| dependent | `plan` | `plan_updates` | |
| dependent | `Spec` / `Current` | `NodeSpec` / `CurrentHashes` | |
| domains | `check` / `check_path` | `check_domain` / `check_domain_path` | `check_domain` is the binding's name |
| domains | `parse` / `dump` | `parse_domains` / `dump_domains` | the binding's names |
| domains | `to_line` | `domain_line` | the binding's name |
| domains | `by_name` | `group_by_name` | |
| domains | `parse_value` | `parse_declared_value` | |
| domains `Equation` | `conflict` | `is_conflict` | |
| horizon | `snap_to` | `snap_clock` | |
| required | `required` / `required_values` | `find_required` / `find_required_values` | |
| rest | `take` / `load` / `save` / `settle` | `take_saved` / `load_log` / `save_log` / `settle_log` | |
| rest | `head_hash` | `hash_head` | |
| rest | `put_changes` | `put_log_changes` | |
| rest | `changes_to_take` | `changes_missing_from_log` | |
| rest | `history` | `head_history` | the binding's name |
| rest | `changes_at_rest` | `changes_of_head` | |
| corpus | `check_case` / `fill_case` / `cases_of` | stay | already `verb_object` / `x_of` |

Private helpers get the same treatment as they are touched (`touch` →
`touch_hash`, `refresh` → `refresh_packs`, `visit` → `visit_node`).

### What it costs

The renames reach Python: by rule "names match across Rust and Python",
`Store`, `Refs`, `Change`, the core functions and the Python `Rules` methods
change name, and so do their callers in fancy_types, conflux and star_seed.
A rough count of call sites: `.put(` 70, `.merge(` 67, `.hashes(` 79,
`.read(` 74, `.swap(` 25, `.rebase(` 27. Many share a name with dict and
file methods, so each rename is done by hand, one at a time, with the
suites run after each module.

### Decided

- The Python classes people hold follow too (`Value.merge` →
  `Value.merge_changes`, `Value.rebase` → `Value.rebase_onto`).
- `x_of(y)` stays: "the x of y" reads well.

### Order

store and refs, compose, change, log and `Rules`, recipe and value,
dependent, domains, horizon, required, rest. Each step: rename in Rust, the
binding, and the Python callers; `cargo test`, `build_core`, then all suites.
