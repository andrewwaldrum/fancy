"""Everyday commands: add, rm, restore, status, commit, log, show, diff."""

from __future__ import annotations

from conflux.vcs import commands as cmd
from conflux.vcs import completers as comp
from conflux.vcs.history import log_order
from conflux.vcs.objects import Commit, Id, load_commit
from conflux.vcs.plugin import CliError, Command, Context, as_list, format_time, short
from conflux.vcs.repo import (
    Repo,
    current_branch,
    head_commit,
    list_refs,
    resolve,
    status,
)

# ===================================================================
# Showing commits
# ===================================================================


def decorations(repo: Repo) -> dict[Id, list[str]]:
    """Names to show next to commits in logs: HEAD, branches, tags."""
    names: dict[Id, list[str]] = {}
    branch, head = current_branch(repo), head_commit(repo)
    for name, oid in list_refs(repo, "refs/heads").items():
        label = f"HEAD -> {name}" if name == branch else name
        names.setdefault(oid, []).append(label)
    if branch is None and head:
        names.setdefault(head, []).insert(0, "HEAD")
    for name, oid in list_refs(repo, "refs/remotes").items():
        names.setdefault(oid, []).append(name)
    for name, oid in list_refs(repo, "refs/tags").items():
        names.setdefault(oid, []).append(f"tag: {name}")
    return names


def commit_lines(oid: Id, commit: Commit, names: list[str]) -> list[str]:
    deco = f" ({', '.join(names)})" if names else ""
    lines = [f"commit {oid}{deco}"]
    if len(commit.parents) > 1:
        lines.append("Merge: " + " ".join(short(p) for p in commit.parents))
    lines += [
        f"Instance: {commit.instance[:12]}",
        f"Author: {commit.author}",
        f"Date:   {format_time(commit.time)}",
        "",
        *(f"    {line}" for line in commit.message.splitlines() or [""]),
    ]
    return lines


def oneline(oid: Id, commit: Commit, names: list[str]) -> str:
    deco = f" ({', '.join(names)})" if names else ""
    subject = commit.message.splitlines()[0] if commit.message else ""
    return f"{short(oid)}{deco} {subject}"


# ===================================================================
# Files
# ===================================================================


def paths_option(p, help="files or folders"):
    p.add_argument("paths", nargs="+", help=help)


def run_add(ctx: Context) -> None:
    cmd.add(ctx.repo, ctx.paths(ctx.args.paths))


def run_rm(ctx: Context) -> None:
    for path in cmd.remove(ctx.repo, ctx.paths(ctx.args.paths), cached=ctx.args.cached):
        print(f"rm '{path}'")


def rm_options(p) -> None:
    paths_option(p)
    p.add_argument("--cached", action="store_true", help="only unstage; keep the files")


def run_restore(ctx: Context) -> None:
    cmd.restore(ctx.repo, ctx.paths(ctx.args.paths), staged=ctx.args.staged)


def restore_options(p) -> None:
    paths_option(p)
    p.add_argument("--staged", action="store_true", help="restore the index from HEAD")


STATUS_CODES = {"added": "A", "modified": "M", "deleted": "D"}


def short_status(st) -> list[str]:
    lines = []
    for path in sorted(set(st.staged) | set(st.unstaged)):
        x = STATUS_CODES.get(st.staged.get(path, ""), " ")
        y = STATUS_CODES.get(st.unstaged.get(path, ""), " ")
        lines.append(f"{x}{y} {path}")
    return lines + [f"?? {path}" for path in st.untracked]


def long_status(st) -> list[str]:
    lines = [
        f"On branch {st.branch}" if st.branch else f"HEAD detached at {short(st.head)}"
    ]
    if st.head is None:
        lines += ["", "No commits yet"]
    sections = [
        ("Changes to be committed:", st.staged),
        ("Changes not staged for commit:", st.unstaged),
        ("Untracked files:", {p: "" for p in st.untracked}),
    ]
    for title, changes in sections:
        if changes:
            lines += ["", title]
            lines += [
                f"  {kind + ':':<10}{path}" if kind else f"  {path}"
                for path, kind in changes.items()
            ]
    if st.clean:
        tail = ", working tree clean" if not st.untracked else ""
        lines += ["", f"nothing to commit{tail}"]
    return lines


def run_status(ctx: Context) -> None:
    st = status(ctx.repo)
    lines = short_status(st) if ctx.args.short else long_status(st)
    if lines:
        print("\n".join(lines))


def with_issues(repo: Repo, message: str, issues: list[str]) -> str:
    """The message with an `Issue: ID` line per issue (prefixes are
    expanded when the project has a tracker)."""
    if not issues:
        return message
    from conflux.vcs import tracker  # only when asked: commit stays light

    trailer = tracker.issue_trailer(tracker.resolve_ids(repo, issues))
    return f"{message.rstrip()}\n\n{trailer}"


