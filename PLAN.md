# Plan: ff, pedigree and ii as their own projects

conflux was one project holding three tools. Its files are now split into three
projects beside `fancy_types`, with no code changed:

| folder | the tool | code (for now) | needs |
|---|---|---|---|
| `ff` | version control, command `cit` | `conflux.vcs`, `conflux.source_control` | `fancy_types` |
| `pedigree` | a hash per Python definition, and tags | `conflux.pedigree` | `fancy_types`, `ff` |
| `ii` | issue tracking | `conflux.vcs.tracker`, `.graph`, `.ii`, `.plugins.issues` | `fancy_types`, `ff` |

Every module kept its dotted name. To do that, `conflux`, `conflux.vcs` and
`conflux.vcs.plugins` are namespace packages spread over the three `src`
folders. Their `__init__.py` files held only docstrings; those are in git
(`git show HEAD:conflux/src/conflux/vcs/__init__.py`, and the same for
`conflux/__init__.py` and `vcs/plugins/__init__.py`), ready to be the new
packages' docstrings. The one code edit was `tests/sources.py`, now in all
three projects: a namespace package has no `__file__`.

## What is still joined

- **ff loads ii.** `registry.BUILTIN` lists `conflux.vcs.plugins.issues`, so
  `cit` needs ii installed. ff's `pyproject.toml` doesn't name ii (that
  would be a cycle), and its pytest `pythonpath` adds `../ii/src`.
- **ii's code lives in ff's package**, `conflux.vcs`, and imports its
  internals: `commands`, `completers`, `history`, `objects`, `plugin`, `repo`.
- **ii's tests use ff's test `Sandbox`** (`ff/tests/test_vcs_cli.py`), through
  `../ff/tests` on their `pythonpath`.
- **pedigree reaches into ff** in two places: `source_control.CitUtil`
  (reading cit revisions) and `store_versioning` (`.pp` as a cit store). Both
  import ff lazily; the rest of pedigree works on plain folders and git.
- **`source_control`** (git and cit behind one interface) is in ff, though
  pedigree is its main user. ff's `benchmarks/run.py` and
  `scripts/cc_snapshot.py` use it too.

## 1. Renames inside each project

Do one project at a time, ff first, since the others import it. Run every
suite after each step. There's no backward compatibility, so make old
repositories again rather than migrating them.

**ff**
- Package `conflux.vcs` becomes `ff` (`ff/src/ff/`), and
  `conflux.source_control` becomes `ff.source_control`. Make the old
  `vcs/__init__.py` docstring `ff/__init__.py`'s.
- Command `cit` becomes `ff`: `[project.scripts]`, the `cit completion`
  output, `shell/cit.bash` and `shell/cit.zsh` (to `ff.bash` and `ff.zsh`),
  and about 120 mentions of `cit` in help text and docstrings.
- Repository folder `.cc` becomes `.ff`: `repo.DIR`, `IGNORE_FILE`
  (`.ccignore` to `.ffignore`), `CitUtil.marker`, and `.cc/config.json` in
  help text.
- Environment variables `CIT_CONFIG` and `CIT_CACHE` become `FF_CONFIG` and
  `FF_CACHE`, and `~/.config/cit` and `~/.cache/cit` become `.../ff`
  (`registry.user_config_path`, `index_path`).
- Names:
  - `CitUtil` becomes `FfUtil` and `cit_util.py` becomes `ff_util.py`;
  - in pedigree, `is_cit_store` becomes `is_ff_store`;
  - `scripts/ez_cit` becomes `ez_ff`, `cc_snapshot.py` becomes
    `ff_snapshot.py`, and `examples/cc_example.py` becomes `ff_example.py`;
  - the remaining `cc` names and docstrings (about 26) follow.
- Give ff a public test helper, `ff.testing` (`Sandbox` from
  `test_vcs_cli.py`), so ii and pedigree stop importing ff's tests.

**pedigree**
- `conflux.pedigree` becomes `pedigree` (`pedigree/src/pedigree/`), with
  scripts `pedigree=pedigree.cli:main` and pytest11
  `pedigree=pedigree.pytest_plugin`.
- `store_versioning` ("the one place pedigree meets cit") becomes the ff
  plugin of step 2.
- Decide where `source_control` belongs. If pedigree is its main user, it
  could be a small project of its own, with git first and ff as one more
  backend. That keeps pedigree usable with no ff at all.

**ii**
- `conflux.vcs.tracker`, `.graph`, `.ii` and `.plugins.issues` become
  `ii.tracker`, `ii.graph`, `ii.cli` and `ii.ff_plugin`
  (`ii/src/ii/`), with script `ii=ii.cli:main`.
- `graph` (cycles, what's ready or blocked) uses nothing of ff's. It could
  move to fancy_types, or stay in ii.

After all three, the `conflux` namespace is empty and the `tests/sources.py`
copies collapse back to one line each.

## 2. Plugged into ff, and still on their own

The behaviour to reach:
- ff knows nothing of pedigree or ii.
- Initializing one of them inside an ff project plugs it in.
- Each still runs as its own command.

- **No built-in issues.** Take `issues` out of `registry.BUILTIN`. ff ships
  only its own commands.
- **Plugins found by entry point.** ff looks up an entry-point group
  (`ff.plugins`). ii declares `issues = "ii.ff_plugin"`, and pedigree
  declares its own. The registry already has "project" plugins from a
  repository's config: entry points only name what's installed, and the
  project's config picks which ones it uses.
- **`init` plugs in.** Run inside an ff repository, `ii init` or
  `pedigree init`:
  1. makes its store (`.ii`, `.pp`) and declares it as a domain in
     `domains.jsonl`, as ii's `store` domain and pedigree's
     `init_store` already do;
  2. adds its plugin to the repository's `.ff/config.json` `"plugins"`
     list.

  `ff issues ...` and `ff pedigree ...` then work in that project, and a
  clone gets them by having the tool installed.
- **Standalone too.** `ii` stays its own command (today it's `cit issues`
  with the words moved about). It keeps using ff as a library for its
  store's history. `pedigree` keeps working on plain folders and git with
  no ff repository; ff is needed only to version `.pp`. That makes ff an
  optional extra for pedigree (`pedigree[ff]`) once `source_control` stops
  living in ff.
- **One-way dependencies.** ii depends on ff, and pedigree depends on ff
  only optionally. ff depends on neither, so its suite runs without them.
  Plugin tests in ff use `examples/plugins`.

## 3. fancy_types as its own repository

ff, pedigree, ii and star_seed already depend on `fancy-types` by name.
When it moves out:
- `scripts/setup_python` installs it from its own checkout or remote,
  instead of `-e ./fancy_types`;
- the `../fancy_types/src` entries on each project's pytest `pythonpath`
  go away.
