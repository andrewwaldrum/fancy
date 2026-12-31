"""The `ff` command line: the core that plugins plug into.

Run `ff -h` for the commands, or `ff <command> -h` for one. `-C DIR` runs
as if started in DIR. The author and time of new commits come from the
FF_AUTHOR and FF_TIME environment variables when set.

Most commands are plugins (see plugin.py and registry.py): the core finds
them, builds the parser from their options, opens the repository, takes
its lock, and records each command in the journal (see journal.py) with
the effect the command declares, so `ff undo` can replay it later.

The core keeps the commands that are the machinery itself: init and clone
(which start a journal), journal and undo, serve (which runs other
commands), plugin (which lists and configures plugins), and completion.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import io
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

from fancy_data_store.objects import MissingObject

from . import commands as cmd
from . import journal as jr
from . import registry as reg
from . import serve as srv
from .complete import SHELLS, complete, global_prefix, script
from .plugin import CliError, Command, Context, format_time, require
from .registry import Registry, Source
from .repo import (
    ORDERS,
    Repo,
    RepoError,
    init_repo,
    locked,
    open_repo,
    read_config,
    write_config,
)

# ===================================================================
# Who and when
# ===================================================================


def author_of(repo: Repo | None) -> str:
    return (
        os.environ.get("FF_AUTHOR")
        or (read_config(repo).get("user") if repo else None)
        or getpass.getuser()
    )


def now() -> int:
    return int(os.environ.get("FF_TIME") or time.time())


def find_repo(cwd: Path) -> Repo | None:
    try:
        return open_repo(cwd)
    except RepoError:
        return None


def created_by(ctx: Context) -> jr.Record:
    return jr.Record("command", ctx.time, ctx.author, argv=ctx.args.argv)


# ===================================================================
# Core commands
# ===================================================================


def run_init(ctx: Context) -> None:
    a = ctx.args
    repo = init_repo(ctx.cwd / (a.directory or "."), bare=a.bare, order=a.order)
    jr.start_journal(repo, created_by(ctx), execute)
    print(f"Initialized empty {'bare ' if a.bare else ''}ff repository in {repo.dir}")


def init_options(p) -> None:
    p.add_argument("directory", nargs="?")
    p.add_argument("--bare", action="store_true", help="no work tree (to push to)")
    p.add_argument(
        "--order", default="clock", choices=sorted(ORDERS), help="history order"
    )


def run_clone(ctx: Context) -> None:
    source = (ctx.cwd / ctx.args.source).resolve()
    target = ctx.cwd / (ctx.args.directory or source.name)
    repo = cmd.clone(source, target, bare=ctx.args.bare)
    jr.start_journal(repo, created_by(ctx), execute)
    print(f"Cloned {source} into {repo.root}")


def clone_options(p) -> None:
    p.add_argument("source")
    p.add_argument("directory", nargs="?")
    p.add_argument("--bare", action="store_true")


def journal_line(entry: jr.Entry, numbers: dict[str, int]) -> str:
    record = entry.record
    mark = "x" if entry.undone_by is not None else " "
    note = f"  (undone by {entry.undone_by})" if entry.undone_by is not None else ""
    when = format_time(record.time)[:-4]
    text = jr.describe(record, numbers)
    return f"{entry.number:>4}{mark} {when}  {record.author:<10} {text}{note}"


def run_journal(ctx: Context) -> None:
    journal = jr.open_journal(ctx.repo, execute)
    listed = jr.entries(journal)
    numbers = {e.hash: e.number for e in listed}
    if journal.created is not None:
        print(journal_line(jr.Entry(0, "", journal.created, None), numbers))
    count = ctx.args.max_count
    for entry in listed[-count:] if count else listed:
        print(journal_line(entry, numbers))


def run_undo(ctx: Context) -> None:
    journal = jr.open_journal(ctx.repo, execute)
    result = jr.undo(
        journal, ctx.args.number, author=ctx.author, time=ctx.time, execute=execute
    )
    numbers = {e.hash: e.number for e in jr.entries(journal)}
    entry = result.undone
    if entry.record.kind == "undo":
        target = numbers[entry.record.target]
        redone = jr.describe(jr.entries(journal)[target - 1].record, numbers)
        print(f"Redid {target}: {redone} (by undoing {entry.number})")
    else:
        print(f"Undid {entry.number}: {jr.describe(entry.record, numbers)}")
    for record in result.rerun:
        print(f"  re-ran: {jr.describe(record)}")


def journal_numbers(c) -> list[str]:
    if c.repo is None:
        return []
    return [str(e.number) for e in jr.entries(jr.open_journal(c.repo, execute))]


def run_serve(ctx: Context) -> None:
    a = ctx.args
    options = srv.ServeOptions(
        interval=a.interval,
        settle=a.settle,
        remotes=tuple(a.sync or ()),
        sync_every=a.sync_every,
        max_wait=a.max_wait,
    )
    srv.serve(
        [target(ctx.repo, options), *map(store_target(options), cmd.stores(ctx.repo))]
    )


def target(repo: Repo, options: srv.ServeOptions) -> srv.Target:
    return srv.Target(repo, options, lambda argv: run_captured(repo.root, argv))


def store_target(options: srv.ServeOptions):
    """Serving a store domain (like the issue tracker in .ii): saved like
    the project, and synced with every remote it has."""

    def make(repo: Repo) -> srv.Target:
        remotes = tuple(cmd.remotes(repo))
        return target(repo, replace(options, remotes=remotes))

    return make


def serve_options(p) -> None:
    p.add_argument(
        "--sync", action="append", metavar="REMOTE", help="keep in sync (repeatable)"
    )
    p.add_argument(
        "--interval", type=float, default=0.5, help="seconds between file checks"
    )
    p.add_argument(
        "--settle",
        type=float,
        default=1.0,
        help="seconds files must be still before they're saved",
    )
    p.add_argument(
        "--sync-every", type=float, default=2.0, help="seconds between sync checks"
    )
    p.add_argument(
        "--max-wait",
        type=float,
        default=30.0,
        help="save after this many seconds even if files keep changing",
    )


# ===================================================================
# Plugins and completion
# ===================================================================

PLUGIN_USAGE = "usage: ff plugin [list] | ff plugin add|rm SOURCE [--user]"


def plugin_lines(registry: Registry) -> list[str]:
    lines = []
    for name, loaded in registry.commands.items():
        origin = "" if loaded.scope in ("core", "builtin") else f"  {loaded.origin}"
        replaces = f"  (replaces {loaded.replaces})" if loaded.replaces else ""
        lines.append(f"{name:<12} {loaded.scope:<8}{origin}{replaces}")
    return lines + [f"problem: {p}" for p in registry.problems]


def stored_spec(spec: str, cwd: Path, base: Path) -> str:
    """A plugin entry as stored: a path relative to `base` when it's inside,
    otherwise absolute; a module name as given."""
    if not reg.is_path(spec):
        return spec
    path = (cwd / Path(spec).expanduser()).resolve()
    try:
        return path.relative_to(base.resolve()).as_posix()
    except ValueError:
        return str(path)


def edit_plugins(config: dict, spec: str, adding: bool) -> dict:
    listed = reg.specs(config)
    if adding and spec in listed:
        raise CliError(f"{spec} is already listed")
    if not adding and spec not in listed:
        raise CliError(f"{spec} isn't listed (see ff plugin)")
    kept = [*listed, spec] if adding else [s for s in listed if s != spec]
    return {**config, "plugins": kept}


def run_plugin(ctx: Context) -> None:
    a = ctx.args
    repo = find_repo(ctx.cwd)
    if a.action in (None, "list"):
        print("\n".join(plugin_lines(reg.load(repo, CORE, fresh=True))))
        return
    require(a.source is not None, PLUGIN_USAGE)
    adding = a.action == "add"
    if a.user:
        base = reg.user_config_path().parent
        spec = stored_spec(a.source, ctx.cwd, base)
        check_plugin(Source("user", spec, base), adding)
        reg.write_user_config(edit_plugins(reg.read_user_config(), spec, adding))
        where = str(reg.user_config_path())
    else:
        if repo is None:
            raise CliError("not in a repository (use --user for every repository)")
        spec = stored_spec(a.source, ctx.cwd, repo.root)
        check_plugin(Source("project", spec, repo.root), adding)
        with locked(repo):
            write_config(repo, edit_plugins(read_config(repo), spec, adding))
        where = f"{repo.dir / 'config.json'}"
    print(f"{'Added' if adding else 'Removed'} plugin {spec} ({where})")


def check_plugin(source: Source, adding: bool) -> None:
    """Refuses to add a plugin that doesn't load."""
    if not adding:
        return
    commands, problems = reg.load_source(source)
    if problems:
        raise CliError("not added: " + "; ".join(problems))
    if not commands:
        raise CliError(f"not added: {source.spec} has no commands")


