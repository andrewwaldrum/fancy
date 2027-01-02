"""Everyday commands: add, rm, restore, status, commit, log, show, diff."""

from __future__ import annotations

from fancy_data_store.history import log_order
from fancy_data_store.objects import Commit, Id, load_commit, subject_of
from fancy_types.hashing import short_of

from ff import commands as cmd
from ff import completers as comp
from ff.plugin import CliError, Command, Context, Result, as_list, format_time, no_lines, short
from ff.repo import (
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


def commit_of(oid: Id, commit: Commit, names: list[str]) -> dict:
    """A commit as a result: what its lines are made from."""
    return {
        "commit": oid,
        "names": names,
        "parents": list(commit.parents),
        "instance": commit.instance,
        "author": commit.author,
        "time": commit.time,
        "message": commit.message,
    }


def commit_lines(c: dict) -> list[str]:
    deco = f" ({', '.join(c['names'])})" if c["names"] else ""
    lines = [f"commit {c['commit']}{deco}"]
    if len(c["parents"]) > 1:
        lines.append("Merge: " + " ".join(short(p) for p in c["parents"]))
    lines += [
        f"Instance: {short_of(c['instance'])}",
        f"Author: {c['author']}",
        f"Date:   {format_time(c['time'])}",
        "",
        *(f"    {line}" for line in c["message"].splitlines() or [""]),
    ]
    return lines


def oneline(c: dict) -> str:
    deco = f" ({', '.join(c['names'])})" if c["names"] else ""
    return f"{short(c['commit'])}{deco} {subject_of(c['message'])}"


def diff_paths(lines: list[str]) -> list[str]:
    """The paths a diff changes, in its order."""
    return [line.split(" b/", 1)[1] for line in lines if line.startswith("diff a/")]


# ===================================================================
# Files
# ===================================================================


def paths_option(p, help="files or folders (or piped in, one per line)"):
    p.add_argument("paths", nargs="*", help=help)


def given_paths(ctx: Context) -> list[str]:
    """The paths typed or piped in, in the repository.

    Raises:
        CliError: If there are none.
    """
    if not ctx.args.paths:
        raise CliError(f"{ctx.args.command}: no paths (give them, or pipe them in one per line)")
    return ctx.paths(ctx.args.paths)


def run_add(ctx: Context) -> Result:
    return {"added": cmd.add(ctx.repo, given_paths(ctx))}


def run_rm(ctx: Context) -> Result:
    return {"removed": cmd.remove(ctx.repo, given_paths(ctx), cached=ctx.args.cached)}


def rm_options(p) -> None:
    paths_option(p)
    p.add_argument("--cached", action="store_true", help="only unstage; keep the files")


def run_restore(ctx: Context) -> Result:
    return {"restored": cmd.restore(ctx.repo, given_paths(ctx), staged=ctx.args.staged)}


def restore_options(p) -> None:
    paths_option(p)
    p.add_argument("--staged", action="store_true", help="restore the index from HEAD")


STATUS_CODES = {"added": "A", "modified": "M", "deleted": "D"}
UNTRACKED_CODE = "?"


def short_status(st: dict) -> list[str]:
    lines = []
    for path in sorted(set(st["staged"]) | set(st["unstaged"])):
        x = STATUS_CODES.get(st["staged"].get(path, ""), " ")
        y = STATUS_CODES.get(st["unstaged"].get(path, ""), " ")
        lines.append(f"{x}{y} {path}")
    return lines + [f"?? {path}" for path in st["untracked"]]


def script_status(st: dict) -> list[str]:
    """A letter and a path per changed file: what's staged (A, M, D), else
    what isn't, and ? for untracked."""
    lines = []
    for path in sorted(set(st["staged"]) | set(st["unstaged"])):
        kind = st["staged"].get(path) or st["unstaged"][path]
        lines.append(f"{STATUS_CODES[kind]} {path}")
    return lines + [f"{UNTRACKED_CODE} {path}" for path in st["untracked"]]


def long_status(st: dict) -> list[str]:
    lines = [f"On branch {st['branch']}" if st["branch"] else f"HEAD detached at {short(st['head'])}"]
    if st["head"] is None:
        lines += ["", "No commits yet"]
    sections = [
        ("Changes to be committed:", st["staged"]),
        ("Changes not staged for commit:", st["unstaged"]),
        ("Untracked files:", {p: "" for p in st["untracked"]}),
    ]
    for title, changes in sections:
        if changes:
            lines += ["", title]
            lines += [f"  {kind + ':':<10}{path}" if kind else f"  {path}" for path, kind in changes.items()]
    if st["clean"]:
        tail = ", working tree clean" if not st["untracked"] else ""
        lines += ["", f"nothing to commit{tail}"]
    return lines


def run_status(ctx: Context) -> Result:
    st = status(ctx.repo)
    return {
        "branch": st.branch,
        "head": st.head,
        "staged": dict(st.staged),
        "unstaged": dict(st.unstaged),
        "untracked": list(st.untracked),
        "clean": st.clean,
        "short": ctx.args.short,
    }


def status_lines(st: dict) -> list[str]:
    return short_status(st) if st["short"] else long_status(st)


def with_issues(message: str, issues: list[str]) -> str:
    """The message with an `Issue: ID` line per issue it works on."""
    lines = "\n".join(f"Issue: {i}" for i in issues)
    return f"{message.rstrip()}\n\n{lines}" if issues else message


def run_commit(ctx: Context) -> Result:
    a = ctx.args
    message = with_issues(a.message, as_list(a.issue))
    oid = cmd.commit(ctx.repo, message, author=ctx.author, time=ctx.time, all_tracked=a.all)
    return {"branch": current_branch(ctx.repo), "commit": oid, "subject": subject_of(message)}


def commit_result_lines(r: dict) -> list[str]:
    return [f"[{r['branch'] or 'detached HEAD'} {short(r['commit'])}] {r['subject']}"]


def commit_options(p) -> None:
    p.add_argument("-m", "--message", required=True)
    p.add_argument("-a", "--all", action="store_true", help="stage tracked changes first")
    p.add_argument("-i", "--issue", action="append", help="an issue it works on (repeatable)")


# ===================================================================
# History
# ===================================================================


def run_log(ctx: Context) -> Result:
    repo, a = ctx.repo, ctx.args
    names = decorations(repo)
    entries = log_order(repo.objects, resolve(repo, a.rev))[: a.max_count]
    return {
        "commits": [commit_of(oid, c, names.get(oid, [])) for oid, c in entries],
        "oneline": a.oneline,
    }


def log_lines(r: dict) -> list[str]:
    if r["oneline"]:
        return [oneline(c) for c in r["commits"]]
    blocks = ["\n".join(commit_lines(c)) for c in r["commits"]]
    return "\n\n".join(blocks).splitlines() if blocks else []


def log_options(p) -> None:
    p.add_argument("rev", nargs="?", default="HEAD")
    p.add_argument("--oneline", action="store_true")
    p.add_argument("-n", "--max-count", type=int, default=None)


def rev_option(p) -> None:
    p.add_argument("rev", nargs="?", default="HEAD")


def run_show(ctx: Context) -> Result:
    repo = ctx.repo
    oid = resolve(repo, ctx.args.rev)
    commit = load_commit(repo.objects, oid)
    parent = commit.parents[0] if commit.parents else None
    load = cmd.snapshot(repo, "index")[1]
    diff = list(cmd.diff_files(cmd.files_of(repo, parent), cmd.files_of(repo, oid), load, load))
    return {
        **commit_of(oid, commit, decorations(repo).get(oid, [])),
        "changes": len(commit.changes),
        "diff": diff,
    }


def show_lines(r: dict) -> list[str]:
    changes = f"Changes: {r['changes']} new" + (" (merge)" if not r["changes"] else "")
    return [*commit_lines(r), "", changes, *(["", *r["diff"]] if r["diff"] else [])]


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


def run_diff(ctx: Context) -> Result:
    repo = ctx.repo
    old_src, new_src = diff_sources(repo, ctx.args.revs, ctx.args.staged)
    old, load_old = cmd.snapshot(repo, old_src) if old_src else ({}, None)
    new, load_new = cmd.snapshot(repo, new_src)
    if new_src == "work" and old_src == "index":
        new = {p: b for p, b in new.items() if p in old}  # tracked files only
    return {"old": old_src, "new": new_src, "diff": list(cmd.diff_files(old, new, load_old, load_new))}


def diff_options(p) -> None:
    p.add_argument("revs", nargs="*")
    p.add_argument("--staged", "--cached", action="store_true", help="index vs HEAD")


REV = {"rev": comp.revisions}

COMMANDS = [
    Command(
        "add",
        "stage files",
        run_add,
        paths_option,
        human_lines=no_lines,
        script_lines=lambda r: r["added"],
        piped="paths",
        complete={"paths": comp.paths},
    ),
    Command(
        "rm",
        "remove tracked files",
        run_rm,
        rm_options,
        human_lines=lambda r: [f"rm '{path}'" for path in r["removed"]],
        script_lines=lambda r: r["removed"],
        piped="paths",
        complete={"paths": comp.tracked},
    ),
    Command(
        "restore",
        "restore files from the index (or HEAD)",
        run_restore,
        restore_options,
        human_lines=no_lines,
        script_lines=lambda r: r["restored"],
        piped="paths",
        complete={"paths": comp.tracked},
    ),
    Command(
        "status",
        "show what changed",
        run_status,
        lambda p: p.add_argument("-s", "--short", action="store_true"),
        human_lines=status_lines,
        script_lines=script_status,
        effect="reads",
    ),
    Command(
        "commit",
        "record the staged files",
        run_commit,
        commit_options,
        human_lines=commit_result_lines,
        script_lines=lambda r: [r["commit"]],
        complete={"issue": comp.active_issues},
    ),
    Command(
        "log",
        "show history",
        run_log,
        log_options,
        human_lines=log_lines,
        script_lines=lambda r: [c["commit"] for c in r["commits"]],
        effect="reads",
        complete=REV,
    ),
    Command(
        "show",
        "show a commit and its diff",
        run_show,
        rev_option,
        human_lines=show_lines,
        script_lines=lambda r: diff_paths(r["diff"]),
        effect="reads",
        complete=REV,
    ),
    Command(
        "diff",
        "show differences",
        run_diff,
        diff_options,
        human_lines=lambda r: r["diff"],
        script_lines=lambda r: diff_paths(r["diff"]),
        effect="reads",
        complete={"revs": comp.revisions},
    ),
]