def run_commit(ctx: Context) -> None:
    a = ctx.args
    message = with_issues(ctx.repo, a.message, as_list(a.issue))
    oid = cmd.commit(
        ctx.repo, message, author=ctx.author, time=ctx.time, all_tracked=a.all
    )
    where = current_branch(ctx.repo) or "detached HEAD"
    subject = message.splitlines()[0] if message else ""
    print(f"[{where} {short(oid)}] {subject}")


def commit_options(p) -> None:
    p.add_argument("-m", "--message", required=True)
    p.add_argument(
        "-a", "--all", action="store_true", help="stage tracked changes first"
    )
    p.add_argument(
        "-i", "--issue", action="append", help="an issue it works on (repeatable)"
    )


# ===================================================================
# History
# ===================================================================


def run_log(ctx: Context) -> None:
    repo, a = ctx.repo, ctx.args
    names = decorations(repo)
    entries = log_order(repo.objects, resolve(repo, a.rev))[: a.max_count]
    if a.oneline:
        lines = [oneline(oid, c, names.get(oid, [])) for oid, c in entries]
    else:
        blocks = [
            "\n".join(commit_lines(oid, c, names.get(oid, []))) for oid, c in entries
        ]
        lines = ["\n\n".join(blocks)] if blocks else []
    if lines:
        print("\n".join(lines))


def log_options(p) -> None:
    p.add_argument("rev", nargs="?", default="HEAD")
    p.add_argument("--oneline", action="store_true")
    p.add_argument("-n", "--max-count", type=int, default=None)


def rev_option(p) -> None:
    p.add_argument("rev", nargs="?", default="HEAD")


def run_show(ctx: Context) -> None:
    repo = ctx.repo
    oid = resolve(repo, ctx.args.rev)
    commit = load_commit(repo.objects, oid)
    print("\n".join(commit_lines(oid, commit, decorations(repo).get(oid, []))))
    print(
        f"\nChanges: {len(commit.changes)} new"
        + (" (merge)" if not commit.changes else "")
    )
    parent = commit.parents[0] if commit.parents else None
    load = cmd.snapshot(repo, "index")[1]
    lines = list(
        cmd.diff_files(cmd.files_of(repo, parent), cmd.files_of(repo, oid), load, load)
    )
    if lines:
        print()
        print("\n".join(lines))


def diff_sources(repo: Repo, revs: list[str], staged: bool):
    """What a diff compares: (old source or None, new source)."""
    if len(revs) > 2:
        raise CliError("diff takes at most two revisions")
    if len(revs) == 2:
        return revs[0], revs[1]
    if len(revs) == 1:
        return revs[0], ("index" if staged else "work")
    if staged:
        return ("HEAD" if head_commit(repo) else None), "index"
    return "index", "work"


def run_diff(ctx: Context) -> None:
    repo = ctx.repo
    old_src, new_src = diff_sources(repo, ctx.args.revs, ctx.args.staged)
    old, load_old = cmd.snapshot(repo, old_src) if old_src else ({}, None)
    new, load_new = cmd.snapshot(repo, new_src)
    if new_src == "work" and old_src == "index":
        new = {p: b for p, b in new.items() if p in old}  # tracked files only
    for line in cmd.diff_files(old, new, load_old, load_new):
        print(line)


def diff_options(p) -> None:
    p.add_argument("revs", nargs="*")
    p.add_argument("--staged", "--cached", action="store_true", help="index vs HEAD")


REV = {"rev": comp.revisions}

COMMANDS = [
    Command(
        "add", "stage files", run_add, paths_option, complete={"paths": comp.paths}
    ),
    Command(
        "rm",
        "remove tracked files",
        run_rm,
        rm_options,
        complete={"paths": comp.tracked},
    ),
    Command(
        "restore",
        "restore files from the index (or HEAD)",
        run_restore,
        restore_options,
        complete={"paths": comp.tracked},
    ),
    Command(
        "status",
        "show what changed",
        run_status,
        lambda p: p.add_argument("-s", "--short", action="store_true"),
        effect="reads",
    ),
    Command(
        "commit",
        "record the staged files",
        run_commit,
        commit_options,
        complete={"issue": comp.active_issues},
    ),
    Command("log", "show history", run_log, log_options, effect="reads", complete=REV),
    Command(
        "show",
        "show a commit and its diff",
        run_show,
        rev_option,
        effect="reads",
        complete=REV,
    ),
    Command(
        "diff",
        "show differences",
        run_diff,
        diff_options,
        effect="reads",
        complete={"revs": comp.revisions},
    ),
]