def plugin_options(p) -> None:
    p.add_argument("action", nargs="?", choices=["list", "add", "rm"])
    p.add_argument("source", nargs="?", help="a module name, .py file, or folder")
    p.add_argument(
        "--user", action="store_true", help="the user's config, not the repository's"
    )


def plugin_sources(c) -> list[str]:
    if c.words[1:2] == ("rm",):
        project = reg.specs(read_config(c.repo)) if c.repo else []
        return project + reg.specs(reg.read_user_config())
    if c.words[1:2] == ("add",):
        from .completers import paths

        return paths(c)
    return []


def run_completion(ctx: Context) -> None:
    print(script(ctx.args.shell), end="")


def completion_options(p) -> None:
    p.add_argument("shell", choices=SHELLS)


CORE = [
    Command(
        "init", "create an empty repository", run_init, init_options, needs_repo=False
    ),
    Command("clone", "copy a repository", run_clone, clone_options, needs_repo=False),
    Command(
        "journal",
        "list every command run here, numbered",
        run_journal,
        lambda p: p.add_argument("-n", "--max-count", type=int, default=None),
        effect="reads",
    ),
    Command(
        "undo",
        "undo a command (default: the last that changed anything) and replay "
        "the ones after it",
        run_undo,
        lambda p: p.add_argument(
            "number", nargs="?", type=int, help="journal entry to undo"
        ),
        complete={"number": journal_numbers},
    ),
    Command(
        "serve",
        "stay on: save each file change as a commit, sync, and take commands",
        run_serve,
        serve_options,
        effect="reads",
        complete={
            "sync": lambda c: (
                list(read_config(c.repo).get("remotes", {})) if c.repo else []
            )
        },
    ),
    Command(
        "plugin",
        "list the commands and where they come from; add or remove plugins",
        run_plugin,
        plugin_options,
        needs_repo=False,
        complete={"source": plugin_sources},
    ),
    Command(
        "completion",
        'print a shell completion script: eval "$(ff completion zsh)"',
        run_completion,
        completion_options,
        needs_repo=False,
    ),
]

