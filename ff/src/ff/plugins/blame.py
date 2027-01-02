"""`ff blame`: who wrote each line. A small read-only plugin."""

from __future__ import annotations

from ff import commands as cmd
from ff import completers as comp
from ff.blame import BlameLine
from ff.plugin import Command, Context, Result, format_time, short


def blame_of(b: BlameLine) -> dict:
    """A line as a result: the commit that has it, the one that wrote it
    (they differ when a squash carries it), who, when, and the text."""
    return {
        "commit": b.commit,
        "origin": b.origin.commit,
        "carried": b.origin.change != b.change,
        "author": b.origin.author,
        "time": b.origin.time,
        "number": b.number,
        "text": b.text,
    }


def blame_line(b: dict) -> str:
    """commit (author date number) text; a line a squash carries shows
    the squash commit and the original: `squash<-original`."""
    via = f"{short(b['commit'])}<-{short(b['origin'])}" if b["carried"] else short(b["commit"])
    when = format_time(b["time"])[:10]
    return f"{via:<18} ({b['author']:<10} {when} {b['number']:>4}) {b['text']}"


def run(ctx: Context) -> Result:
    return [blame_of(b) for b in cmd.blame_file(ctx.repo, ctx.path(ctx.args.path), ctx.args.rev)]


def options(p) -> None:
    p.add_argument("path")
    p.add_argument("rev", nargs="?", default="HEAD")


COMMANDS = [
    Command(
        "blame",
        "show who wrote each line of a file",
        run,
        options,
        human_lines=lambda lines: [blame_line(b) for b in lines],
        script_lines=lambda lines: [f"{b['origin']} {b['text']}" for b in lines],
        effect="reads",
        complete={"path": comp.tracked, "rev": comp.revisions},
    )
]
