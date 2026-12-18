# conflux

Conflict-free data types: values that replicas edit apart and merge, and
`cit`, a git-style version control system built on them whose merges never
conflict. Standalone: it does not depend on fancy.

```
conflux/
  src/conflux/cfdt.py      Change, ordering, replay, Versioned, Value
  src/conflux/vcs/         cit: objects, files CRDT, history, repo, commands, cli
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

## cit

`cit` stores three kinds of things and the relationship between them:

- **instance**: a snapshot of files, named by the hash of its content alone.
- **change**: one edit to the files, a `cfdt.Change` whose payload edits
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
| `meta`      | project metadata, anything else  | any JSON                               |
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

### Issues, requirements, and dependencies

```sh
cit issue init                            # .ii: a tracker repository of its own
cit req new "Inputs are validated"        # a requirement: r-1a2b3c
cit req new "Empty input is rejected" --parent r-1a2b   # a sub-requirement
cit issue new "Parser crashes" --template bug --parent r-9c8d --depends i-77aa
cit issue new "Standalone fix"            # an issue needs no requirement
cit issue link i-3f9a ref path:src/parser.py   # or commit:REV, branch:NAME, domain:N
cit issue list [PATH] [--tree] [--ready] [--blocked] [--all] [--kind K] [--label L]
cit issue show i-3f9a                     # links, children, blockers, branches, commits
cit issue deps i-3f9a                     # what it waits on, and what waits on it
cit issue start i-3f9a                    # branch i-3f9a-parser-crashes, made current
cit commit -m "guard empty input" --issue i-3f9a   # <TAB> offers unfinished issues
cit issue close i-3f9a | reopen | set ID status=active priority=high | rm
cit issue export [FILE] [ID...] | import FILE | templates | config | check
```

The tracker lives in `.ii/`, which is a cit repository of its own. It is
declared as a `store` domain in `domains.jsonl`, so the project knows about
it, but the project's commits skip it like any nested repository. Every
tracker edit is a commit in `.ii`, so the tracker has its own history, blame,
undo, and sync (`cit -C .ii log`, `cit -C .ii sync`). A clone of the project
doesn't carry `.ii`: give the domain a `--source` and `cit issue init` in the
clone clones the tracker from there.

Each item is a Markdown file, `.ii/items/<id>.md`: `key: value` header lines,
a blank line, then the body. Links (`parent`, `depends`, `relates`, `ref`,
`label`) are one per line, so two clones adding links merge cleanly. A field
set differently in both (two `title:` lines) keeps the last one, and
`cit issue check` reports it. Ids are short hashes (`i-3f9a2c`), so two
clones never make the same id, and any unique prefix works on the command
line.

Dependencies are a graph of typed links (`graph.py`). `parent` builds the
hierarchy: requirements, their sub-requirements, and the issues under them;
issues can have parent and child issues too. `depends` says what must be
finished first. Both refuse cycles. `--ready` lists unfinished items whose
dependencies are all done, and `--blocked` lists the ones still waiting.
`ref` ties an item to code: `cit issue list src/parser` shows the items about
anything in, under, or around that path. Commits are found from their
messages (`Issue:` lines, or the id anywhere), and branches from `ref` links
or the id in their name.

The defaults are small: kinds `issue` (open, active, closed) and `requirement`
(draft, accepted, met, dropped; parents must be requirements). Settings in
`.ii/tracker.json` go over them. Add kinds, statuses, link types (`"to"`:
items, refs, any, or words; `"acyclic"`), and fields with `"choices"` and
`"default"`. Templates are `.ii/templates/NAME.md` in the same format, with
`{title}`, `{author}`, `{date}`, `{id}` and `{kind}` filled in. The built-in
templates are issue, bug and requirement, and a kind uses the template named
after it.

`cit issue` commands change only `.ii`, so the project's journal records them
as reads and undo skips them. `init` and `start` change the project, so undo
takes those back.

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
