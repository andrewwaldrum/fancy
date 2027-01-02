## VISION
the whole concept of operations here is the simplest thing can become the most complex and the complex thing can be split into simpler things.  a primitive is Now but a Versioned primitive has a history, if desired.  need more than one version?  branching provides additional management.  need to track content?  you have a file, then a verioned file, then a branched file, then dependency information on what the file provides, what it requires.  need to track work and attach a designed purpose to a file or a change?  add Issues.  need to prove worth?  add test data, other test or release events?  connect the dependency and purpose data into one instance and attach events and state to it.  this is the Vision behind these tools.  the next piece will be an explicit tool to manage the domain equation(<parts>=<states>) and be able to assign a quality to the smallest parts of each one and approach actual reliability.  files are a simple way to move and trade these 


## Feed forward

Each part works in its own domain and sends new information forward; what
happens next is for others to decide. Rules that follow from it:

- **A thing doesn't describe its own place.** A hashed object can't hold
  its hash: the hash is for whoever refers to it. A value holds what it is;
  others hold what they know about it (names, tags, pedigrees, issues).
- **Make new, don't change old.** Functions take immutable values and
  return new ones. Nothing shared is mutated, so independent work runs in
  parallel, and something downstream combines the results.
- **Emit, don't call back.** A process does its work and records what
  happened: a commit, a tag, an event. Whoever cares reacts to that. The
  producer doesn't know its consumers.
- **Dependencies point one way.** `fancy_types` <- `fancy_data_store` <-
  `ff` <- `ii`, `pedigree`; `fancy_types` <- `star_seed`. A lower layer
  never imports, finds or configures what's built on it. (ff loading ii is
  the one exception today; step 3 removes it.)
- **A project knows only itself and what it declares it needs.** It doesn't
  look for its siblings or the checkout's root. Its scripts run on the
  `python` in use, so the caller chooses the environment: an activated venv
  (known), or whatever the shell has (good luck). Only the root (`init.sh`,
  `scripts/setup_python`) knows the whole checkout: it's where the parts are
  put together.
- **Siblings for now, dependencies later.** The projects sit side by side,
  installed editable, so a change in `fancy_types` reaches everything at
  once. That feedback is a convenience while they're young, not the design.
  The goal is for each to take `fancy_types` as a versioned dependency
  (step 4), so a change arrives when its user takes it.

### The environment

- The venv is conventional: `scripts/setup_python` makes `.venv` and
  installs every project editable. Activating it
  (`source .venv/bin/activate`) gives `python`, `pytest`, and each package's
  command (`ff`, `ii`, `pedigree`, `star_seed`), which pip writes into
  `.venv/bin` from `[project.scripts]`.
- Each project's `scripts/` holds its command-line tools. They run
  `python -m <package>` (or `python` with a file), so they work in any
  environment that has the package. `ff/scripts/ff` and `.venv/bin/ff` run
  the same code.
- `init.sh` files only put `scripts/` folders on the PATH (and, for ff,
  completion). They never activate a venv, so they're safe before or after
  one, and they leave the prompt alone.

### The workspace

Everything generated (game runs, repository copies, tours) goes in one
place, a folder per result, named for what made it:

    $WORKSPACE/<purpose>_<hash>/

- **Hash the recipe; the hash is the key to the result.** The hash is of
  the recipe, the JSON of everything that decides the result, so the same
  recipe finds the same folder: a result made once is reused, and another
  recipe never overwrites it. The result doesn't hold its key; its folder's
  name is how others find it.
- **`WORKSPACE`** names the root. The root `init.sh` sets it to the
  checkout's `workspace/` unless it's set already. Unset, it's `workspace/`
  at the base of the repository holding the current directory.
- **Made beside, then moved in.** A result is made in
  `<purpose>_<hash>.making-<pid>` and renamed into place when finished, so
  a half-made result never has the recipe's name.
