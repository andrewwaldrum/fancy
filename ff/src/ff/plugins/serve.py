"""`ff serve`: stay on, save each file change as a commit, sync, and take
commands (see ff.serve). It's journaled as started, then runs once the
lock is released; it reports as it goes, so it has no result."""

from __future__ import annotations

from dataclasses import replace

from ff import commands as cmd
from ff import serve as srv
from ff.cli import run_captured
from ff.plugin import Command, Context, Result
from ff.repo import Repo, read_config


def target(repo: Repo, options: srv.ServeOptions) -> srv.Target:
    return srv.Target(repo, options, lambda argv: run_captured(repo.root, argv))


def store_target(options: srv.ServeOptions):
    """Serving a store domain (like the issue tracker in .ii): saved like
    the project, and synced with every remote it has."""

    def make(repo: Repo) -> srv.Target:
        remotes = tuple(cmd.remotes(repo))
        return target(repo, replace(options, remotes=remotes))

    return make


def run_serve(ctx: Context) -> Result:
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
    return None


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


COMMANDS = [
    Command(
        "serve",
        "stay on: save each file change as a commit, sync, and take commands",
        run_serve,
        serve_options,
        effect="reads",
        journaling="before",
        complete={
            "sync": lambda c: (
                list(read_config(c.repo).get("remotes", {})) if c.repo else []
            )
        },
    ),
]
