"""`ff modified`: the tracked files changed in the work tree and not yet
staged, a path a line, relative to where you are, so they pipe:

    ff modified | ff add
"""

from __future__ import annotations

import os

from ff.plugin import Command, Context, Result
from ff.repo import status


def paths_here(ctx: Context, paths: list[str]) -> list[str]:
    """Repository paths as seen from where ff runs, as `ff add` reads them."""
    return [os.path.relpath(ctx.repo.root / path, ctx.cwd) for path in sorted(paths)]


def run(ctx: Context) -> Result:
    st = status(ctx.repo)
    changed = [path for path, kind in st.unstaged.items() if kind == "modified"]
    return {"modified": paths_here(ctx, changed)}


COMMANDS = [
    Command(
        "modified",
        "list the tracked files changed and not staged, a path a line",
        run,
        human_lines=lambda r: r["modified"],
        effect="reads",
    ),
]
