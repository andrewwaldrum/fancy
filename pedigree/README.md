# pedigree

A hash for every definition in some Python code, which changes when it or
anything it depends on changes; and tags on those hashes that hold while
it's all unchanged. Built on [fancy_types](../fancy_types/README.md); it
reads code from git or [ff](../ff/README.md) (its `source_control`) and
keeps its store, `.pp`, as an ff store. Its code is still
`conflux.pedigree`, until the renames in [PLAN.md](../PLAN.md).

```
pedigree/
  src/conflux/pedigree/   scan, link, state, store, workbook, cli, pytest plugin
  scripts/                pedigree_diff, _good, _log, _tree, _unit; example_workflow (a tour)
  tests/                  unittest suite
```

Run from this directory, in the checkout's venv: `pytest -q`.

## Use

`pedigree` gives every module, class, function, method, and module-level
value in some Python code a hash that moves when it, or anything it
depends on, changes, however indirectly; and boolean tags on those hashes
that hold while nothing under them changes.

```sh
pedigree list                          # every definition here: hash, file:line, name
pedigree diff main                     # what moved from main to the work tree, and why
pedigree diff HEAD~3 HEAD src          # between revisions (git or cit), under src
pedigree record src tests              # save into .pp; show what moved
pedigree show conflux.vcs.repo.Repo   # its pedigree, tags, and pins
pedigree tag Dev.Good --at v1.0        # everything as it was at a revision
pedigree find Dev.Good                 # what has a tag now
pedigree workbook --out quality.csv    # tags as CSV: edit it in a spreadsheet ...
pedigree ingest quality.csv            # ... then read it back: changed cells become events
pedigree init                          # make .pp a cit store
pytest --pedigree    # tag Tested.Unit per test
```

Revisions are read from the nearest repository's objects (git's
`ls-tree`/`cat-file`, or cit's commits, instances, and blobs); nothing is
checked out.

- **Versions** (`Domains`): a definition's own version is its code as
  parsed (formatting, comments, and docstrings don't count); a package's
  is its release ("python" is the standard library at the running version).
- **Pedigree** (a `Dependent` per definition): its content plus the
  pedigree of everything it pins. Pins are hashed by version, not name, so
  code that only moves keeps its pedigree, moves nothing else, and is
  reported as `moved from`. Definitions in a cycle share a component hash.
- **Store**: `.pp` at the project root (or the nearest `.pp`, `--pp DIR`,
  or `$PEDIGREE_PP`). `pedigree.jsonl` and `domains.jsonl` are the
  snapshot; `events/<ab>/<hash>.jsonl` is append-only, one event per line
  ("Tested.Unit" true, by whom, when, a note). Tags are booleans, not
  levels: the latest event for a tag decides. After `pedigree init`, `.pp`
  is a cit store like `.ii`: each write is committed there, and `cit serve`
  syncs it.

- **Tested.Unit, per test**: with the pytest plugin, each passing test
  tags itself and everything it reaches; each failing one clears the tag on
  all it reaches (a definition under both is cleared). A `-k` run changes
  only what it ran. It records the `pedigree_paths` ini option (default:
  the folder pytest runs from) first, so tags land on the code as tested.
- **Workbooks**: `pedigree workbook` writes one row per definition (name,
  kind, where, pedigree, note) and one column per tag: 1 set, 0 cleared,
  blank never set. Edit cells, add a tag column, fill in notes; `pedigree
  ingest` turns each changed cell into an event on that row's pedigree,
  the code as it was when written (`--check` shows them first). Blank
  cells change nothing.

Scripts in `scripts/`:

```sh
scripts/example_workflow           # a tour: snapshot, pedigree, change, branch, merge
scripts/pedigree_unit -k sync      # pytest with the plugin: Tested.Unit per test
scripts/pedigree_good HEAD src     # tag every definition at a revision Dev.Good
scripts/pedigree_diff main         # what moved between revisions (or the work tree)
scripts/pedigree_log 5 src         # what moved at each of the last 5 git commits
scripts/pedigree_tree v1.0 src     # every pedigree at a revision
scripts/ez_cit status              # cit, pedigree, python from this src
scripts/ez_pedigree status         # (`source init.sh` puts scripts/ on PATH)
scripts/echo_notice step "what"    # "[step] what", in colour on a terminal
scripts/replace_once FILE OLD NEW  # replace the first OLD, literally
```

Revisions are read through fancy_data_store's `source_control`: ff's
`find_source_control` (`conflux.vcs.cit_util`) gives the nearest repository
as a `GitUtil` or a `CitUtil`, which answer the
same questions (`list_files(rev)`, `read_blobs`, `read_files(rev)`,
`list_work_files`, `head_commit`, `current_branch`, `is_dirty(paths)`), so
pedigree, `cc_snapshot.py`, and the benchmarks never call git themselves.

