---
name: test-fancy
description: Build what's needed and run every test suite a change could have broken, across fancy_types, fancy_data_store, ff, pedigree, ii and star_seed. Use when a change is finished, before a commit, or when asked to run the tests.
argument-hint: "[all]"
---
Test what the current changes could have broken. With `all`, run everything: $ARGUMENTS

1. See what changed: `git status --short` and `git diff --stat HEAD`.
2. Pick the suites:
   - `fancy_types`: its own, then `fancy_data_store`, `ff`, `pedigree`, `ii` and `star_seed`, which are built on it.
   - `fancy_data_store`: its own, then `ff`, `pedigree` and `ii`.
   - `ff`: its own, then `pedigree` and `ii`, which are built on it.
   - `pedigree`, `ii` or `star_seed`: its own.
3. Activate the venv first (`source .venv/bin/activate` at the root): the scripts and `build_core` run the `python` on PATH. If Rust changed, build it before any Python runs:
   - `fancy_types/crates`: in `fancy_types`, run `cargo test`, `cargo clippy --workspace`, then `scripts/build_core`.
   - `star_seed/native`: `star_seed/scripts/build_native`.
4. Run each suite from its own folder with `pytest -q`. For `star_seed` add `tests`; it takes over a minute, so run it last. These leave the timing tests out; if the change touches a hot path, also run `scripts/test_performance` from the root.
5. For each failure, find out whether the change caused it. If the test and the code don't share anything with the change, check it at HEAD in a temporary `git worktree`: build the core there first, and put the worktree's `fancy_types/src`, `fancy_data_store/src`, `ff/src`, `pedigree/src`, `ii/src` and `star_seed/src` on PYTHONPATH, since the venv's editable installs point at this checkout. Don't stash or discard work in this checkout.
6. Report the counts per suite as pytest printed them. List failures the change caused apart from those already there. Never edit a test only to make it pass: say what it expected and what it got.
