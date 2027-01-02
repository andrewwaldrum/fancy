"""Series of changes: show the last N, save them to a file, replay a file.

    ff changes -n 5             # the last 5 commits that change files
    ff export fix.json -n 3     # save the last 3 (and what they build on)
    ff -C ../other replay fix.json

A replay adds each saved commit to HEAD as a new commit, merged by union
like any ff merge, so it never conflicts; commits HEAD already has are
skipped. See series.py.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from pathlib import Path

from fancy_data_store.objects import Commit, Id

from ff import commands as cmd
from ff import completers as comp
from ff import series as ser
from ff.plugin import CliError, Command, Context, Result, format_time, short
from ff.repo import Repo

STDIO = "-"

# ===================================================================
# ff changes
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


def stat_lines(stats: dict[str, list[int]]) -> list[str]:
    width = max((len(f"+{a}") for a, _ in stats.values()), default=2)
    return [f"    {f'+{a}':>{width}} -{r:<4} {p}" for p, (a, r) in stats.items()]


def change_of(repo: Repo, oid: Id, commit: Commit, patch: bool) -> dict:
    """A commit's change as a result: who, when, lines added and removed
    per path, and its diff when asked for."""
    diff = commit_diff(repo, oid, commit)
    return {
        "commit": oid,
        "time": commit.time,
        "author": commit.author,
        "subject": commit.subject,
        "stats": {path: list(counts) for path, counts in diff_stats(diff).items()},
        "diff": diff if patch else None,
    }


def change_lines(c: dict) -> list[str]:
    head = f"{short(c['commit'])}  {format_time(c['time'])}  {c['author']:<10} {c['subject']}"
    return [head, *stat_lines(c["stats"]), *([*c["diff"], ""] if c["diff"] is not None else [])]


def run_changes(ctx: Context) -> Result:
    a = ctx.args
    found = ser.last_commits(ctx.repo, a.rev, a.count)
    return [change_of(ctx.repo, oid, c, a.patch) for oid, c in reversed(found)]  # newest first, like log


def changes_lines(changes: list) -> list[str]:
    return [line for c in changes for line in change_lines(c)] if changes else ["no changes"]


def changes_options(p) -> None:
    p.add_argument("rev", nargs="?", default="HEAD")
    p.add_argument("-n", dest="count", type=int, default=10, help="how many (10)")
    p.add_argument("-p", "--patch", action="store_true", help="show each diff")


# ===================================================================
# ff export
# ===================================================================


def run_export(ctx: Context) -> Result:
    """Saves the series to a file (relative to where ff runs), or returns
    it to be shown for "-"."""
    a = ctx.args
    series = ser.take(ctx.repo, a.rev, a.count)
    if not series.entries:
        raise CliError(f"no changes before {a.rev} to save")
    text = ser.dumps(series)
    saved = {"commits": len(series.entries), "builders": len(series.builders)}
    if a.file == STDIO:
        print(saved_line({**saved, "file": "stdout"}), file=sys.stderr)
        return {**saved, "file": STDIO, "series": text}
    (ctx.cwd / Path(a.file).expanduser()).write_text(text)
    return {**saved, "file": a.file, "series": None}


def saved_line(r: dict) -> str:
    note = f" (and {r['builders']} they build on)" if r["builders"] else ""
    return f"saved {r['commits']} commit(s){note} to {r['file']}"


def export_lines(r: dict) -> list[str]:
    """The series itself for "-"; else where it went."""
    return r["series"].splitlines() if r["series"] is not None else [saved_line(r)]


def export_options(p) -> None:
    p.add_argument("file", help='where to save them ("-" for stdout)')
    p.add_argument("rev", nargs="?", default="HEAD")
    p.add_argument("-n", dest="count", type=int, default=1, help="how many (1)")


# ===================================================================
# ff replay
# ===================================================================


def read_series(ctx: Context, source: str) -> ser.Series:
    """Reads a series file, relative to where ff runs."""
    path = ctx.cwd / Path(source).expanduser()
    try:
        return ser.loads(path.read_text())
    except OSError as error:
        raise CliError(f"can't read {source}: {error.strerror or error}") from None
    except ValueError as error:
        raise CliError(f"{source}: {error}") from None


def replayed_of(r: ser.Replayed) -> dict:
    return {"was": r.entry.commit, "subject": r.entry.subject, "commit": r.commit, "builders": r.builders}


def replayed_line(r: dict) -> str:
    was = f"{short(r['was'])} {r['subject']}"
    if r["commit"] is None:
        return f"skipped: {was} (already here)"
    note = f" (+{r['builders']} it builds on)" if r["builders"] else ""
    return f"replayed: {was} -> {short(r['commit'])}{note}"


def run_replay(ctx: Context) -> Result:
    if ctx.args.file == STDIO:
        raise CliError("replay reads a file, not stdin: undo may replay it again")
    return [replayed_of(r) for r in ser.replay(ctx.repo, read_series(ctx, ctx.args.file))]


COMMANDS = [
    Command(
        "changes",
        "show the last N commits that change files, with line counts",
        run_changes,
        changes_options,
        human_lines=changes_lines,
        script_lines=lambda changes: [c["commit"] for c in changes],
        effect="reads",
        complete={"rev": comp.revisions},
    ),
    Command(
        "export",
        "save the last N commits' changes to a file, for ff replay",
        run_export,
        export_options,
        human_lines=export_lines,
        script_lines=lambda r: export_lines(r) if r["series"] is not None else [r["file"]],
        effect="reads",
        complete={"file": comp.paths, "rev": comp.revisions},
    ),
    Command(
        "replay",
        "add the commits in an ff export file to HEAD (never conflicts)",
        run_replay,
        lambda p: p.add_argument("file", help="a file from ff export"),
        human_lines=lambda done: [replayed_line(r) for r in done],
        script_lines=lambda done: [r["commit"] for r in done if r["commit"]],
        complete={"file": comp.paths},
    ),
]