- `fancy_types.workspace` holds it: `workspace_of(purpose, recipe)`, and
  `python -m fancy_types.workspace PURPOSE [PART...]` for scripts.

| purpose | made by | recipe |
|---|---|---|
| `star_seed_run` | a star_seed peer | its `Recipe`: name, world, ship, rules, strategy, numbers |
| `ff_copy` | `ff_repo_from_repo.py` | each file's path and content hash, and the message |
| `pedigree_tour` | pedigree's `example_workflow` | the `ff_copy` it starts from, and the script |

# Plan: fancy_data_store, ff, pedigree and ii as their own projects

conflux was one project holding three tools. It's now four projects beside
`fancy_types`: the data store (plumbing), and three tools on it, each with
its own package.

| folder | what | package | needs |
|---|---|---|---|
| `fancy_data_store` | versioned data at rest: objects, histories, reading git | `fancy_data_store` | `fancy_types` |
| `ff` | version control, command `ff`: the porcelain | `ff` | `fancy_data_store` |
| `pedigree` | a hash per Python definition, and tags | `pedigree` | `fancy_data_store`, `ff` |
| `ii` | issue tracking, command `ii` | `ii` (`tracker`, `cli`, `ff_plugin`) | `fancy_data_store`, `ff` |

`graph` (typed edges: walks, cycles, what's waiting) is `fancy_types.graph`,
beside `dependent`, which does the same kind of work for pins. Only ii's
tracker uses it.

**In fancy_data_store:**
- `objects`, `files` (the files CRDT) and `history` (the commit graph);
- `source_control`, as files in a repository read as data. It has git only:
  `find_source_control(start, kinds)` takes the kinds to look for.
- ff's own kind, `FfUtil`, is in `ff.ff_util`, with a `find_source_control`
  that looks for ff, then git. pedigree and ff's benchmarks use that one.

## What is still joined

- **ff loads ii.** `registry.BUILTIN` lists `ii.ff_plugin`, so `ff` needs ii
  installed. ff's `pyproject.toml` doesn't name ii (that would be a cycle),
  and its pytest `pythonpath` adds `../ii/src`. ff's `commit --issue`
  completes ids from `ii.tracker`. Step 3 undoes both.
- **ii imports ff's internals**: `commands`, `completers`, `plugin`, `repo`,
  `stores`. Its tests use `ff.testing`.
- **pedigree reaches into ff** in two places: `ff_util` (reading ff
  revisions) and `store_versioning` (`.pp` as an ff store). The rest of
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
  `init_store`, `commit_all`; `ff serve` syncs it).
- The project's manager can move a tool's domain somewhere else, or fold it
  into the project's own history. That's a change to `domains.jsonl`, not to
  the tool.
- For now they stay separate, so each is easy to look at (`ff -C .ii log`)
  while the tools are young.

## 1. Renames (done 2026-12-30)

- Packages: `conflux.vcs` is `ff`; `conflux.pedigree` is `pedigree`;
  `conflux.vcs.tracker`, `.ii` and `.plugins.issues` are `ii.tracker`,
  `ii.cli` and `ii.ff_plugin`. The `conflux` namespace is gone.
- Command `cit` is `ff` (shell completion in `ff/src/ff/shell/ff.bash` and
  `ff.zsh`). The repository folder `.cc` is `.ff`, `.ccignore` is
  `.ffignore`, and `CIT_CONFIG`, `CIT_CACHE`, `CC_AUTHOR`, `CC_TIME` are
  `FF_CONFIG`, `FF_CACHE`, `FF_AUTHOR`, `FF_TIME` (`~/.config/ff`,
  `~/.cache/ff`). Old `.cc` repositories aren't read: make them again.
- `CitUtil` is `FfUtil` (`ff_util.py`); pedigree's `is_cit_store` is
  `is_ff_store`; scripts `ff`, `ff_repo_from_repo.py` (into the
  workspace) and `examples/ff_example.py`.
