"""`ff stats`: commits and surviving lines per author. A read-only plugin.

Load it for one repository, or for all of yours:

    ff plugin add examples/plugins/stats.py
    ff plugin add examples/plugins/stats.py --user
"""

from collections import Counter

from fancy_data_store.history import log_order
from ff.blame import NotInRevision
from ff.plugin import Command, Context
from ff.repo import resolve

from ff import commands as cmd
from ff import completers


def lines_by_author(ctx: Context, tip: str) -> Counter:
    """Who wrote each line still in the files (binary files count once)."""
    found: Counter = Counter()
    for path in cmd.files_of(ctx.repo, tip):
        try:
            found.update(b.origin.author for b in cmd.blame_file(ctx.repo, path, tip))
        except NotInRevision:
            pass
    return found


def run(ctx: Context) -> list[dict]:
    """A row per author: commits, and lines still in the files."""
    tip = resolve(ctx.repo, ctx.args.rev)
    commits = Counter(c.author for _, c in log_order(ctx.repo.objects, tip))
    lines = lines_by_author(ctx, tip) if not ctx.args.commits_only else Counter()
    authors = sorted(set(commits) | set(lines), key=lambda a: -commits[a])
    return [{"author": a, "commits": commits[a], "lines": lines[a]} for a in authors]


def table(rows: list[dict]) -> list[str]:
    head = f"{'author':<16} {'commits':>8} {'lines':>8}"
    return [head, *(f"{r['author']:<16} {r['commits']:>8} {r['lines']:>8}" for r in rows)]


def options(p) -> None:
    p.add_argument("rev", nargs="?", default="HEAD")
    p.add_argument(
        "--commits-only", action="store_true", help="skip blaming every line"
    )


COMMANDS = [
    Command(
        "stats",
        "commits and surviving lines per author",
        run,
        options,
        human_lines=table,
        script_lines=lambda rows: [f"{r['author']} {r['commits']} {r['lines']}" for r in rows],
        effect="reads",
        complete={"rev": completers.revisions},
    )
]
