"""cit's built-in commands, as plugins.

Each module has a COMMANDS list (see conflux.vcs.plugin), loaded in the
order registry.BUILTIN lists them:

    basic     add, rm, restore, status, commit, log, show, diff
    branches  branch, checkout, merge, tag
    remotes   remote, fetch, pull, push, sync (journal effects for remotes)
    inspect   instance, history, verify, cat-file (read only)
    blame     blame (a small read-only plugin)
    squash    squash (a plugin that writes)
    domains   domain, config (subcommand-aware completions)
    changes   changes, export, replay (series of changes in a file)
    issues    issue, req: the issue tracker in .ii (per-use journal effects)
"""
