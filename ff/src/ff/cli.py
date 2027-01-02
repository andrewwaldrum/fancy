"""The `ff` command line: ff as a tool on the host (see ff.host).

Run `ff -h` for the commands, or `ff <command> -h` for one. `-C DIR` runs
as if started in DIR. The author and time of new commits come from the
FF_AUTHOR and FF_TIME environment variables when set.

The host parses, picks the output mode (`--outmode=human|ff|json|script`,
anywhere before `--`, else FFOUTMODE, else human), fills piped items, and
shows each command's result (in json mode errors too, `{"errors": [...]}`
on stdout). What's ff's own is here: a command runs in its repository,
under its lock, and is recorded in the journal (see journal.py) with the
effect it declares, so `ff undo` can replay it later.

Every command but `plugin` is a plugin (see plugin.py and ff.plugins).
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import io
import os
import sys
import time
from pathlib import Path
from typing import TextIO

from fancy_data_store.objects import MissingObject

from . import journal as jr
from .host import registry as reg
from .host.tool import Tool, build_parser, run_tool
from .plugin import CliError, Command, Completion, Context, Result, require
from .repo import (
    DIR,
    Repo,
    RepoError,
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


# ===================================================================
# ff plugin: the one command the core keeps
# ===================================================================

PLUGIN_USAGE = "usage: ff plugin [list] | ff plugin add|rm SOURCE [--user]"


def plugin_lines(r: Result) -> list[str]:
    if "commands" not in r:
        return [f"{'Added' if r['added'] else 'Removed'} plugin {r['spec']} ({r['config']})"]
    lines = []
    for c in r["commands"]:
        origin = "" if c["scope"] in ("core", "builtin") else f"  {c['origin']}"
        replaces = f"  (replaces {c['replaces']})" if c["replaces"] else ""
        lines.append(f"{c['name']:<12} {c['scope']:<8}{origin}{replaces}")
    return lines + [f"problem: {p}" for p in r["problems"]]


def run_plugin(ctx: Context) -> Result:
    a = ctx.args
    repo = find_repo(ctx.cwd)
    if a.action in (None, "list"):
        return reg.plugin_list(reg.load(FF, repo, fresh=True))
    require(a.source is not None, PLUGIN_USAGE)
    adding = a.action == "add"
    if a.user:
        base = reg.user_config_path(FF).parent
        spec = reg.stored_spec(a.source, ctx.cwd, base)
        reg.check_plugin(reg.Source("user", spec, base), adding, Command)
        config = reg.edit_plugins(reg.read_user_config(FF), spec, adding, FF.name)
        reg.write_user_config(FF, config)
        where = str(reg.user_config_path(FF))
    else:
        if repo is None:
            raise CliError("not in a repository (use --user for every repository)")
        spec = reg.stored_spec(a.source, ctx.cwd, repo.root)
        reg.check_plugin(reg.Source("project", spec, repo.root), adding, Command)
        with locked(repo):
            write_config(repo, reg.edit_plugins(read_config(repo), spec, adding, FF.name))
        where = f"{repo.dir / 'config.json'}"
    return {"added": adding, "spec": spec, "config": where}


def plugin_options(p) -> None:
    p.add_argument("action", nargs="?", choices=["list", "add", "rm"])
    p.add_argument("source", nargs="?", help="a module name, .py file, or folder")
    p.add_argument(
        "--user", action="store_true", help="the user's config, not the repository's"
    )


def plugin_sources(c: Completion) -> list[str]:
    if c.words[1:2] == ("rm",):
        project = reg.specs(read_config(c.repo)) if c.repo else []
        return project + reg.specs(reg.read_user_config(FF))
    if c.words[1:2] == ("add",):
        from .completers import paths

        return paths(c)
    return []


CORE = (
    Command(
        "plugin",
        "list the commands and where they come from; add or remove plugins",
        run_plugin,
        plugin_options,
        human_lines=plugin_lines,
        script_lines=lambda r: [c["name"] for c in r["commands"]],
        needs_repo=False,
        complete={"source": plugin_sources},
    ),
)
"""The commands the core keeps: `plugin`, so plugins can always be fixed.
Every other command is a plugin."""


# ===================================================================
# Running a command ff's way: in its repository, locked, journaled
# ===================================================================


def execute(repo: Repo, record: jr.Record) -> None:
    """Runs a recorded command again, quietly, as its author at its time.
    A "remote" command runs its replay function, which doesn't contact the
    remote. Its result isn't shown.

    Raises:
        RepoError: If the command isn't available (its plugin is gone).
    """
    registry = reg.load(FF, repo)
    try:
        command = registry.get(record.argv[0])
    except reg.PluginError as error:
        raise RepoError(str(error)) from None
    if command is None:
        raise RepoError(f"no command {record.argv[0]!r} (was its plugin removed?)")
    args = build_parser(FF, registry, command.name).parse_args(record.argv)
    ctx = Context(args, repo, repo.root / record.cwd, record.author, record.time, replaying=True)
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            (command.replay or command.run)(ctx)
        except CliError as error:
            raise RepoError(str(error)) from None


def run_recorded(command: Command, ctx: Context) -> Result:
    """Runs a command in a repository, records it in the journal the way
    it asks (see Journaling), and returns its result."""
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
    if command.journaling == "before":
        jr.record_command(journal, record, current, lambda: None)
        return None
    if command.journaling == "around":
        results: list[Result] = []
        jr.record_command(journal, record, current, lambda: results.append(command.run(ctx)))
        return results[0]
    try:
        return command.run(ctx)
    except Exception as error:
        failure = error  # `error` is unbound once the except block ends

        def fail() -> None:
            raise failure

        jr.record_command(journal, record, current, fail)


def run_command(command: Command, args: argparse.Namespace, cwd: Path) -> Result:
    """Runs a command where it belongs, and returns its result: as is for
    one that needs no repository; else in the repository, locked and
    journaled, and for serve after the lock is released."""
    if not command.needs_repo:
        return command.run(Context(args, None, cwd, author_of(None), now()))
    repo = open_repo(cwd)
    ctx = Context(args, repo, cwd, author_of(repo), now())
    with locked(repo):
        result = run_recorded(command, ctx)
    if command.journaling == "before":
        return command.run(ctx)
    return result


# ===================================================================
# ff, the tool
# ===================================================================

BUILTIN = (
    *(
        f"ff.plugins.{name}"
        for name in (
            "start",
            "basic",
            "modified",
            "untracked",
            "journal",
            "serve",
            "completion",
            "branches",
            "remotes",
            "inspect",
            "blame",
            "squash",
            "domains",
            "changes",
        )
    ),
    "ii.ff_plugin",  # ii's issues, built in until plugins are found (PLAN.md step 3)
)
"""ff's built-in plugin modules, in order."""


