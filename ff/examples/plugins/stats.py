"""`cit stats`: commits and surviving lines per author. A read-only plugin.

Load it for one repository, or for all of yours:

    cit plugin add examples/plugins/stats.py
    cit plugin add examples/plugins/stats.py --user
"""

from collections import Counter

from conflux.vcs import commands as cmd
from conflux.vcs import completers
from conflux.vcs.blame import NotInRevision
from conflux.vcs.plugin import Command, Context
from conflux.vcs.repo import resolve
from fancy_data_store.history import log_order


def lines_by_author(ctx: Context, tip: str) -> Counter:
    """Who wrote each line still in the files (binary files count once)."""
    found: Counter = Counter()
    for path in cmd.files_of(ctx.repo, tip):
        try:
            found.update(b.origin.author for b in cmd.blame_file(ctx.repo, path, tip))
        except NotInRevision:
            pass
    return found


def run(ctx: Context) -> None:
    tip = resolve(ctx.repo, ctx.args.rev)
    commits = Counter(c.author for _, c in log_order(ctx.repo.objects, tip))
    lines = lines_by_author(ctx, tip) if not ctx.args.commits_only else Counter()
    print(f"{'author':<16} {'commits':>8} {'lines':>8}")
    for author in sorted(set(commits) | set(lines), key=lambda a: -commits[a]):
        print(f"{author:<16} {commits[author]:>8} {lines[author]:>8}")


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
        effect="reads",
        complete={"rev": completers.revisions},
    )
]