- `ff.testing` holds `Sandbox` and `python_path(*modules)`; the
  `tests/sources.py` copies are gone.
- Test files: the data store's `test_files` and `test_objects`; ff's
  `test_cli` and `test_refs`.

## ff: commands are plugins, results are data (done 2027-01-01)

ff is also a testbed for ways of working with files and version control,
so nearly everything in it can be replaced.

- **Every command but `plugin` is a plugin.** init and clone (`start`),
  journal and undo (`journal`), serve and completion joined the others in
  `ff.plugins`. The core keeps only `plugin`, so a broken plugin can always
  be fixed. How a command is journaled is now its own field
  (`Command.journaling`: `around`, `self` for undo, `before` for serve),
  not a name the core checks for.
- **A command returns its result; the core shows it.** Feed forward: a
  command does its work and hands on what it found or did, as a JSON value.
  It never prints. Its `human_lines` and `script_lines` turn the result into
  lines, and the core picks by output mode:
  - `human` (default): lines for people, like git's;
  - `ff`: the human lines for now, free to differ later;
  - `json`: the result itself, the data the human lines are made from;
  - `script`: the least that answers, one item per line (`ff add` the
    paths staged, `ff status` `M path`).

  `FFOUTMODE` overrides the default, and `--outmode=MODE` overrides both.
  The mode isn't journaled. `ff config --json` is gone: it's
  `--outmode=json`. In json mode errors are a result too,
  `{"errors": [...]}` on stdout; in the others they go to stderr.
- **Commands pipe.** `ff modified` and `ff untracked` list paths, a line
  each; `add`, `rm` and `restore` read paths from a pipe when none are
  typed (`Command.piped`), and the journal records them as typed:
  `ff modified | ff add`.

## Next: ii and pedigree the way ff is now (planned)

What ff has now, as rules any of the three tools can follow. Plugins
matter even if nobody else writes one: a command that is a plugin can't
reach into the core, so concerns stay apart.

### What ff is now

| part | what it is | where |
|---|---|---|
| command | `Command(name, help, run, options, ...)`: one action, its own options | `ff.plugin` |
| plugin | a module with a `COMMANDS` list; every command but `plugin` is one | `ff.plugins.*` |
| result | `run(ctx)` returns what it found or did, as JSON (or bytes); it never prints | each command |
| lines | `human_lines(result)`, `script_lines(result)`: the result as text | each command |
| output mode | `human` (default), `ff` (human for now), `json` (the result; errors as `{"errors": [...]}` on stdout), `script` (least lines); `FFOUTMODE`, then `--outmode=MODE` | `ff.cli` |
| piped input | `piped="paths"`: that argument takes stdin's lines when none are typed; the journal records them as typed | `Command.piped`, `ff.cli.with_piped` |
| core | parse, open the repository, lock, journal (`Command.journaling`, `effect`), run, show | `ff.cli` |
| registry | core, builtin, user, project scopes; lazy, indexed by file content | `ff.registry` |

A new command is a `Command` in a module that returns a result, with
`human_lines` and `script_lines` when plain lines aren't enough. It opts in
to pipes with `piped=DEST`, and needs to: the core can't know which
argument takes lines, and reading stdin unasked would block, or steal the
input serve reads commands from. That argument takes `nargs="*"`, and the
command says what to do with none.

### What's the same in every tool, and what isn't

Generic: `Command` (without the journal fields), results and lines, output
modes, JSON errors, piped input, the registry, completion, the parser.