def completion_of(repo: Repo | None, cwd: Path, prefix: str, words: tuple[str, ...]) -> Completion:
    return Completion(repo, cwd, prefix, words)


FF = Tool(
    name="ff",
    description="Version control on conflict-free histories: merges never conflict.",
    run=run_command,
    builtin=BUILTIN,
    core=CORE,
    first=("init", "clone"),
    command_type=Command,
    find_place=find_repo,
    project_config=read_config,
    project_base=lambda repo: repo.root,
    completion_of=completion_of,
    errors=(RepoError, MissingObject),
    hidden=(DIR,),
)
"""ff on the host."""


def main(argv: list[str] | None = None, stdin: TextIO | None = None) -> int:
    """Runs one ff command and prints its result. Returns the exit status:
    0, 1 for an error, 2 for a command line that doesn't parse. `stdin`
    (sys.stdin by default) is where piped items come from."""
    return run_tool(FF, argv, stdin)


def run_captured(root: Path, argv: list[str]) -> tuple[int, str]:
    """Runs an ff command in `root`, returning its exit status and output.
    Nothing is piped in: stdin stays the caller's (serve reads it)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = main(["-C", str(root), *argv], stdin=io.StringIO())
        except SystemExit as exit:  # argparse errors and -h
            code = exit.code if isinstance(exit.code, int) else 1
    return code, out.getvalue()


if __name__ == "__main__":
    sys.exit(main())
