# conflux

Conflict-free data types: values that replicas edit apart and merge, and
`cit`, a git-style version control system built on them whose merges never
conflict. Standalone: it does not depend on fancy.

```
conflux/
  src/conflux/hashing.py      canonical JSON, content hashes
  src/conflux/change.py       Change: one edit, by hash; ordering, replay, undo
  src/conflux/versioned.py    Versioned: a replica's log of changes over a state
  src/conflux/squash.py       squash methods, Keyframe: making history smaller
  src/conflux/horizon.py      when history is final, and when all agree to forget it
  src/conflux/value.py        Value: edits like an int, dict, list, or set
  src/conflux/dependent.py    Dependent: a Value pinning what a thing depends on
  src/conflux/domains.py      Domain, Domains: named parts and their versions
  src/conflux/lists.py        as_list: one value or many, as a list
  src/conflux/source_control/ git and cit behind one interface (SourceControl)
  src/conflux/pedigree/       pedigree: a hash per definition in Python code
  src/conflux/vcs/            cit: objects, files CRDT, history, repo, commands, cli
  examples/                runnable examples
  tests/                   unittest suite
```

Run from this directory:

```sh
PYTHONPATH=src python3.12 examples/cftd_example.py
PYTHONPATH=src python3.12 examples/cc_example.py
PYTHONPATH=src python3.12 -m unittest discover -s tests
pip install -e .           # or install it instead of setting PYTHONPATH
```

## Making history smaller

A `Versioned` grows with every change. Two operations shrink it:

```python
log.squash(through=clock)                              # drop_redundant (default)
log.squash(through=clock, method=combine_with(diff))   # one change for the run
log.rebase(log.keyframe(through=clock))                # forget it: start from the state
```

- `drop_redundant` keeps only the changes the state needs. It makes no new
  change, so each replica drops its own, and it never takes them back.
- `combine_with(diff)` writes one change that does the run's work and
  *covers* it (`Change.covers`). Wherever that change arrives, the
  originals are dropped, so the squash spreads by ordinary sync.
  `value.replace_whole` is the diff for a `Value`.
- `keyframe` is the state at a clock. `rebase` starts from one and forgets
  every change at or before it, ignoring any that arrive later.

All three are safe only below a horizon, a clock no change can still
arrive at or before. Below it every replica holds the same changes, so
each makes the same squash and the same keyframe *on its own*. Replicas
need to agree only on when, never on what. `horizon.py` covers the when:

1. **Final.** A clock only grows, so once a replica has taken everything
   another held, nothing that one writes later can sort earlier. The lowest
   such clock across every replica is final (`horizon_of`).
2. **Marked.** Each replica keyframes at the same snapped clocks below its
   horizon (`snap_to`), and advertises *marks* (clock → state digest) with
   the sync it already does.
3. **Agreed.** The latest clock every replica has marked with the same
   digest (`agreed_clock`) is held in full by all of them. Each one rebases
   there whenever it learns of the agreement. A digest that differs is
   divergence, and that clock is never agreed (`diverged_clocks`).

No extra round of messages and no coordinator. A replica that is down holds
every horizon back, so nothing is forgotten without it. A new replica can
start from a peer's keyframe and pull the rest.

## pedigree

`pedigree` gives every module, class, function, method, and module-level
value in some Python code a hash that moves when it, or anything it
depends on, changes, however indirectly; and boolean tags on those hashes
that hold while nothing under them changes.

