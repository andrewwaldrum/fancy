"""`cit squash`: replace the commits after BASE with one. A plugin that
writes: undo puts the commits back, and replay squashes again."""

from __future__ import annotations

from conflux.vcs import commands as cmd
from conflux.vcs import completers as comp
from conflux.vcs.plugin import Command, Context, short
from conflux.vcs.repo import head_commit
from conflux.vcs.squash import STRATEGIES
from fancy_types.hashing import short_of


def run(ctx: Context) -> None:
    a = ctx.args
    old = head_commit(ctx.repo)
    result = cmd.squash(
        ctx.repo,
        a.base,
        author=ctx.author,
        time=ctx.time,
        strategy=a.strategy,
        message=a.message,
    )
    print(
        f"Squashed {result.squashed} changes ({a.strategy}): "
        f"{short(old)} -> {short(head_commit(ctx.repo))}, same instance "
        f"{short_of(result.commit.instance)}"
    )


def options(p) -> None:
    p.add_argument("base", help="the last commit to keep as it is")
    p.add_argument("-m", "--message")
    p.add_argument(
        "--strategy",
        choices=STRATEGIES,
        default="blame",
        help="blame: keep line identity and authors (default); diff: a fresh patch",
    )


COMMANDS = [
    Command(
        "squash",
        "replace the commits after BASE with one (same files)",
        run,
        options,
        complete={"base": comp.revisions},
    )
]
