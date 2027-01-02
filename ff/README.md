# ff

A git-style version control system whose merges never conflict, built on
the conflict-free data types in [fancy_types](../fancy_types/README.md).
Two tools plug into it:
[pedigree](../pedigree/README.md) and the issue tracker
[ii](../ii/README.md).

```
ff/
  src/ff/       repo, commands, cli, plugins; ff_util (ff as a SourceControl);
                testing (Sandbox, for tests of ff and of tools on it)
  examples/     runnable examples, and example plugins
  benchmarks/   performance benchmarks and their reports
  scripts/      ff (ff on the venv), ff_repo_from_repo.py (a git repository as an ff one)
  tests/        unittest suite
```

Run from this directory, in the checkout's venv (`source ../.venv/bin/activate`; `init.sh` never activates it):

```sh
python examples/ff_example.py
pytest -q
```

Its plumbing (objects, the files CRDT, history, and reading git) is
[fancy_data_store](../fancy_data_store/README.md).

Squashing and keyframes (making a history smaller) are fancy_types'; see
its README.

## ff

`ff` stores three kinds of things and the relationship between them:

- **instance**: a snapshot of files, named by the hash of its content alone.
- **change**: one edit to the files, a `fancy_types.change.Change` whose payload edits
  lines, so concurrent edits combine.
- **commit**: an instance plus the history that makes it (parents and the
  changes it adds). Replaying the history in the repository's order rebuilds
  the instance; `ff verify` checks this.

Many histories can reach the same instance, so an instance id can belong to
several commits (`ff instance` lists them). A merge takes the union of two
histories, so it never conflicts: edits to different lines both land,
concurrent replacements of one line keep both, and for binary files or
remove-versus-edit the change that applies later wins. `merge` lists the
files where it combined concurrent edits so you can review them.

```sh
ff init | clone SRC [DIR] | add | rm | restore | status | commit -m MSG [-a]
ff log | show | diff [--staged] [REV [REV]]
ff branch | checkout [-b NEW] [TARGET] | merge REV | tag
ff remote add NAME PATH | fetch | pull | push [REMOTE [BRANCH]]
ff instance [REV]          # the instance and every commit that reaches it
ff history [REV] [--minimal]  # changes in apply order (or a minimal set)
ff verify [REV]            # replay history; check it builds the instance
ff cat-file ID
```

Remotes are local paths. Push to a bare repository (`ff init --bare`).

### Output modes

Every command shows its result in one of three modes:

| mode | shows | `ff status` |
|---|---|---|
| `human` (default) | lines for people, like git's | `Changes not staged for commit: ...` |
| `ff` | ff's own lines: the human lines for now, free to differ later | the same |
| `json` | the result itself, as JSON: what the human lines are made from | `{"branch": "main", "staged": {...}, ...}` |
| `script` | the least that answers, one item per line | `M a.txt`, `A n.txt`, `? loose.txt` |

`FFOUTMODE` overrides the default, and `--outmode=MODE` (anywhere before
`--`) overrides both. The mode isn't journaled: undo replays the command,
not how it was shown. In json mode an error is JSON on stdout,
`{"errors": ["..."]}` (exit 1, or 2 for a command line that doesn't
parse); in the other modes it's `ff: ...` on stderr.

```sh
ff add --outmode=script a.txt b.txt       # the paths it staged
FFOUTMODE=script ff status | awk '$1=="M"{print $2}'
ff --outmode=json log | jq '.commits[0].message'
```

In script mode, `status` shows what's staged (A, M, D), else what isn't,
and `?` for untracked; `log`, `commit`, `merge` and the like show commit
ids; `diff` and `show` the changed paths.

### Pipes

`ff modified` (tracked files changed and not staged) and `ff untracked`
(files not tracked) print a path a line, relative to where you are. `add`,
`rm` and `restore` read their paths from a pipe when none are typed, a line
each, so the two compose:

```sh
ff modified | ff add
ff untracked | grep '\.py$' | ff add
```

The journal records piped paths as if typed (`add -- a.txt b.txt`), so undo
replays them. A plugin takes piped input for one argument with
`Command(..., piped="paths")`.

### Domains and configurations

A project is described as a set of domains, each with a value:

