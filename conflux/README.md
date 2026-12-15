# conflux

Conflict-free data types: values that replicas edit apart and merge, and
`cc`, a git-style version control system built on them whose merges never
conflict. Standalone: it does not depend on fancy.

```
conflux/
  src/conflux/cfdt.py      Change, ordering, replay, Versioned, Value
  src/conflux/vcs/         cc: objects, files CRDT, history, repo, commands, cli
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

## cc

`cc` stores three kinds of things and the relationship between them:

- **instance**: a snapshot of files, named by the hash of its content alone.
- **change**: one edit to the files, a `cfdt.Change` whose payload edits
  lines, so concurrent edits combine.
- **commit**: an instance plus the history that makes it (parents and the
  changes it adds). Replaying the history in the repository's order rebuilds
  the instance; `cc verify` checks this.

Many histories can reach the same instance, so an instance id can belong to
several commits (`cc instance` lists them). A merge takes the union of two
histories, so it never conflicts: edits to different lines both land,
concurrent replacements of one line keep both, and for binary files or
remove-versus-edit the change that applies later wins. `merge` lists the
files where it combined concurrent edits so you can review them.

```sh
cc init | clone SRC [DIR] | add | rm | restore | status | commit -m MSG [-a]
cc log | show | diff [--staged] [REV [REV]]
cc branch | checkout [-b NEW] [TARGET] | merge REV | tag
cc remote add NAME PATH | fetch | pull | push [REMOTE [BRANCH]]
cc instance [REV]          # the instance and every commit that reaches it
cc history [REV] [--minimal]  # changes in apply order (or a minimal set)
cc verify [REV]            # replay history; check it builds the instance
cc cat-file ID
```

Remotes are local paths. Push to a bare repository (`cc init --bare`).

### Domains and configurations

A project is described as a set of domains, each with a value:

| kind        | is                               | its value                              |
|-------------|----------------------------------|----------------------------------------|
| `folder`    | a path in the work tree          | computed: the instance id of its files |
| `submodule` | a nested cc repository at a path | the commit it is pinned to             |
| `external`  | a dependency (`--source pypi`)   | the version it is pinned to            |
| `meta`      | project metadata, anything else  | any JSON                               |

```sh
cc domain add project meta --value '{"name": "demo", "version": "0.1.0"}'
cc domain add src folder --path src
cc domain add numpy external --source pypi --value 1.26.4
cc domain add lib submodule --path vendor/lib && cc domain pin lib
cc domain                     # list the declarations
cc config [REV] [--json]      # the configuration: one equation per domain
```

An equation is `domain=value` (`numpy=1.26.4`); a configuration is the
equations of a revision (`work`, `index`, or any revision), and has a
content id like an instance: equal equations, equal ids. `--json` gives the
project as a dict of domains and values.

Declarations live in `domains.jsonl`, a tracked file with one JSON object per
line, so they version and merge with the code: concurrent edits to different
domains both land, and concurrent assignments to the same domain show up as
a conflict (`numpy=1.26.5 | 2.0.0`) until `cc domain set` picks one. A nested
repository's files are skipped by the parent; `cc config` notes when it has
moved off its pin.

### Blame and squash

```sh
cc blame PATH [REV]                     # who wrote each line
cc squash BASE [--strategy blame|diff] [-m MSG]
```

A line's id starts with the digest of the change that wrote it, so blame
reads each line's change straight from the replayed tree.

`cc squash BASE` replaces the commits after BASE with one commit holding one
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
  commit (`squash<-original` in `cc blame`).

Either way the result is checked: base's history plus the new change must
rebuild head's files.

### Journal and undo

Every cc command run in a repository is recorded in `.cc/journal.json`,
including read-only and failed ones, and so is anything changed between
commands without cc (edited files, a push arriving from another clone).

```sh
cc journal            # numbered list; x marks an undone entry
cc undo               # undo the last command that changed anything
cc undo N             # undo entry N and replay everything after it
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
cc serve [--sync REMOTE]... [--interval S] [--settle S] [--sync-every S] [--max-wait S]
cc sync [REMOTE]
```

`cc serve` is an always-on cc. It polls the work tree; once changed files
have been still for `--settle` seconds it stages and commits them as
`save <files>`, so every change becomes a revision. On a terminal it redraws
a status screen (files, recent revisions, journal, sync state, events, the
last command's output) and takes cc commands at its prompt (`log`, `undo`,
`checkout -b idea`, ...; `help`, `quit`). Piped, it prints events as lines.
All of its work goes through ordinary commands, so it is all in the journal.
A bare `undo` typed into serve takes back the last save together with the
edit it saved, so the file goes back too.

`cc sync` fetches, then reconciles: fast-forward; *adopt* their commit if
its history already holds every change ours does (a history is its change
set, so nothing is lost and no merge commit is needed; equal sets pick the
smaller commit id); otherwise merge. It pushes to bare remotes. With
`--sync`, serve runs it whenever the remote moved, so two servers stay in
step through a bare hub or directly with each other, and settle on one
commit instead of merging each other's merges. Commands take a lock in
`.cc/lock`, so serve and another terminal never write at once.

To try cc on a real project, `scripts/cc_snapshot.py` copies the files of the
git repository you're in (everything git tracks or would track, never `.git`)
into a subfolder, `cc-copy` by default, and commits them there with cc:

```sh
python3.12 scripts/cc_snapshot.py [--source DIR] [--dest NAME] [-m MSG]
```
