"""cc: git-style version control on conflict-free histories.

The repository stores three things and the relationship between them:

    instance  A snapshot of files, named by the hash of its content alone.
    change    One edit to the files: a `fancy_types.change.Change` whose payload
              edits lines (see files.py), so concurrent edits merge.
    commit    An instance and the history that makes it: parents plus the
              changes the commit adds. Replaying the history, in the
              repository's order, rebuilds the instance.

The same instance can be reached by many histories, so one instance id can
belong to many commits. Merging takes the union of two histories, which
never conflicts.

Modules:
    objects   the content-addressed store
    files     the files CRDT: how changes edit files, and how to make them
    history   the commit graph, and the changes behind each instance
    repo      a repository on disk: refs, HEAD, index, work tree, status
    domains   a project as domains and values: configurations
    blame     who wrote each line, through squashes
    squash    one change for a run of commits: diff or blame strategy
    series    the last commits' changes: saved to a file, replayed anywhere
    graph     dependency graphs: typed edges, cycles, what's ready or blocked
    tracker   the issue tracker in .ii: items, links, templates, its own repo
    commands  what each command does
    journal   every command run, as a Versioned over repository states; undo
    serve     the always-on `cit serve`: save, sync, status screen
    plugin    the plugin API: Command, Context, effects
    completers  argument completers for plugins (branches, paths, ...)
    registry  finding commands: core, built-in, user, and project plugins
    complete  shell completion from each command's options
    plugins   the built-in commands, as plugins
    cli       the `cit` command line: the core plugins plug into
"""