```sh
pedigree list                          # every definition here: hash, file:line, name
pedigree diff main                     # what moved from main to the work tree, and why
pedigree diff HEAD~3 HEAD src          # between revisions (git or cit), under src
pedigree record src tests              # save into .pp; show what moved
pedigree show conflux.change.Change    # its pedigree, tags, and pins
pedigree tag Dev.Good --at v1.0        # everything as it was at a revision
pedigree find Dev.Good                 # what has a tag now
pedigree workbook --out quality.csv    # tags as CSV: edit it in a spreadsheet ...
pedigree ingest quality.csv            # ... then read it back: changed cells become events
pedigree init                          # make .pp a cit store
pytest -p conflux.pedigree.pytest_plugin --pedigree    # tag Tested.Unit per test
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

Revisions are read through `conflux.source_control`: `find_source_control`
gives the nearest repository as a `GitUtil` or a `CitUtil`, which answer the
same questions (`list_files(rev)`, `read_blobs`, `read_files(rev)`,
`list_work_files`, `head_commit`, `current_branch`, `is_dirty(paths)`), so
pedigree, `cc_snapshot.py`, and the benchmarks never call git themselves.

## cit

`cit` stores three kinds of things and the relationship between them:

- **instance**: a snapshot of files, named by the hash of its content alone.
- **change**: one edit to the files, a `conflux.change.Change` whose payload edits
  lines, so concurrent edits combine.
- **commit**: an instance plus the history that makes it (parents and the
  changes it adds). Replaying the history in the repository's order rebuilds
  the instance; `cit verify` checks this.

Many histories can reach the same instance, so an instance id can belong to
several commits (`cit instance` lists them). A merge takes the union of two
histories, so it never conflicts: edits to different lines both land,
concurrent replacements of one line keep both, and for binary files or
remove-versus-edit the change that applies later wins. `merge` lists the
files where it combined concurrent edits so you can review them.

```sh
cit init | clone SRC [DIR] | add | rm | restore | status | commit -m MSG [-a]
cit log | show | diff [--staged] [REV [REV]]
cit branch | checkout [-b NEW] [TARGET] | merge REV | tag
cit remote add NAME PATH | fetch | pull | push [REMOTE [BRANCH]]
cit instance [REV]          # the instance and every commit that reaches it
cit history [REV] [--minimal]  # changes in apply order (or a minimal set)
cit verify [REV]            # replay history; check it builds the instance
cit cat-file ID
```

Remotes are local paths. Push to a bare repository (`cit init --bare`).

### Domains and configurations

A project is described as a set of domains, each with a value:

| kind        | is                               | its value                              |
|-------------|----------------------------------|----------------------------------------|
| `folder`    | a path in the work tree          | computed: the instance id of its files |
| `submodule` | a nested cit repository at a path | the commit it is pinned to             |
| `external`  | a dependency (`--source pypi`)   | the version it is pinned to            |
| `meta`      | metadata, or any kind of yours  | any JSON                               |
| `store`     | a nested repository kept apart from commits (the issue tracker) | none: its history is its own |

```sh
cit domain add project meta --value '{"name": "demo", "version": "0.1.0"}'
cit domain add src folder --path src
cit domain add numpy external --source pypi --value 1.26.4
cit domain add lib submodule --path vendor/lib && cit domain pin lib
cit domain                     # list the declarations
cit config [REV] [--json]      # the configuration: one equation per domain
```

An equation is `domain=value` (`numpy=1.26.4`); a configuration is the
equations of a revision (`work`, `index`, or any revision), and has a
content id like an instance: equal equations, equal ids. `--json` gives the
project as a dict of domains and values.

Declarations live in `domains.jsonl`, a tracked file with one JSON object per
line, so they version and merge with the code: concurrent edits to different
domains both land, and concurrent assignments to the same domain show up as
a conflict (`numpy=1.26.5 | 2.0.0`) until `cit domain set` picks one. A nested
repository's files are skipped by the parent; `cit config` notes when it has
moved off its pin.

### Blame and squash

```sh
cit blame PATH [REV]                     # who wrote each line
cit squash BASE [--strategy blame|diff] [-m MSG]
```

A line's id starts with the digest of the change that wrote it, so blame
reads each line's change straight from the replayed tree.

`cit squash BASE` replaces the commits after BASE with one commit holding one
change; the files (the instance) stay the same. Two strategies:

- **diff**: the change from a diff of base's files to head's: a patch
  addressed by line identity. Every line the run wrote gets a new id, so
  blame credits the squash, and merging with the unsquashed history
  duplicates those lines (as with git).
- **blame** (default), the sum of blames: re-insert the run's surviving
  lines under their original ids, anchored to the base lines they follow,
  and delete what the run deleted. Inserting a line that already exists is
  a no-op, so the squash merges with the unsquashed history, or with work
  branched from a squashed commit, giving the same files as the original
  history. Blame still names the original authors, through the squash
  commit (`squash<-original` in `cit blame`).

Either way the result is checked: base's history plus the new change must
rebuild head's files.

### Changes: show, save, replay

```sh
cit changes [-n N] [-p] [REV]       # the last N commits that change files (10)
cit export FILE [-n N] [REV]        # save the last N (1) to FILE ("-": stdout)
cit replay FILE                     # add them to HEAD here
```

`cit changes` lists the commits that add changes (merges add none), newest
first, with lines added and removed per file; `-p` shows each diff.

`cit export` saves those commits as JSON: each one's author, time, message,
and changes, plus every change their edits build on (the changes that wrote
the lines they edit, through squashes too), so the file replays anywhere,
even into an empty repository. Every change is checked against its id when
it's read back.

`cit replay` adds each saved commit to HEAD as a new commit with the same
author, time, and message, bringing in any change it builds on that HEAD
lacks. HEAD's history and the commit's changes are merged by union, so a
replay never conflicts, like `cit merge`, but takes only those commits. A
commit HEAD already has is skipped, so replaying a file twice changes nothing;
replayed onto the commit it was saved from, it rebuilds the same commit ids.
Replay is journaled, so `cit undo` takes it back; a later undo may replay it
again, so it reads a file, not stdin.

### Journal and undo

Every cit command run in a repository is recorded in `.cc/journal.json`,
including read-only and failed ones, and so is anything changed between
commands without cit (edited files, a push arriving from another clone).

```sh
cit journal            # numbered list; x marks an undone entry
cit undo               # undo the last command that changed anything
cit undo N             # undo entry N and replay everything after it
```

The repository's state (HEAD, refs, index, config, work tree) is saved as
an object, and the journal is a `Versioned` whose edits are these records
and whose value is the current state id. Each record is written with the
state it produced, so undo only re-runs commands that now meet a different
state; the rest reuse their results. Undo is itself a journal entry, so
undoing an undo redoes. If a replayed command would fail (say, a commit
with nothing left to commit), the undo is refused and nothing changes.
Replay never contacts a remote: fetch and push re-apply the refs they
changed, and pull merges what its fetch recorded. Undo can't take back what
a push already sent.

### Serve and sync

```sh
cit serve [--sync REMOTE]... [--interval S] [--settle S] [--sync-every S] [--max-wait S]
cit sync [REMOTE]
```

`cit serve` is an always-on cit. It polls the work tree; once changed files
have been still for `--settle` seconds it stages and commits them as
`save <files>`, so every change becomes a revision. On a terminal it redraws
a status screen (files, recent revisions, journal, sync state, events, the
last command's output) and takes cit commands at its prompt (`log`, `undo`,
`checkout -b idea`, ...; `help`, `quit`). Piped, it prints events as lines.
All of its work goes through ordinary commands, so it is all in the journal.
A bare `undo` typed into serve takes back the last save together with the
edit it saved, so the file goes back too.

Serve also serves the project's `store` domains, such as the issue tracker
in `.ii`. Edits there are saved the same way, and each store syncs with every
remote it has (`ii remote add origin ...`). Serve itself doesn't know what
they are: it serves a list of repositories, and the first one takes the
commands.

`cit sync` fetches, then reconciles: fast-forward; *adopt* their commit if
its history already holds every change ours does (a history is its change
set, so nothing is lost and no merge commit is needed; equal sets pick the
smaller commit id); otherwise merge. It pushes to bare remotes. With
`--sync`, serve runs it whenever the remote moved, so two servers stay in
step through a bare hub or directly with each other, and settle on one
commit instead of merging each other's merges. Commands take a lock in
`.cc/lock`, so serve and another terminal never write at once.

To try cit on a real project, `scripts/cc_snapshot.py` copies the files of the
git repository you're in (everything git tracks or would track, never `.git`)
into a subfolder, `cc-copy` by default, and commits them there with cit:

```sh
python3.12 scripts/cc_snapshot.py [--source DIR] [--dest NAME] [-m MSG]
```

### Issues: `ii` (or `cit issues`)

```sh
ii init                          # .ii: the tracker, a cit repository of its own
ii new Parser crashes            # .ii/items/i-3f9a2c.md  <- edit it
ii new -t requirement Validated  # .ii/items/r-1a2b3c.md  (templates: .ii/templates/)
ii                               # unfinished items, each line starting with its file
ii list src/parser               # the ones about that path
ii show i-3f                     # its file, then children, blockers, branches, commits
ii close i-3f                    # status: closed
ii start i-3f                    # branch i-3f9a2c-parser-crashes, made current
cit commit -m "guard" --issue i-3f9a2c   # <TAB> offers unfinished issues
ii check                         # links to nothing, cycles, merge leftovers
ii export [FILE] | ii import FILE
ii log | ii sync origin | ii remote add origin ../shared/.ii   # any cit command, in .ii
```

Items are files: change one by editing it. The header is `key: value`
lines, then a blank line and the body. Kinds and statuses are whatever the
templates and your edits say. Links go one per line:

```
title: Parser crashes on empty input
kind: issue
status: open
parent: r-1a2b3c          a requirement, or a parent issue
depends: i-77aa00         finished first ("waits on" until it is)
ref: path:src/parser.py   also commit:REV, branch:NAME, domain:NAME
label: bug
```

Your edits are committed in `.ii` the next time `ii` runs, or by `cit serve`.
`.ii` is the project's `store` domain: the project's commits skip it, and it
has its own history and remotes. Links on separate lines merge cleanly
between clones. A field set in both keeps both lines, and `ii check` reports
it. A clone of the project doesn't carry `.ii`: give the domain a `--source`
and `ii init` clones it. `.ii/tracker.json` can change which keys are links,
and which statuses count as done.

### Plugins and completion

Most commands are plugins: a module with a `COMMANDS` list of `Command`s,
each with its own options, completions, and journal effect. The core
(`cli.py`) parses, opens the repository, takes the lock, and journals; it
keeps only init, clone, journal, undo, serve, plugin, and completion.

```python
from conflux.vcs import completers
from conflux.vcs.plugin import Command, Context

