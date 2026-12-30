## VISION
the whole concept of operations here is the simplest thing can become the most complex and the complex thing can be split into simpler things.  a primitive is Now but a Versioned primitive has a history, if desired.  need more than one version?  branching provides additional management.  need to track content?  you have a file, then a verioned file, then a branched file, then dependency information on what the file provides, what it requires.  need to track work and attach a designed purpose to a file or a change?  add Issues.  need to prove worth?  add test data, other test or release events?  connect the dependency and purpose data into one instance and attach events and state to it.  this is the Vision behind these tools.  the next piece will be an explicit tool to manage the domain equation(<parts>=<states>) and be able to assign a quality to the smallest parts of each one and approach actual reliability.  files are a simple way to move and trade these 

## Parts -incomplete skip for now
-- 
Conflux, configuration tracking vi Version Controlled Dependency tracking.  domains
ff, version tracking, instance and history

Verified == it works
Version - instance, what it is
Requires - dependencies on the object
Provides - depenencies the object provides
Validated means it does what it is required to do.  
Validated = Verified + Requirements(Results_match)

# Plan: fancy_data_store, ff, pedigree and ii as their own projects

conflux was one project holding three tools. It's now four projects beside
`fancy_types`: the data store (plumbing), and three tools on it.

| folder | what | code (for now) | needs |
|---|---|---|---|
| `fancy_data_store` | versioned data at rest: objects, histories, reading git | `fancy_data_store` | `fancy_types` |
| `ff` | version control, command `cit`: the porcelain | `conflux.vcs` | `fancy_data_store` |
| `pedigree` | a hash per Python definition, and tags | `conflux.pedigree` | `fancy_data_store`, `ff` |
| `ii` | issue tracking | `conflux.vcs.tracker`, `.ii`, `.plugins.issues` | `fancy_data_store`, `ff` |

`graph` (typed edges: walks, cycles, what's waiting) is now `fancy_types.graph`,
beside `dependent`, which does the same kind of work for pins. Only ii's
tracker uses it.

**Moved into fancy_data_store:**
- `objects`, `files` (the files CRDT) and `history` (the commit graph);
- `source_control`, as files in a repository read as data. It has git only:
  `find_source_control(start, kinds)` takes the kinds to look for.
- ff's cit kind, `CitUtil`, is ff's own (`conflux.vcs.cit_util`), with a
  `find_source_control` that looks for cit, then git. pedigree and ff's
  benchmarks use that one.

**Still conflux:** the tools' modules kept their dotted names. `conflux`,
`conflux.vcs` and `conflux.vcs.plugins` are namespace packages spread over
ff, pedigree and ii. Their `__init__.py` files held only docstrings; those
are in git (`git show HEAD:conflux/src/conflux/vcs/__init__.py`, and the
same for `conflux/__init__.py` and `vcs/plugins/__init__.py`), ready to be
the new packages' docstrings. `tests/sources.py`, in all three, finds every
part of the namespace: a namespace package has no `__file__`.

## What is still joined

- **ff loads ii.** `registry.BUILTIN` lists `conflux.vcs.plugins.issues`, so
  `cit` needs ii installed. ff's `pyproject.toml` doesn't name ii (that
  would be a cycle), and its pytest `pythonpath` adds `../ii/src`.
- **ii's code lives in ff's package**, `conflux.vcs`, and imports its
  internals: `commands`, `completers`, `domains`, `plugin`, `repo`, `stores`.
- **ii's tests use ff's test `Sandbox`** (`ff/tests/test_vcs_cli.py`), through
  `../ff/tests` on their `pythonpath`.
- **pedigree reaches into ff** in two places: `cit_util` (reading cit
  revisions) and `store_versioning` (`.pp` as a cit store). The rest of
  pedigree works on plain folders and git.
- **The data store is still shaped by files.** Its functions take an
  objects folder (`Path`), not a store. See step 2.

## Tools keep their own stores

The vision above, applied here: ff stays simple until the user gives it
more to know. Want definitions' hashes? Add pedigree. Want work and
purpose? Add ii. Each tool's data is a domain of the project, with a
default:

| tool | default domain | kind |
|---|---|---|
| ii | `.ii` | `store` |
| pedigree | `.pp` | `store` |

- A `store` domain is a repository of its own. The project names it, but
  the project's commits don't carry it. From there the tool manages it, not
  ff: ff's burden ends at the declaration (`stores.py`: `declare`,
  `init_store`, `commit_all`; `cit serve` syncs it).
