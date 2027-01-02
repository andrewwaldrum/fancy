"""ff's built-in commands, as plugins: every command but `plugin`.

Each module has a COMMANDS list (see ff.plugin), loaded in the order
registry.BUILTIN lists them:

    start       init, clone (each starts a journal)
    basic       add, rm, restore, status, commit, log, show, diff
    modified    modified (tracked files changed, a path a line: they pipe)
    untracked   untracked (files not tracked, a path a line)
    journal     journal, undo
    serve       serve (stays on; journaled as started)
    completion  completion (the shell scripts)
    branches    branch, checkout, merge, tag
    remotes     remote, fetch, pull, push, sync (journal effects for remotes)
    inspect     instance, history, verify, cat-file (read only)
    blame       blame (a small read-only plugin)
    squash      squash (a plugin that writes)
    domains     domain, config (subcommand-aware completions)
    changes     changes, export, replay (series of changes in a file)

ii's `issues` (ii.ff_plugin) is listed there too, for now.

A command returns its result and doesn't print: the core shows it in the
output mode (human, ff, json, or script; see ff.plugin.OutMode).
"""
