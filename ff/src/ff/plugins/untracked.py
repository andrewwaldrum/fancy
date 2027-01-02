"""`ff untracked`: the files in the work tree that aren't tracked (or
ignored), a path a line, relative to where you are, so they pipe:

    ff untracked | ff add
"""

from __future__ import annotations

from ff.plugin import Command, Context, Result
from ff.plugins.modified import paths_here
from ff.repo import status


def run(ctx: Context) -> Result:
    return {"untracked": paths_here(ctx, list(status(ctx.repo).untracked))}


COMMANDS = [
    Command(
        "untracked",
        "list the files not tracked, a path a line",
        run,
        human_lines=lambda r: r["untracked"],
        effect="reads",
    ),
]