| kind        | is                               | its value                              |
|-------------|----------------------------------|----------------------------------------|
| `folder`    | a path in the work tree          | computed: the instance id of its files |
| `submodule` | a nested ff repository at a path | the commit it is pinned to             |
| `external`  | a dependency (`--source pypi`)   | the version it is pinned to            |
| `meta`      | metadata, or any kind of yours  | any JSON                               |
| `store`     | a nested repository kept apart from commits (the issue tracker) | none: its history is its own |

```sh
ff domain add project meta --value '{"name": "demo", "version": "0.1.0"}'
ff domain add src folder --path src
ff domain add numpy external --source pypi --value 1.26.4
ff domain add lib submodule --path vendor/lib && ff domain pin lib
ff domain                     # list the declarations
ff config [REV]               # the configuration: one equation per domain (--outmode=json: the project as a dict)
```

An equation is `domain=value` (`numpy=1.26.4`); a configuration is the
equations of a revision (`work`, `index`, or any revision), and has a
content id like an instance: equal equations, equal ids. `--json` gives the
project as a dict of domains and values.

Declarations live in `domains.jsonl`, a tracked file with one JSON object per
line, so they version and merge with the code: concurrent edits to different
domains both land, and concurrent assignments to the same domain show up as
a conflict (`numpy=1.26.5 | 2.0.0`) until `ff domain set` picks one. A nested
repository's files are skipped by the parent; `ff config` notes when it has
moved off its pin.

### Blame and squash

```sh
ff blame PATH [REV]                     # who wrote each line
ff squash BASE [--strategy blame|diff] [-m MSG]
```

A line's id starts with the hash of the change that wrote it, so blame
reads each line's change straight from the replayed tree.

`ff squash BASE` replaces the commits after BASE with one commit holding one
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
  commit (`squash<-original` in `ff blame`).

Either way the result is checked: base's history plus the new change must
rebuild head's files.

### Changes: show, save, replay

```sh
ff changes [-n N] [-p] [REV]       # the last N commits that change files (10)
ff export FILE [-n N] [REV]        # save the last N (1) to FILE ("-": stdout)
ff replay FILE                     # add them to HEAD here
```

`ff changes` lists the commits that add changes (merges add none), newest
first, with lines added and removed per file; `-p` shows each diff.

`ff export` saves those commits as JSON: each one's author, time, message,
and changes, plus every change their edits build on (the changes that wrote
the lines they edit, through squashes too), so the file replays anywhere,
even into an empty repository. Every change is checked against its id when
it's read back.

`ff replay` adds each saved commit to HEAD as a new commit with the same
author, time, and message, bringing in any change it builds on that HEAD
lacks. HEAD's history and the commit's changes are merged by union, so a
replay never conflicts, like `ff merge`, but takes only those commits. A
commit HEAD already has is skipped, so replaying a file twice changes nothing;
replayed onto the commit it was saved from, it rebuilds the same commit ids.
Replay is journaled, so `ff undo` takes it back; a later undo may replay it
again, so it reads a file, not stdin.

### Journal and undo

Every ff command run in a repository is recorded in `.ff/journal.json`,
including read-only and failed ones, and so is anything changed between
commands without ff (edited files, a push arriving from another clone).

```sh
ff journal            # numbered list; x marks an undone entry
ff undo               # undo the last command that changed anything
ff undo N             # undo entry N and replay everything after it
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
ff serve [--sync REMOTE]... [--interval S] [--settle S] [--sync-every S] [--max-wait S]
ff sync [REMOTE]
```

`ff serve` is an always-on ff. It polls the work tree; once changed files
have been still for `--settle` seconds it stages and commits them as
`save <files>`, so every change becomes a revision. On a terminal it redraws
a status screen (files, recent revisions, journal, sync state, events, the
last command's output) and takes ff commands at its prompt (`log`, `undo`,
`checkout -b idea`, ...; `help`, `quit`). Piped, it prints events as lines.
All of its work goes through ordinary commands, so it is all in the journal.
A bare `undo` typed into serve takes back the last save together with the
edit it saved, so the file goes back too.

Serve also serves the project's `store` domains, such as the issue tracker
in `.ii`. Edits there are saved the same way, and each store syncs with every
remote it has (`ii remote add origin ...`). Serve itself doesn't know what
they are: it serves a list of repositories, and the first one takes the
commands.

