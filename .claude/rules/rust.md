---
paths:
  - "**/*.rs"
  - "**/Cargo.toml"
  - "fancy_types/corpus/**"
---
# Rust

## fancy_types
- The Rust core is the reference. A rule lives once, in `fancy_core`; `fancy_py` only binds it, and Python keeps the extension points and the classes people hold.
- `fancy_core` needs no Python: nothing from PyO3 goes in it.
- Names match across Rust and Python (`Store.hashes`, `Change.hash`, `apply_edit`).
- A recipe never changes. To hash differently, add a new recipe to `docs/recipes.md` and new cases to `corpus/recipes.jsonl`. Never edit what an existing case makes, even to get a test passing.
- Build with `scripts/build_core`, not a plain `cargo build`: it puts the binding where Python loads it, for the active `python` (activate the venv first).

## star_seed/native
- `native/src/lib.rs` and the Python in `fractal.py` and `motion.py` must give the same answers to the last bit, since peers may run either. Change both together and run `tests/test_native.py`.
- It isn't laid out by rustfmt. Don't reformat it as part of another change.