def run(ctx: Context) -> None:          # ctx: args, repo, cwd, author, time
    print(ctx.args.rev)

COMMANDS = [
    Command("echo-rev", "print a revision", run,
            lambda p: p.add_argument("rev", nargs="?", default="HEAD"),
            effect="reads",              # reads | writes | refs | remote
            complete={"rev": completers.revisions}),
]
```

The effect is recorded with each journal entry, so undo replays plugin
commands correctly: `reads` are skipped, `writes` run again, `refs` re-apply
their recorded ref changes, and `remote` commands run their `replay`
function instead of contacting the remote.

Commands load in four scopes, each able to replace the one before (except
core): core, builtin (`conflux.vcs.plugins`), user, project. User plugins
are listed under `"plugins"` in `~/.config/cit/config.json` (or
`$CIT_CONFIG`), project plugins in `.cc/config.json`. An entry is a module
name, a `.py` file, or a folder of them (`tools/`); relative paths are
relative to the config's folder (user) or the work tree (project). A plugin
that fails to load is a warning, not an error.

```sh
cit plugin                                   # every command and its scope
cit plugin add examples/plugins/todo.py      # this repository
cit plugin add examples/plugins/ --user      # every repository of yours
cit plugin rm examples/plugins/todo.py
eval "$(cit completion zsh)"                 # or bash; init.sh does this
                                             # (the scripts: src/conflux/vcs/shell/)