`ff sync` fetches, then reconciles: fast-forward; *adopt* their commit if
its history already holds every change ours does (a history is its change
set, so nothing is lost and no merge commit is needed; equal sets pick the
smaller commit id); otherwise merge. It pushes to bare remotes. With
`--sync`, serve runs it whenever the remote moved, so two servers stay in
step through a bare hub or directly with each other, and settle on one
commit instead of merging each other's merges. Commands take a lock in
`.ff/lock`, so serve and another terminal never write at once.

To try ff on a real project, `scripts/ff_repo_from_repo.py` copies the files of the
git repository you're in (everything git tracks or would track, never `.git`)
into the workspace, `$WORKSPACE/ff_copy_<hash>`, and commits them there with
ff. The hash is of each file's path and content, and the message: the same
files find the copy made before, and changed ones make a new one. It prints
the copy's path.

```sh
ff_repo_from_repo.py [--source DIR] [-m MSG]
```

### Plugins and completion

Every command but `plugin` is a plugin: a module with a `COMMANDS` list
of `Command`s, each with its own options, completions, journal effect, and
the lines its result shows as. ff is a testbed for ways of working with
files and version control, so even init, status and undo are plugins you
can replace. The core keeps only `plugin`, so a broken plugin can always
be fixed.

The parts every command-line tool shares are `ff.host`: parsing, output
modes, JSON errors, piped input, finding and loading plugins, and shell
completion. A tool is a `Tool` (`ff.host.tool`): its name (which names its
own output mode, its mode variable `NAMEOUTMODE`, and its config and cache,
`NAME_CONFIG` and `NAME_CACHE`), its built-in plugins, and how a command
runs. ff is the first (`FF` in `cli.py`): a command runs in its
repository, under its lock, and is journaled. ii and pedigree are to
follow (PLAN.md).

A command doesn't print: it returns its result, a JSON value, and the core
shows it.

```python
from ff import completers
from ff.plugin import Command, Context

def run(ctx: Context) -> dict:          # ctx: args, repo, cwd, author, time
    return {"rev": ctx.args.rev}

COMMANDS = [
    Command("echo-rev", "print a revision", run,
            lambda p: p.add_argument("rev", nargs="?", default="HEAD"),
            human_lines=lambda r: [f"revision {r['rev']}"],  # default: plain lines
            script_lines=lambda r: [r["rev"]],             # default: the human lines
            effect="reads",              # reads | writes | refs | remote
            complete={"rev": completers.revisions}),
]
```

The effect is recorded with each journal entry, so undo replays plugin
commands correctly: `reads` are skipped, `writes` run again, `refs` re-apply
their recorded ref changes, and `remote` commands run their `replay`
function instead of contacting the remote.

Commands load in four scopes, each able to replace the one before (except
core): core, builtin (`ff.plugins`), user, project. User plugins
are listed under `"plugins"` in `~/.config/ff/config.json` (or
`$FF_CONFIG`), project plugins in `.ff/config.json`. An entry is a module
name, a `.py` file, or a folder of them (`tools/`); relative paths are
relative to the config's folder (user) or the work tree (project). A plugin
that fails to load is a warning, not an error.

```sh
ff plugin                                   # every command and its scope
ff plugin add examples/plugins/todo.py      # this repository
ff plugin add examples/plugins/ --user      # every repository of yours
ff plugin rm examples/plugins/todo.py
eval "$(ff completion zsh)"                 # or bash; init.sh does this
                                             # (the scripts: src/ff/shell/)
```

Examples: the built-ins in `src/ff/plugins/` (`blame`, `squash`,
`domains`, and `remotes`, which shows the remote effects), and
`examples/plugins/`: `stats` (commits and lines per author), `todo` (TODO
lines with their authors), and `wip` (commit everything; undoable).

### Performance benchmarks

`benchmarks/` generates file trees procedurally (random, but the same bytes
for the same seed) and times a fixed sequence of ff commands on each: init,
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
python benchmarks/run.py --preset quick --label baseline
python benchmarks/run.py --large-size 500MB --only large-text large-binary
python benchmarks/run.py --list            # the scenarios at a preset
python benchmarks/compare.py benchmarks/reports/OLD.json benchmarks/reports/NEW.json
python benchmarks/generate.py OUT --files 1000 --binary 0.2   # just a tree
```

Reports go to `benchmarks/reports/` as `<time>_<label>.json` (for compare)
and `.md` (to read). They note the git commit and whether `src` was modified.
Compare runs on the same machine and preset; the load average is recorded
because a busy machine skews times.