Each tool's own: its context (ff: the repository, author, time; ii: the
tracker's store; pedigree: the `.pp` store and the paths), what happens
around a run (ff locks and journals; pedigree doesn't), its mode variable,
and its built-in plugins.

### Steps

1. **A host for command-line tools, in ff (done 2027-01-02).** `ff.host`:
   `command` (the generic `Command`, results and lines), `modes` (output
   modes, the mode variable, JSON errors), `piped`, `registry` (plugins
   from the tool's built-ins, `NAME_CONFIG`, the project; index at
   `NAME_CACHE`), `complete`, and `tool` (`Tool` and `run_tool`). A `Tool`
   holds its name, built-in modules, core commands, command type, where a
   command runs (`find_place`), its project's config, how a command runs
   (`run`), its completion context, and the errors it shows as messages.
   ff is the first (`ff.cli.FF`): its `Command` subclasses the host's,
   adding the journal fields; `ff.registry` and `ff.complete` are gone.
   tests/test_host.py runs a toy tool that isn't ff.
2. **ii: one command per action.** `issues` becomes `ii.plugins`: `init`,
   `new`, `list`, `show`, `close`, `start`, `check`, `export`, `import`,
   each with argparse options, not words parsed by hand (`take`). `ii` is
   its own `Tool`, whose context is the tracker's store. Anything else
   (`ii log`, `ii sync`) still runs ff in `.ii`.
   - Piped: `close`, `show`, `start` take ids; `list` paths; `import` a
     file. `ii list --outmode=script | ii close` closes what's listed.
   - ff gets ii's commands by the entry point in step 3, as `ff issues X`
     or straight as commands.
3. **pedigree: one command per action.** The `pedigree_*` functions already
   return lines; each becomes a `Command` in `pedigree.plugins` returning
   a result: `list`, `diff`, `record`, `show`, `tag`, `untag`, `find`,
   `status`, `workbook`, `ingest`, `init`, `path`. `--pp` and the store
   choice go into its context; `-C` becomes a context's cwd, not
   `os.chdir`.
   - Piped: `tag` and `untag` take names or paths; `list`, `record`
     paths; `workbook` names. `ff modified --outmode=script | pedigree
     record` records what changed.
   - `workbook` without `--out` returns the CSV as its result's text.
4. **The same modes and errors.** Each tool: `human` (the default), its
   own mode named for its command (`ff`, `ii`, `pedigree`: the human lines
   for now), `json`, `script`; JSON errors on stdout. Each reads only its
   own variable, named for its command: `FFOUTMODE`, `IIOUTMODE`,
   `PEDIGREEOUTMODE`. None falls back to another's.
5. **Tests as for ff:** every command's result is JSON in json mode, runs
   in script mode, takes piped input where declared, and the human lines are
   what they were.

### Decided (2027-01-01)

- **The host lives in ff.** ii and pedigree depend on ff for it. That's
  still one way: ff never imports them (once step 3 takes `issues` out of
  its built-ins).
- **One mode variable per tool**, named for its command, with no falling
  back: `FFOUTMODE` sets ff only, `IIOUTMODE` ii only, `PEDIGREEOUTMODE`
  pedigree only.
- **The default mode is `human`** in every tool (done in ff: `git` became
  `human`, and `Command.git_lines` became `human_lines`).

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
  opens one at `.ff/` (packs today); tests and tools can use memory.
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
- **Standalone too.** `ii` stays its own command (today it's `ff issues`
  with the words moved about). With no ff project, it keeps its data in a
  store of its own. `pedigree` keeps working on plain folders and git with
  no ff repository; it needs ff only to read ff revisions, and that's an
  optional extra (`pedigree[ff]`).
- **One-way dependencies.** ii and pedigree depend on fancy_data_store, and
  on ff for the command-line host and to plug in. ff depends on neither, so its suite runs without
  them. Plugin tests in ff use `examples/plugins`.

## 4. fancy_types as its own repository

fancy_data_store, ff, pedigree, ii and star_seed already depend on
`fancy-types` by name. When it moves out:
- `scripts/setup_python` installs it from its own checkout or remote,
  instead of `-e ./fancy_types`;
- the `../fancy_types/src` entries on each project's pytest `pythonpath`
  go away.