- The project's manager can move a tool's domain somewhere else, or fold it
  into the project's own history. That's a change to `domains.jsonl`, not to
  the tool.
- For now they stay separate, so each is easy to look at (`cit -C .ii log`)
  while the tools are young.

## 1. Renames

Renames come after the data store's shape (step 2) settles. Do one project
at a time, the data store and ff first, since the others import them. Run
every suite after each step. There's no backward compatibility, so make
old repositories again rather than migrating them.

**fancy_data_store**
- Its tests are still named for ff (`test_vcs_files`, `test_vcs_objects`).
- Its docstrings still say cit and cc in places.

**ff**
- Package `conflux.vcs` becomes `ff` (`ff/src/ff/`). Make the old
  `vcs/__init__.py` docstring `ff/__init__.py`'s, less the modules that moved.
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
  plugin of step 3.

**ii**
- `conflux.vcs.tracker`, `.ii` and `.plugins.issues` become `ii.tracker`,
  `ii.cli` and `ii.ff_plugin` (`ii/src/ii/`), with script `ii=ii.cli:main`.

After all of them, the `conflux` namespace is empty and the
`tests/sources.py` copies collapse back to one line each.

## 2. fancy_data_store: data, not files

A tool's data has a schema and a medium. No project should depend on its
data being files: that's the store's choice of medium. The store is "a way
to serialize Versioned", and most of that is already in fancy_types:
- `fancy_types.store`: objects by hash plus refs, with a layout you pass in
  (memory, packs, loose files);
- `fancy_types.at_rest`: a Versioned's changes and a head under a ref:
  `save`, `load`, `settle`.

The data store composes those into what tools need:

- **Stores, not folders.** `objects`, `history` and the rest take a
  `Repository` (store and refs) instead of an objects `Path`. ff's repository
  opens one at `.cc/` (packs today); tests and tools can use memory.
- **Logs, not hand-written files.** ff's journal is a Versioned that
  `save_journal` writes as JSON by hand. It becomes a log at rest
  (`at_rest.save`/`load` under `refs/journal`), and so does any tool's
  Versioned data.
- **A tool's store is still its own.** `.ii` and `.pp` stay store domains
  (see "Tools keep their own stores"). What changes is inside them: as the
  data store stops depending on files, a store's history can hold logs as
  well as files. Leave this until the tools settle.
- **Plumbing and porcelain in `repo.py`.** Its refs, config and history
  order are plumbing and go to the data store. The work tree, the index,
  status and ignore rules are ff's porcelain.
- **ff reads files through `source_control` too.** ff's own work-tree
  reading (`work_paths`, `read_work`, `ignored`) becomes a plain-folder kind
  in `source_control`. ff and pedigree then use one way of listing and
  reading files, wherever they are.

## 3. Plugged into ff, and still on their own

The behaviour to reach:
- ff knows nothing of pedigree or ii.
- Initializing one of them inside an ff project plugs it in.
- Each still runs as its own command.

The steps:
- **No built-in issues.** Take `issues` out of `registry.BUILTIN`. ff ships
  only its own commands.
- **Plugins found by entry point.** ff looks up an entry-point group
  (`ff.plugins`). ii declares `issues = "ii.ff_plugin"`, and pedigree
  declares its own. The registry already has "project" plugins from a
  repository's config: entry points only name what's installed, and the
  project's config picks which ones it uses.
- **`init` plugs in.** Run inside an ff repository, `ii init` or
  `pedigree init`:
  1. starts its store at its default domain (`.ii`, `.pp`), declared as a
     `store` domain, as it does today;
  2. adds its plugin to the repository's `.ff/config.json` `"plugins"`
     list.

  `ff issues ...` and `ff pedigree ...` then work in that project, and a
  clone gets them by having the tool installed.
- **Standalone too.** `ii` stays its own command (today it's `cit issues`
  with the words moved about). With no ff project, it keeps its data in a
  store of its own. `pedigree` keeps working on plain folders and git with
  no ff repository; it needs ff only to read cit revisions, and that's an
  optional extra (`pedigree[ff]`).
- **One-way dependencies.** ii and pedigree depend on fancy_data_store, and
  on ff only to plug in. ff depends on neither, so its suite runs without
  them. Plugin tests in ff use `examples/plugins`.

## 4. fancy_types as its own repository

fancy_data_store, ff, pedigree, ii and star_seed already depend on
`fancy-types` by name. When it moves out:
- `scripts/setup_python` installs it from its own checkout or remote,
  instead of `-e ./fancy_types`;
- the `../fancy_types/src` entries on each project's pytest `pythonpath`
  go away.
