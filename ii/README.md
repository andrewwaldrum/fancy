# ii

An issue tracker: Markdown files in `.ii/`, a repository of its own kept
by [ff](../ff/README.md), with links between items (parents, blockers,
commits, paths). `ii X` is `cit issues X`. Its code still sits in ff's
`conflux.vcs` package (tracker, ii, plugins/issues), until the
renames in [PLAN.md](../PLAN.md).

```
ii/
  src/conflux/vcs/tracker.py          items, links, templates, its own repository
  src/conflux/vcs/ii.py               the `ii` command: `cit issues ...`
  src/conflux/vcs/plugins/issues.py   the `issues` command, an ff plugin
  tests/                              unittest suite (uses ff's test Sandbox)
```

Its dependency questions (cycles, what's ready or blocked) are
`fancy_types.graph`'s; its items' history is read with fancy_data_store.

Run from this directory, in the checkout's venv: `pytest -q`.

## Use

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