```

Examples: the built-ins in `src/conflux/vcs/plugins/` (`blame`, `squash`,
`domains`, and `remotes`, which shows the remote effects), and
`examples/plugins/`: `stats` (commits and lines per author), `todo` (TODO
lines with their authors), and `wip` (commit everything; undoable).

### Performance benchmarks

`benchmarks/` generates file trees procedurally (random, but the same bytes
for the same seed) and times a fixed sequence of cit commands on each: init,
add, commit, status, diff, branch, checkout, merge, verify, blame, squash,
undo, clone, and journal. Each scenario runs in its own process; the report
records wall and CPU time per step, peak memory, and repository size.

| scenario       | tree                                                        |
| -------------- | ----------------------------------------------------------- |
| `many-small`   | FILES text files, 100B–4KB, 3 levels of 6 folders            |
| `large-text`   | one text file of LARGE                                       |
| `large-binary` | one binary file of LARGE                                     |
| `mixed`        | FILES/5 code files (10% binary) plus a few LARGE/50–LARGE/5 assets |
| `wide`         | FILES/2 small files in one folder                            |
| `deep`         | FILES/5 small files, 8 levels deep                           |

Presets set FILES and LARGE: `tiny` (40, 64KB), `quick` (1,000, 10MB),
`standard` (5,000, 100MB), `full` (20,000, 500MB).

```sh
python3.12 benchmarks/run.py --preset quick --label baseline
python3.12 benchmarks/run.py --large-size 500MB --only large-text large-binary
python3.12 benchmarks/run.py --list            # the scenarios at a preset
python3.12 benchmarks/compare.py benchmarks/reports/OLD.json benchmarks/reports/NEW.json
python3.12 benchmarks/generate.py OUT --files 1000 --binary 0.2   # just a tree
```

Reports go to `benchmarks/reports/` as `<time>_<label>.json` (for compare)
and `.md` (to read). They note the git commit and whether `src` was modified.
Compare runs on the same machine and preset; the load average is recorded
because a busy machine skews times.
