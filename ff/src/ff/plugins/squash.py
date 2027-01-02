"""`ff squash`: replace the commits after BASE with one. A plugin that
writes: undo puts the commits back, and replay squashes again."""

from __future__ import annotations

from fancy_types.hashing import short_of

from ff import commands as cmd
from ff import completers as comp
from ff.plugin import Command, Context, Result, short
from ff.repo import head_commit
from ff.squash import STRATEGIES


def run(ctx: Context) -> Result:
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
    return {
        "squashed": result.squashed,
        "strategy": a.strategy,
        "old": old,
        "new": head_commit(ctx.repo),
        "instance": result.commit.instance,
    }


def squash_lines(r: dict) -> list[str]:
    return [
        f"Squashed {r['squashed']} changes ({r['strategy']}): "
        f"{short(r['old'])} -> {short(r['new'])}, same instance {short_of(r['instance'])}"
    ]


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
        human_lines=squash_lines,
        script_lines=lambda r: [r["new"]],
        complete={"base": comp.revisions},
    )
]
