"""Starting a repository: init and clone. Each starts the new repository's
journal with the command that made it."""

from __future__ import annotations

from ff import commands as cmd
from ff import journal as jr
from ff.cli import execute
from ff.plugin import Command, Context, Result
from ff.repo import ORDERS, init_repo

# region commands


def created_by(ctx: Context) -> jr.Record:
    return jr.Record("command", ctx.time, ctx.author, argv=ctx.args.argv)


def run_init(ctx: Context) -> Result:
    a = ctx.args
    repo = init_repo(ctx.cwd / (a.directory or "."), bare=a.bare, order=a.order)
    jr.start_journal(repo, created_by(ctx), execute)
    return {"dir": str(repo.dir), "bare": a.bare}


def init_lines(r: Result) -> list[str]:
    return [
        f"Initialized empty {'bare ' if r['bare'] else ''}ff repository in {r['dir']}"
    ]


def init_options(p) -> None:
    p.add_argument("directory", nargs="?")
    p.add_argument("--bare", action="store_true", help="no work tree (to push to)")
    p.add_argument(
        "--order", default="clock", choices=sorted(ORDERS), help="history order"
    )


def run_clone(ctx: Context) -> Result:
    source = (ctx.cwd / ctx.args.source).resolve()
    target = ctx.cwd / (ctx.args.directory or source.name)
    repo = cmd.clone(source, target, bare=ctx.args.bare)
    jr.start_journal(repo, created_by(ctx), execute)
    return {"source": str(source), "root": str(repo.root)}


def clone_options(p) -> None:
    p.add_argument("source")
    p.add_argument("directory", nargs="?")
    p.add_argument("--bare", action="store_true")


# endregion

COMMANDS = [
    Command(
        "init",
        "create an empty repository",
        run_init,
        init_options,
        human_lines=init_lines,
        script_lines=lambda r: [r["dir"]],
        needs_repo=False,
    ),
    Command(
        "clone",
        "copy a repository",
        run_clone,
        clone_options,
        human_lines=lambda r: [f"Cloned {r['source']} into {r['root']}"],
        script_lines=lambda r: [r["root"]],
        needs_repo=False,
    ),
]
