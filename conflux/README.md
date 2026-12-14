# conflux

Conflict-free data types: values that replicas edit apart and merge, and
`cfx`, a git-style version control system built on them whose merges never
conflict. Standalone: it does not depend on fancy.

```
conflux/
  src/conflux/cfdt.py      Change, ordering, replay, Versioned, Value
  src/conflux/vcs/         cfx: objects, files CRDT, history, repo, commands, cli
  examples/                runnable examples
  tests/                   unittest suite
```

Run from this directory:

```sh
PYTHONPATH=src python3.12 examples/cftd_example.py
PYTHONPATH=src python3.12 examples/cfx_example.py
PYTHONPATH=src python3.12 -m unittest discover -s tests
pip install -e .           # or install it instead of setting PYTHONPATH
```

## cfx

`cfx` stores three kinds of things and the relationship between them:

- **instance**: a snapshot of files, named by the hash of its content alone.
- **change**: one edit to the files, a `cfdt.Change` whose payload edits
  lines, so concurrent edits combine.
- **commit**: an instance plus the history that makes it (parents and the
  changes it adds). Replaying the history in the repository's order rebuilds
  the instance; `cfx verify` checks this.

Many histories can reach the same instance, so an instance id can belong to
several commits (`cfx instance` lists them). A merge takes the union of two
histories, so it never conflicts: edits to different lines both land,
concurrent replacements of one line keep both, and for binary files or
remove-versus-edit the change that applies later wins. `merge` lists the
files where it combined concurrent edits so you can review them.

```sh
cfx init | clone SRC [DIR] | add | rm | restore | status | commit -m MSG [-a]
cfx log | show | diff [--staged] [REV [REV]]
cfx branch | checkout [-b NEW] [TARGET] | merge REV | tag
cfx remote add NAME PATH | fetch | pull | push [REMOTE [BRANCH]]
cfx instance [REV]          # the instance and every commit that reaches it
cfx history [REV] [--minimal]  # changes in apply order (or a minimal set)
cfx verify [REV]            # replay history; check it builds the instance
cfx cat-file ID
```

Remotes are local paths. Push to a bare repository (`cfx init --bare`).
