"""Series of changes: show the last N, save them to a file, replay a file.

    cit changes -n 5             # the last 5 commits that change files
    cit export fix.json -n 3     # save the last 3 (and what they build on)
    cit -C ../other replay fix.json

A replay adds each saved commit to HEAD as a new commit, merged by union
like any cit merge, so it never conflicts; commits HEAD already has are
skipped. See series.py.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from pathlib import Path

from conflux.vcs import commands as cmd
from conflux.vcs import completers as comp
from conflux.vcs import series as ser
from conflux.vcs.objects import Commit, Id
from conflux.vcs.plugin import CliError, Command, Context, format_time, short
from conflux.vcs.repo import Repo

STDIO = "-"

# ===================================================================
# cit changes
# ===================================================================


def commit_diff(repo: Repo, oid: Id, commit: Commit) -> list[str]:
    """The diff from a commit's first parent to it."""
    parent = commit.parents[0] if commit.parents else None
    load = cmd.snapshot(repo, "index")[1]
    old, new = cmd.files_of(repo, parent), cmd.files_of(repo, oid)
    return list(cmd.diff_files(old, new, load, load))


def diff_stats(lines: Iterable[str]) -> dict[str, tuple[int, int]]:
    """Lines added and removed per path, from a diff."""
    stats: dict[str, list[int]] = {}
    path = ""
    for line in lines:
        if line.startswith("diff a/"):
            path = line.split(" b/", 1)[1]
            stats[path] = [0, 0]
        elif line.startswith(("+++ ", "--- ")):
            continue
        elif line.startswith("+"):
            stats[path][0] += 1
        elif line.startswith("-"):
            stats[path][1] += 1
    return {p: (a, r) for p, (a, r) in stats.items()}


def stat_lines(stats: dict[str, tuple[int, int]]) -> list[str]:
    width = max((len(f"+{a}") for a, _ in stats.values()), default=2)
    return [f"    {f'+{a}':>{width}} -{r:<4} {p}" for p, (a, r) in stats.items()]


def change_lines(repo: Repo, oid: Id, commit: Commit, patch: bool) -> list[str]:
    subject = commit.message.splitlines()[0] if commit.message else ""
    diff = commit_diff(repo, oid, commit)
    head = f"{short(oid)}  {format_time(commit.time)}  {commit.author:<10} {subject}"
    return [head, *stat_lines(diff_stats(diff)), *([*diff, ""] if patch else [])]


def run_changes(ctx: Context) -> None:
    a = ctx.args
    found = ser.last_commits(ctx.repo, a.rev, a.count)
    if not found:
        print("no changes")
    for oid, commit in reversed(found):  # newest first, like log
        print("\n".join(change_lines(ctx.repo, oid, commit, a.patch)))


def changes_options(p) -> None:
    p.add_argument("rev", nargs="?", default="HEAD")
    p.add_argument("-n", dest="count", type=int, default=10, help="how many (10)")
    p.add_argument("-p", "--patch", action="store_true", help="show each diff")


# ===================================================================
# cit export
# ===================================================================


def write_text(ctx: Context, target: str, text: str) -> str:
    """Writes to a file (relative to where cit runs) or "-" for stdout.
    Returns where it went."""
    if target == STDIO:
        sys.stdout.write(text)
        return "stdout"
    path = ctx.cwd / Path(target).expanduser()
    path.write_text(text)
    return str(target)


def run_export(ctx: Context) -> None:
    a = ctx.args
    series = ser.take(ctx.repo, a.rev, a.count)
    if not series.entries:
        raise CliError(f"no changes before {a.rev} to save")
    where = write_text(ctx, a.file, ser.dumps(series))
    builders = len(series.builders)
    note = f" (and {builders} they build on)" if builders else ""
    print(
        f"saved {len(series.entries)} commit(s){note} to {where}",
        file=sys.stderr if where == "stdout" else sys.stdout,
    )


def export_options(p) -> None:
    p.add_argument("file", help='where to save them ("-" for stdout)')
    p.add_argument("rev", nargs="?", default="HEAD")
    p.add_argument("-n", dest="count", type=int, default=1, help="how many (1)")


# ===================================================================
# cit replay
# ===================================================================


def read_series(ctx: Context, source: str) -> ser.Series:
    """Reads a series file, relative to where cit runs."""
    path = ctx.cwd / Path(source).expanduser()
    try:
        return ser.loads(path.read_text())
    except OSError as error:
        raise CliError(f"can't read {source}: {error.strerror or error}") from None
    except ValueError as error:
        raise CliError(f"{source}: {error}") from None


def replayed_line(r: ser.Replayed) -> str:
    was = f"{short(r.entry.commit)} {r.entry.subject}"
    if r.commit is None:
        return f"skipped: {was} (already here)"
    note = f" (+{r.builders} it builds on)" if r.builders else ""
    return f"replayed: {was} -> {short(r.commit)}{note}"


def run_replay(ctx: Context) -> None:
    if ctx.args.file == STDIO:
        raise CliError("replay reads a file, not stdin: undo may replay it again")
    done = ser.replay(ctx.repo, read_series(ctx, ctx.args.file))
    print("\n".join(map(replayed_line, done)))


COMMANDS = [
    Command(
        "changes",
        "show the last N commits that change files, with line counts",
        run_changes,
        changes_options,
        effect="reads",
        complete={"rev": comp.revisions},
    ),
    Command(
        "export",
        "save the last N commits' changes to a file, for cit replay",
        run_export,
        export_options,
        effect="reads",
        complete={"file": comp.paths, "rev": comp.revisions},
    ),
    Command(
        "replay",
        "add the commits in a cit export file to HEAD (never conflicts)",
        run_replay,
        lambda p: p.add_argument("file", help="a file from cit export"),
        complete={"file": comp.paths},
    ),
]