FIRST = ("init", "clone")


# ===================================================================
# Parsing and running
# ===================================================================


def help_order(registry: Registry) -> list[str]:
    """init and clone, then the plugins, then the rest of the core."""
    names = list(registry.commands)
    group = {
        n: 0 if n in FIRST else 2 if registry.commands[n].scope == "core" else 1
        for n in names
    }
    return sorted(names, key=lambda n: group[n])


def build_parser(
    registry: Registry | None = None, only: str | None = None
) -> argparse.ArgumentParser:
    """The parser for every command, or for just `only`.

    With `only`, that command's plugin is imported for its options. Without
    it, each command is listed by name and help, which needs no imports:
    enough for `ff -h` and for an unknown command's error.

    Raises:
        PluginError: If the plugin of `only` fails to load.
    """
    registry = registry or reg.load(None, CORE)
    parser = argparse.ArgumentParser(
        prog="ff",
        description="Version control on conflict-free histories: merges never conflict.",
    )
    parser.add_argument(
        "-C", dest="cwd", metavar="DIR", help="run as if started in DIR"
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")
    if only is not None:
        command = registry.get(only)
        command.options(
            sub.add_parser(only, help=command.help, description=command.help)
        )
        return parser
    for name in help_order(registry):
        entry = registry.commands[name]
        sub.add_parser(name, help=entry.help, description=entry.help)
    return parser


def wanted(argv: list[str], registry: Registry) -> str | None:
    """The command argv names, if it's one of the registry's."""
    rest = command_argv(argv)
    return rest[0] if rest and rest[0] in registry.commands else None


def command_argv(argv: list[str]) -> list[str]:
    """The arguments from the command name on, without -C options."""
    rest = list(argv)
    while rest and rest[0].startswith("-C"):
        rest = rest[2:] if rest[0] == "-C" else rest[1:]
    return rest


def start_dir(argv: list[str]) -> Path:
    """The directory -C options (before the command) point to."""
    cwd, rest = Path.cwd(), list(argv)
    while rest and rest[0].startswith("-C"):
        value, rest = (
            (rest[1], rest[2:]) if rest[0] == "-C" else (rest[0][2:], rest[1:])
        )
        cwd = cwd / value
    return cwd.resolve()


def execute(repo: Repo, record: jr.Record) -> None:
    """Runs a recorded command again, quietly, as its author at its time.
    A "remote" command runs its replay function, which doesn't contact the
    remote.

    Raises:
        RepoError: If the command isn't available (its plugin is gone).
    """
    registry = reg.load(repo, CORE)
    try:
        command = registry.get(record.argv[0])
    except reg.PluginError as error:
        raise RepoError(str(error)) from None
    if command is None:
        raise RepoError(f"no command {record.argv[0]!r} (was its plugin removed?)")
    args = build_parser(registry, command.name).parse_args(record.argv)
    ctx = Context(
        args, repo, repo.root / record.cwd, record.author, record.time, replaying=True
    )
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            (command.replay or command.run)(ctx)
        except CliError as error:
            raise RepoError(str(error)) from None


def run_recorded(command: Command, ctx: Context) -> None:
    """Runs a command in a repository and records it in the journal. Undo
    records itself when it succeeds; serve is recorded as started, and
    runs after the lock is released."""
    repo, argv = ctx.repo, ctx.args.argv
    journal = jr.open_journal(repo, execute)
    current = jr.catch_up(journal, ctx.author, ctx.time)
    rel = ctx.cwd.relative_to(repo.root).as_posix()
    record = jr.Record(
        "command",
        ctx.time,
        ctx.author,
        argv=argv,
        cwd="" if rel == "." else rel,
        effect=command.effect_of(argv),
    )
    if command.name == "serve":
        jr.record_command(journal, record, current, lambda: None)
    elif command.name != "undo":
        jr.record_command(journal, record, current, lambda: command.run(ctx))
    else:
        try:
            command.run(ctx)
        except Exception as error:
            failure = error  # `error` is unbound once the except block ends

            def fail() -> None:
                raise failure

            jr.record_command(journal, record, current, fail)


def run_command(command: Command, args: argparse.Namespace, cwd: Path) -> None:
    if not command.needs_repo:
        command.run(Context(args, None, cwd, author_of(None), now()))
        return
    repo = open_repo(cwd)
    ctx = Context(args, repo, cwd, author_of(repo), now())
    with locked(repo):
        run_recorded(command, ctx)
    if command.name == "serve":
        command.run(ctx)


def print_completions(argv: list[str]) -> int:
    words = argv[1:]
    if words[:1] == ["--"]:
        words = words[1:]
    _, cwd, _ = global_prefix(words or [""], Path.cwd())
    registry = reg.load(find_repo(cwd), CORE)
    found = complete(registry, words, Path.cwd(), find_repo)
    if found:
        print("\n".join(found))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Runs one ff command. Returns the exit status."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["__complete"]:
        return print_completions(argv)
    cwd = start_dir(argv)
    registry = reg.load(find_repo(cwd), CORE)
    for problem in registry.problems:
        print(f"ff: warning: {problem}", file=sys.stderr)
    try:
        args = build_parser(registry, wanted(argv, registry)).parse_args(argv)
        args.argv = command_argv(argv)
        run_command(registry.get(args.command), args, cwd)
    except (RepoError, CliError, MissingObject, reg.PluginError) as error:
        message = error.args[0] if error.args else str(error)
        print(f"ff: {message}", file=sys.stderr)
        return 1
    return 0


def run_captured(root: Path, argv: list[str]) -> tuple[int, str]:
    """Runs an ff command in `root`, returning its exit status and output."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = main(["-C", str(root), *argv])
        except SystemExit as exit:  # argparse errors and -h
            code = exit.code if isinstance(exit.code, int) else 1
    return code, out.getvalue()


if __name__ == "__main__":
    sys.exit(main())
