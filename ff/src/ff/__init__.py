"""ff: git-style version control on conflict-free histories (the porcelain).

The repository stores three things and the relationship between them:

    instance  A snapshot of files, named by the hash of its content alone.
    change    One edit to the files: a `fancy_types.change.Change` whose payload
              edits lines (see fancy_data_store.files), so concurrent edits merge.
    commit    An instance and the history that makes it: parents plus the
              changes the commit adds. Replaying the history, in the
              repository's order, rebuilds the instance.

The same instance can be reached by many histories, so one instance id can
belong to many commits. Merging takes the union of two histories, which
never conflicts.

The objects, the files CRDT and the commit graph are fancy_data_store's:
ff's plumbing. Modules here:
    repo      a repository on disk: refs, HEAD, index, work tree, status
    domains   a project as domains and values: configurations
    stores    store domains: a tool's own repository in the project (.ii, .pp)
    blame     who wrote each line, through squashes
    squash    one change for a run of commits: diff or blame strategy
    series    the last commits' changes: saved to a file, replayed anywhere
    commands  what each command does
    journal   every command run, as a Versioned over repository states; undo
    serve     the always-on `ff serve`: save, sync, status screen
    plugin    the plugin API: Command, Context, effects
    completers  argument completers for plugins (branches, paths, ...)
    cli       ff as a tool on the host: FF, running in the repository
    host      what every command-line tool shares (ii and pedigree too):
              output modes, piped input, plugins, completion, run_tool
    plugins   the built-in commands, as plugins
    ff_util   an ff repository as a fancy_data_store SourceControl
    testing   Sandbox: a temporary directory to run ff in, for tests
"""

__version__ = "0.1.0"
