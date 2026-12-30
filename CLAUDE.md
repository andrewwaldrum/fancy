# General guideline:
- Prefer functions and named data types.  
- Use clear functional style with simple composable function where appropriate.  
- Name things with some specificity, subject_verb_object.  if a method then verb_object where appropriate.     
- Focus on clean architecture with few options.  Classes are cheap, understanding is not.  
- Let complexity be a composable dimension not an integral feature.     

## Testing
- Test all edge cases, mins, maxes, malformed input, exceptions.
- Test performance.  slower is not a failure but should be known.
- for larger systems create integration testing of non-trivial size. 

## Python:
- prefer functions over classes.
- prefer named types over primitives, for clarity.  
- Favor dataclasses and type hints where appropriate. 
- In function(where appropriate) have an option to give a list or a single value and creating a list from the value.  
- Use region, endregion to delineate logical code groups.

## Bash
- Before writing or changing a script, read `.claude/rules/bash.md`.

# This repo
Separate projects in one checkout. Run each one's commands from its own folder. One Python for all of them: the venv at `.venv` (Python 3.15), made by `scripts/setup_python`, with every project installed in it editable. `python` and `pytest` mean the venv's (`.venv/bin/python`, `.venv/bin/pytest`).

| folder | what | needs |
|---|---|---|
| `.` (`src/fancy`) | Stores, and `ff`, a version control tool on them | nothing |
| `fancy_types` | conflict-free data types, on a Rust core | the core built |
| `conflux` | `cit` (version control) and `pedigree` | `fancy_types` |
| `star_seed` | the game, its peers synced by `fancy_types` | `fancy_types` |

`az` is a git submodule with its own CLAUDE.md. `cc-copy`, `ff_playground` and `runs` are ignored by git: don't read or edit them as source.

## Commands
- One test file, from the project's folder: `pytest -q tests/test_store.py`
- `.`, `fancy_types`, `conflux`: `pytest -q` (seconds each)
- `star_seed`: `pytest -q tests` (over a minute; name one file while working)
- Rust, in `fancy_types`: `cargo test`, `cargo clippy --workspace`, `cargo fmt`
- Build the core, in `fancy_types`: `scripts/build_core` (for the venv's Python)
- Build the game's native geometry, in `star_seed`: `scripts/build_native`
- Timing tests, from the root: `scripts/test_performance` (Rust `#[ignore = "performance..."]` in release, Python `@pytest.mark.performance`). The unit suites above leave them out; mark a new timing test so too.

## Gotchas
- Python loads a built copy of the Rust. After changing Rust, build it again before running Python, or the tests check the old code.
- A change to `fancy_types` can break `conflux` and `star_seed`: run their tests too.
- Name a content address `hash`, not `digest`.
- Hashes and stores have no backwards compatibility: make old ones again, don't write migrations.
