# General guideline:
- Prefer functions and named data types.  
- Use clear functional style with simple composable function where appropriate.  
- Name things with some specificity, subject_verb_object.  if a method then verb_object where appropriate.     
- Focus on clean architecture with few options.  Classes are cheap, understanding is not.  
- Let complexity be a composable dimension not an integral feature.     
- Feed forward (PLAN.md, "Feed forward"): make new values, don't change old ones; emit results and let others react; a thing never holds its own hash; dependencies point one way, and a project never reaches up to its parents or across to its siblings.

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
Separate projects in one checkout. Run each one's commands from its own folder. One Python for all of them: the venv at `.venv` (Python 3.15), made by `scripts/setup_python`, with every project installed in it editable. Activate it (`source .venv/bin/activate`) before running anything: `python` and `pytest` mean the venv's, and every project's scripts and `build_core` run the `python` on PATH. The root `init.sh` puts each project's `scripts/` on PATH and never activates a venv.

| folder | what | needs |
|---|---|---|
| `fancy_types` | conflict-free data types, on a Rust core | the core built |
| `fancy_data_store` | versioned data at rest: objects, histories, reading git; ff's plumbing | `fancy_types` |
| `ff` | version control, command `ff`: the porcelain | `fancy_data_store` |
| `pedigree` | a hash per Python definition, and tags on them | `fancy_data_store`, `ff` |
| `ii` | issue tracking, an `ff` plugin | `fancy_data_store`, `ff` |
| `star_seed` | the game, its peers synced by `fancy_types` | `fancy_types` |

Packages are named for their projects: `ff`, `ii`, `pedigree`, `fancy_data_store`. `ii` and `pedigree` keep their own stores (`.ii`, `.pp`), declared as store domains of an ff project. Tests that run ff use `ff.testing`.

`az` is a git submodule with its own CLAUDE.md. Generated data goes in the workspace, `$WORKSPACE/<purpose>_<hash>/` (`fancy_types.workspace`; PLAN.md, "The workspace"): never write it anywhere else. `workspace` and the old `runs` are ignored by git: don't read or edit them as source.

## Commands
- One test file, from the project's folder: `pytest -q tests/test_cli.py`
- `fancy_types`, `fancy_data_store`, `ff`, `pedigree`, `ii`: `pytest -q` (seconds each)
- `star_seed`: `pytest -q tests` (over a minute; name one file while working)
- Rust, in `fancy_types`: `cargo test`, `cargo clippy --workspace`, `cargo fmt`
- Build the core, in `fancy_types`: `scripts/build_core` (for the active `python`)
- Build the game's native geometry, in `star_seed`: `scripts/build_native`
- Timing tests, from the root: `scripts/test_performance` (Rust `#[ignore = "performance..."]` in release, Python `@pytest.mark.performance`). The unit suites above leave them out; mark a new timing test so too.

## When Finished
Put a summary of work done in the temp commit message file.   

## Gotchas
- Python loads a built copy of the Rust. After changing Rust, build it again before running Python, or the tests check the old code.
- A change breaks what's built on it, so run their tests too: `fancy_types` is under all the others (`star_seed` included), `fancy_data_store` under `ff`, `pedigree` and `ii`, and `ff` under `pedigree` and `ii`.
- Name a content address `hash`, not `digest`.
- Hashes and stores have no backwards compatibility: make old ones again, don't write migrations.
