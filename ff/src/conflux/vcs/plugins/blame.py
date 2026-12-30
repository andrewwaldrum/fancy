"""`cit blame`: who wrote each line. A small read-only plugin."""

from __future__ import annotations

from conflux.vcs import commands as cmd
from conflux.vcs import completers as comp
from conflux.vcs.blame import BlameLine
from conflux.vcs.plugin import Command, Context, format_time, short


def blame_line(b: BlameLine) -> str:
    """commit (author date number) text; a line a squash carries shows
    the squash commit and the original: `squash<-original`."""
    carried = b.origin.change != b.change
    via = f"{short(b.commit)}<-{short(b.origin.commit)}" if carried else short(b.commit)
    when = format_time(b.origin.time)[:10]
    return f"{via:<18} ({b.origin.author:<10} {when} {b.number:>4}) {b.text}"


def run(ctx: Context) -> None:
    for b in cmd.blame_file(ctx.repo, ctx.path(ctx.args.path), ctx.args.rev):
        print(blame_line(b))


def options(p) -> None:
    p.add_argument("path")
    p.add_argument("rev", nargs="?", default="HEAD")


COMMANDS = [
    Command(
        "blame",
        "show who wrote each line of a file",
        run,
        options,
        effect="reads",
        complete={"path": comp.tracked, "rev": comp.revisions},
    )
]
