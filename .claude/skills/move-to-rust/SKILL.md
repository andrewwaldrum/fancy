---
name: move-to-rust
description: Move a piece of fancy_types from Python into the Rust core, with its binding, tests and measurements.
argument-hint: "[module or function]"
disable-model-invocation: true
---
Move this into the Rust core: $ARGUMENTS

Read `fancy_types/docs/design.md` first (Principles, and "What moved to Rust"). It lists what stays in Python on purpose: if this is on that list, stop and ask.

1. **Plan.** Say what moves, what stays in Python (extension points, the classes people hold), and which names both sides will share. Wait for a yes.
2. **Measure.** Take "before" numbers, as in the `bench-compare` skill.
3. **Core.** Write it in `crates/fancy_core` with no Python in it, and tests for edge cases, limits and malformed input. If it hashes anything, use an existing recipe or add a new one with corpus cases.
4. **Binding.** Bind it in `crates/fancy_py`, thinly. Run `scripts/build_core python3.12 python3.15`.
5. **Python.** Call the core and delete the Python it replaces. A rule lives in one place, so don't keep the old version as a fallback.
6. **Check.** Follow the `test-fancy` skill: `fancy_types`, `conflux` and `star_seed` all have to pass.
7. **Record.** Take "after" numbers, then update the module table in `docs/design.md`, the numbers in `docs/baseline.md` and the file list in `README.md`.
