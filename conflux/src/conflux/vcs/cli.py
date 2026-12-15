"""The `cc` command line: git's basic commands, with conflict-free merges.

Run `cc -h` for the commands, or `cc <command> -h` for one. `-C DIR` runs
as if started in DIR. The author and time of new commits come from the
CC_AUTHOR and CC_TIME environment variables when set.

Every command run in a repository is recorded in its journal (see
journal.py): `cc journal` lists them, and `cc undo [N]` undoes one.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import io
import json
import os
import sys
import time
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path

from . import commands as cmd
from . import domains as dom
from . import journal as jr
from . import serve as srv
from .files import touched
from .history import log_order
from .objects import Commit, Id, MissingObject, find_prefix, load_commit, read_object
from .repo import (
    ORDERS,
    locked,
    Repo,
    RepoError,
    current_branch,
    head_commit,
    init_repo,
    list_refs,
    open_repo,
    read_config,
    resolve,
    status,
)

SHORT = 8


class CliError(Exception):
    pass


# ===================================================================
# Helpers
# ===================================================================


def short(oid: Id | None) -> str:
    return oid[:SHORT] if oid else "(none)"


def author_of(repo: Repo | None) -> str:
    return (
        os.environ.get("CC_AUTHOR")
        or (read_config(repo).get("user") if repo else None)
        or getpass.getuser()
    )


def now() -> int:
    return int(os.environ.get("CC_TIME") or time.time())


def repo_path(repo: Repo, cwd: Path, spec: str) -> str:
    """Turns a path relative to `cwd` into a path in the repository."""
    full = (cwd / spec).resolve()
    try:
        rel = full.relative_to(repo.root)
    except ValueError:
        raise CliError(f"{spec!r} is outside the repository") from None
    return "" if rel == Path(".") else rel.as_posix()


def repo_paths(repo: Repo, cwd: Path, specs: Iterable[str]) -> list[str]:
    return [repo_path(repo, cwd, s) for s in specs]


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


def format_time(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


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
# Commands
# ===================================================================


def created_by(args) -> jr.Record:
    return jr.Record("command", args.time, args.author, argv=args.argv)


def do_init(args, cwd: Path) -> None:
    target = cwd / (args.directory or ".")
    repo = init_repo(target, bare=args.bare, order=args.order)
    jr.start_journal(repo, created_by(args), execute)
    kind = "bare " if args.bare else ""
    print(f"Initialized empty {kind}cc repository in {repo.dir}")


def do_clone(args, cwd: Path) -> None:
    source = (cwd / args.source).resolve()
    target = cwd / (args.directory or source.name)
    repo = cmd.clone(source, target, bare=args.bare)
    jr.start_journal(repo, created_by(args), execute)
    print(f"Cloned {source} into {repo.root}")


def do_add(args, repo: Repo, cwd: Path) -> None:
    cmd.add(repo, repo_paths(repo, cwd, args.paths))


def do_rm(args, repo: Repo, cwd: Path) -> None:
    for path in cmd.remove(repo, repo_paths(repo, cwd, args.paths), cached=args.cached):
        print(f"rm '{path}'")


def do_restore(args, repo: Repo, cwd: Path) -> None:
    cmd.restore(repo, repo_paths(repo, cwd, args.paths), staged=args.staged)


STATUS_CODES = {"added": "A", "modified": "M", "deleted": "D"}


def do_status(args, repo: Repo, cwd: Path) -> None:
    st = status(repo)
    if args.short:
        for path in sorted(set(st.staged) | set(st.unstaged)):
            x = STATUS_CODES.get(st.staged.get(path, ""), " ")
            y = STATUS_CODES.get(st.unstaged.get(path, ""), " ")
            print(f"{x}{y} {path}")
        for path in st.untracked:
            print(f"?? {path}")
        return
    print(
        f"On branch {st.branch}" if st.branch else f"HEAD detached at {short(st.head)}"
    )
    if st.head is None:
        print("\nNo commits yet")
    sections = [
        ("Changes to be committed:", st.staged),
        ("Changes not staged for commit:", st.unstaged),
    ]
    for title, changes in sections:
        if changes:
            print(f"\n{title}")
            for path, kind in changes.items():
                print(f"  {kind + ':':<10}{path}")
    if st.untracked:
        print("\nUntracked files:")
        for path in st.untracked:
            print(f"  {path}")
    if st.clean:
        tail = "nothing to commit" + (
            ", working tree clean" if not st.untracked else ""
        )
        print(f"\n{tail}")


def do_commit(args, repo: Repo, cwd: Path) -> None:
    oid = cmd.commit(
        repo, args.message, author=args.author, time=args.time, all_tracked=args.all
    )
    where = current_branch(repo) or "detached HEAD"
    subject = args.message.splitlines()[0] if args.message else ""
    print(f"[{where} {short(oid)}] {subject}")


def do_log(args, repo: Repo, cwd: Path) -> None:
    tip = resolve(repo, args.rev)
    names = decorations(repo)
    entries = log_order(repo.objects, tip)[: args.max_count]
    for n, (oid, commit) in enumerate(entries):
        if args.oneline:
            print(oneline(oid, commit, names.get(oid, [])))
        else:
            if n:
                print()
            print("\n".join(commit_lines(oid, commit, names.get(oid, []))))


def do_show(args, repo: Repo, cwd: Path) -> None:
    oid = resolve(repo, args.rev)
    commit = load_commit(repo.objects, oid)
    print("\n".join(commit_lines(oid, commit, decorations(repo).get(oid, []))))
    print(
        f"\nChanges: {len(commit.changes)} new"
        + (" (merge)" if not commit.changes else "")
    )
    parent = commit.parents[0] if commit.parents else None
    old = cmd.files_of(repo, parent)
    new = cmd.files_of(repo, oid)
    load = cmd.snapshot(repo, "index")[1]
    lines = list(cmd.diff_files(old, new, load, load))
    if lines:
        print()
        print("\n".join(lines))


def do_diff(args, repo: Repo, cwd: Path) -> None:
    revs = args.revs
    if len(revs) > 2:
        raise CliError("diff takes at most two revisions")
    if len(revs) == 2:
        old_src, new_src = revs
    elif len(revs) == 1:
        old_src, new_src = revs[0], ("index" if args.staged else "work")
    elif args.staged:
        old_src, new_src = ("HEAD" if head_commit(repo) else None), "index"
    else:
        old_src, new_src = "index", "work"
    old, load_old = cmd.snapshot(repo, old_src) if old_src else ({}, None)
    new, load_new = cmd.snapshot(repo, new_src)
    if new_src == "work" and old_src == "index":
        new = {p: b for p, b in new.items() if p in old}  # tracked files only
    for line in cmd.diff_files(old, new, load_old, load_new):
        print(line)


def do_branch(args, repo: Repo, cwd: Path) -> None:
    if args.delete or args.force_delete:
        name = args.delete or args.force_delete
        oid = cmd.delete_branch(repo, name, force=bool(args.force_delete))
        print(f"Deleted branch {name} (was {short(oid)})")
    elif args.name:
        cmd.create_branch(repo, args.name, args.start or "HEAD")
    else:
        current = current_branch(repo)
        for name in cmd.branches(repo):
            print(f"{'*' if name == current else ' '} {name}")


def do_checkout(args, repo: Repo, cwd: Path) -> None:
    if args.target is None and args.branch is None:
        raise CliError("checkout needs a branch or revision")
    oid = cmd.checkout(repo, args.target or "HEAD", new_branch=args.branch)
    branch = current_branch(repo)
    if branch:
        new = " a new" if args.branch else ""
        print(f"Switched to{new} branch '{branch}'")
    else:
        print(f"HEAD is now at {short(oid)}")


def do_merge(args, repo: Repo, cwd: Path) -> None:
    result = cmd.merge(
        repo,
        args.rev,
        author=args.author,
        time=args.time,
        message=args.message,
        ff_only=args.ff_only,
        no_ff=args.no_ff,
    )
    report_merge(result)


def report_merge(result: cmd.MergeResult) -> None:
    if result.kind == "up-to-date":
        print("Already up to date.")
    elif result.kind == "fast-forward":
        print(f"Fast-forward to {short(result.commit)}")
    else:
        print(f"Merged without conflicts: {short(result.commit)}")
        if result.overlaps:
            print("Combined concurrent edits in:")
            for path in result.overlaps:
                print(f"  {path}")


def do_tag(args, repo: Repo, cwd: Path) -> None:
    if args.delete:
        oid = cmd.delete_tag(repo, args.delete)
        print(f"Deleted tag '{args.delete}' (was {short(oid)})")
    elif args.name:
        cmd.create_tag(repo, args.name, args.rev or "HEAD", force=args.force)
    else:
        for name in cmd.tags(repo):
            print(name)


def do_remote(args, repo: Repo, cwd: Path) -> None:
    if args.action == "add":
        location = (cwd / args.location).resolve()
        cmd.add_remote(repo, args.name, str(location))
    elif args.action == "remove":
        cmd.remove_remote(repo, args.name)
    else:
        for name, location in cmd.remotes(repo).items():
            print(f"{name}\t{location}" if args.verbose else name)


def do_fetch(args, repo: Repo, cwd: Path) -> None:
    for branch, (old, new) in cmd.fetch(repo, args.remote).items():
        print(f"  {short(old)}..{short(new)}  {args.remote}/{branch}")


def do_pull(args, repo: Repo, cwd: Path) -> None:
    report_merge(
        cmd.pull(
            repo, args.remote, author=args.author, time=args.time, ff_only=args.ff_only
        )
    )


def do_push(args, repo: Repo, cwd: Path) -> None:
    update = cmd.push(repo, args.remote, args.branch)
    if update is None:
        print("Everything up to date")
    else:
        old, new = update
        branch = args.branch or current_branch(repo)
        print(f"  {short(old)}..{short(new)}  {branch} -> {args.remote}/{branch}")


def sync_line(name: str, result: cmd.SyncResult) -> str:
    pushed = ", pushed" if result.pushed else ""
    return f"{name}: {result.kind} at {short(result.commit)}{pushed}"


def do_sync(args, repo: Repo, cwd: Path) -> None:
    result = cmd.sync(repo, args.remote, author=args.author, time=args.time)
    print(sync_line(args.remote, result))


def run_captured(root: Path, argv: list[str]) -> tuple[int, str]:
    """Runs a cc command in `root`, returning its exit status and output."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = main(["-C", str(root), *argv])
        except SystemExit as exit:  # argparse errors and -h
            code = exit.code if isinstance(exit.code, int) else 1
    return code, out.getvalue()


def do_serve(args, repo: Repo, cwd: Path) -> None:
    options = srv.ServeOptions(
        interval=args.interval,
        settle=args.settle,
        remotes=tuple(args.sync or ()),
        sync_every=args.sync_every,
        max_wait=args.max_wait,
    )
    srv.serve(repo, options, lambda argv: run_captured(repo.root, argv))


def do_blame(args, repo: Repo, cwd: Path) -> None:
    for b in cmd.blame_file(repo, repo_path(repo, cwd, args.path), args.rev):
        carried = b.origin.change != b.change
        via = (
            f"{short(b.commit)}<-{short(b.origin.commit)}"
            if carried
            else short(b.commit)
        )
        when = format_time(b.origin.time)[:10]
        print(f"{via:<18} ({b.origin.author:<10} {when} {b.number:>4}) {b.text}")


def do_squash(args, repo: Repo, cwd: Path) -> None:
    old = head_commit(repo)
    result = cmd.squash(
        repo,
        args.base,
        author=args.author,
        time=args.time,
        strategy=args.strategy,
        message=args.message,
    )
    print(
        f"Squashed {result.squashed} changes ({args.strategy}): "
        f"{short(old)} -> {short(head_commit(repo))}, same instance "
        f"{result.commit.instance[:12]}"
    )


DOMAIN_USAGE = """usage:
  cit domain                                  list the domains
  cit domain add NAME KIND [--path P] [--source S] [--value V]
                                             KIND: folder, submodule, external, meta
  cit domain set NAME VALUE                   assign a value (resolves a conflict)
  cit domain pin NAME                         pin a submodule to its current commit
  cit domain rm NAME"""


def domain_line(domain: dom.Domain) -> str:
    where = domain.path or domain.source or ""
    shown = dom.show_value(domain.value) if domain.value is not None else ""
    if domain.kind == "submodule":
        shown = shown[:12]
    value = f"= {shown}" if shown else ""
    source = f"  (from {domain.source})" if domain.path and domain.source else ""
    return f"{domain.name:<14} {domain.kind:<10} {where:<18} {value}{source}".rstrip()


def do_domain(args, repo: Repo, cwd: Path) -> None:
    action, name, arg = args.action, args.name, args.arg
    if action in (None, "list"):
        for _, found in sorted(dom.by_name(cmd.read_domains(repo)).items()):
            for domain in found:
                print(domain_line(domain) + ("  (conflict)" if len(found) > 1 else ""))
        return
    if name is None or (action in ("add", "set") and arg is None):
        raise CliError(DOMAIN_USAGE)
    if action == "add":
        value = dom.parse_value(args.value) if args.value is not None else None
        path = repo_path(repo, cwd, args.path) or "." if args.path else None
        new = dom.Domain(name, arg, path=path, source=args.source, value=value)
        cmd.edit_domains(repo, lambda ds: dom.add(ds, new))
    elif action == "set":
        cmd.edit_domains(repo, lambda ds: dom.assign(ds, name, dom.parse_value(arg)))
    elif action == "pin":
        commit = cmd.pin_value(repo, name)
        cmd.edit_domains(repo, lambda ds: dom.assign(ds, name, commit))
    else:
        cmd.edit_domains(repo, lambda ds: dom.remove(ds, name))
    print(f"{action} {name}: {dom.DOMAINS_FILE} updated (commit it to record it)")


def submodule_notes(repo: Repo, domains: list[dom.Domain]) -> dict[str, str]:
    """For the work tree: submodules whose repository moved off its pin."""
    notes = {}
    for name, found in dom.by_name(domains).items():
        if found[0].kind != "submodule":
            continue
        nested = cmd.nested_repo(repo, found[0])
        current = head_commit(nested) if nested else None
        if current is None:
            notes[name] = f"{found[0].path} is missing"
        elif current != found[0].value:
            notes[name] = (
                f"{found[0].path} is at {short(current)}; cit domain pin {name}"
            )
    return notes


def do_config(args, repo: Repo, cwd: Path) -> None:
    domains, configuration = cmd.configuration(repo, args.rev)
    cid = dom.configuration_id(configuration)
    if args.json:
        project = {
            "configuration": cid,
            "domains": dom.described(configuration, domains),
        }
        print(json.dumps(project, indent=2, sort_keys=True))
        return
    notes = submodule_notes(repo, domains) if args.rev == "work" else {}
    where = "the work tree" if args.rev == "work" else args.rev
    print(f"configuration {cid[:12]}  ({where}, {len(configuration)} domains)")
    for equation in configuration:
        note = notes.get(equation.domain, "")
        if equation.conflict:
            note = f"conflict: cit domain set {equation.domain} VALUE"
        text = dom.equation_text(equation)
        print(f"{text:<40}  ({note})" if note else text)


def do_instance(args, repo: Repo, cwd: Path) -> None:
    info = cmd.instance_info(repo, args.rev)
    print(f"instance {info.instance}")
    print(f"reached by {len(info.paths)} commit(s):")
    for oid, commit, n in info.paths:
        subject = commit.message.splitlines()[0] if commit.message else ""
        print(f"  {short(oid)}  {n:>4} changes  {subject}")
    print(f"minimal history: {info.minimal} changes")


def do_history(args, repo: Repo, cwd: Path) -> None:
    for oid, change in cmd.changes_of(repo, args.rev, minimal=args.minimal):
        paths = ", ".join(sorted(touched(change)))
        print(f"{oid[:12]}  clock {change.clock:<4} {change.replica}  {paths}")


def do_verify(args, repo: Repo, cwd: Path) -> None:
    recorded, rebuilt = cmd.verify(repo, args.rev)
    if recorded != rebuilt:
        raise CliError(
            f"history builds instance {rebuilt[:12]}, but the commit records {recorded[:12]}"
        )
    print(f"ok: history builds instance {recorded[:12]}")


def do_cat_file(args, repo: Repo, cwd: Path) -> None:
    found = find_prefix(repo.objects, args.id)
    if len(found) != 1:
        raise CliError(f"{'ambiguous' if found else 'unknown'} object: {args.id}")
    kind, body = read_object(repo.objects, found[0])
    if kind == "blob":
        sys.stdout.buffer.write(body)
        sys.stdout.flush()
        return
    data = json.loads(body)
    if kind == "change":
        data["payload"] = json.loads(data["payload"])
    print(f"{kind} {found[0]}")
    print(json.dumps(data, indent=2, sort_keys=True))


def journal_line(entry: jr.Entry, numbers: dict[str, int]) -> str:
    record = entry.record
    mark = "x" if entry.undone_by is not None else " "
    note = f"  (undone by {entry.undone_by})" if entry.undone_by is not None else ""
    when = format_time(record.time)[:-4]
    text = jr.describe(record, numbers)
    return f"{entry.number:>4}{mark} {when}  {record.author:<10} {text}{note}"


def do_journal(args, repo: Repo, cwd: Path) -> None:
    journal = jr.open_journal(repo, execute)
    listed = jr.entries(journal)
    numbers = {e.digest: e.number for e in listed}
    if journal.created is not None:
        created = jr.Entry(0, "", journal.created, None)
        print(journal_line(created, numbers))
    for entry in listed[-args.max_count :] if args.max_count else listed:
        print(journal_line(entry, numbers))


def do_undo(args, repo: Repo, cwd: Path) -> None:
    journal = jr.open_journal(repo, execute)
    result = jr.undo(
        journal, args.number, author=args.author, time=args.time, execute=execute
    )
    numbers = {e.digest: e.number for e in jr.entries(journal)}
    entry = result.undone
    if entry.record.kind == "undo":
        target = numbers[entry.record.target]
        redone = jr.describe(jr.entries(journal)[target - 1].record, numbers)
        print(f"Redid {target}: {redone} (by undoing {entry.number})")
    else:
        print(f"Undid {entry.number}: {jr.describe(entry.record, numbers)}")
    for record in result.rerun:
        print(f"  re-ran: {jr.describe(record)}")


# ===================================================================
# Replay
# ===================================================================


def execute(repo: Repo, record: jr.Record) -> None:
    """Runs a recorded command again, quietly, as its author at its time.
    A pull or sync merges what its fetch recorded instead of fetching again,
    and a sync doesn't push again."""
    args = build_parser().parse_args(record.argv)
    args.author, args.time = record.author, record.time
    with contextlib.redirect_stdout(io.StringIO()):
        if args.command == "pull":
            cmd.merge_fetched(
                repo,
                args.remote,
                author=args.author,
                time=args.time,
                ff_only=args.ff_only,
            )
        elif args.command == "sync":
            cmd.reconcile(repo, args.remote, author=args.author, time=args.time)
        else:
            args.handler(args, repo, repo.root / record.cwd)


# ===================================================================
# Parser
# ===================================================================

Handler = Callable[..., None]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cit",
        description="Version control on conflict-free histories: merges never conflict.",
    )
    parser.add_argument(
        "-C", dest="cwd", metavar="DIR", help="run as if started in DIR"
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    def command(name: str, handler: Handler, help: str, *, needs_repo: bool = True):
        p = sub.add_parser(name, help=help, description=help)
        p.set_defaults(handler=handler, needs_repo=needs_repo)
        return p

    p = command("init", do_init, "create an empty repository", needs_repo=False)
    p.add_argument("directory", nargs="?")
    p.add_argument("--bare", action="store_true", help="no work tree (to push to)")
    p.add_argument(
        "--order", default="clock", choices=sorted(ORDERS), help="history order"
    )

    p = command("clone", do_clone, "copy a repository", needs_repo=False)
    p.add_argument("source")
    p.add_argument("directory", nargs="?")
    p.add_argument("--bare", action="store_true")

    p = command("add", do_add, "stage files")
    p.add_argument("paths", nargs="+")

    p = command("rm", do_rm, "remove tracked files")
    p.add_argument("paths", nargs="+")
    p.add_argument("--cached", action="store_true", help="only unstage; keep the files")

    p = command("restore", do_restore, "restore files from the index (or HEAD)")
    p.add_argument("paths", nargs="+")
    p.add_argument("--staged", action="store_true", help="restore the index from HEAD")

    p = command("status", do_status, "show what changed")
    p.add_argument("-s", "--short", action="store_true")

    p = command("commit", do_commit, "record the staged files")
    p.add_argument("-m", "--message", required=True)
    p.add_argument(
        "-a", "--all", action="store_true", help="stage tracked changes first"
    )

    p = command("log", do_log, "show history")
    p.add_argument("rev", nargs="?", default="HEAD")
    p.add_argument("--oneline", action="store_true")
    p.add_argument("-n", "--max-count", type=int, default=None)

    p = command("show", do_show, "show a commit and its diff")
    p.add_argument("rev", nargs="?", default="HEAD")

    p = command("diff", do_diff, "show differences")
    p.add_argument("revs", nargs="*")
    p.add_argument("--staged", "--cached", action="store_true", help="index vs HEAD")

    p = command("branch", do_branch, "list, create, or delete branches")
    p.add_argument("name", nargs="?")
    p.add_argument("start", nargs="?")
    p.add_argument("-d", "--delete", metavar="NAME")
    p.add_argument(
        "-D", dest="force_delete", metavar="NAME", help="delete even if unmerged"
    )

    p = command("checkout", do_checkout, "switch branches or check out a revision")
    p.add_argument(
        "target", nargs="?", help="branch or revision (default with -b: HEAD)"
    )
    p.add_argument(
        "-b", dest="branch", metavar="NEW", help="create branch NEW at target"
    )

    p = command("merge", do_merge, "merge a revision into HEAD (never conflicts)")
    p.add_argument("rev")
    p.add_argument("-m", "--message")
    p.add_argument("--ff-only", action="store_true")
    p.add_argument("--no-ff", action="store_true")

    p = command("tag", do_tag, "list, create, or delete tags")
    p.add_argument("name", nargs="?")
    p.add_argument("rev", nargs="?")
    p.add_argument("-d", "--delete", metavar="NAME")
    p.add_argument("-f", "--force", action="store_true")

    p = command("remote", do_remote, "manage remotes")
    p.add_argument("action", nargs="?", choices=["add", "remove"])
    p.add_argument("name", nargs="?")
    p.add_argument("location", nargs="?")
    p.add_argument("-v", "--verbose", action="store_true")

    p = command("fetch", do_fetch, "copy a remote's branches")
    p.add_argument("remote", nargs="?", default="origin")

    p = command("pull", do_pull, "fetch, then merge the current branch")
    p.add_argument("remote", nargs="?", default="origin")
    p.add_argument("--ff-only", action="store_true")

    p = command("push", do_push, "send a branch to a remote")
    p.add_argument("remote", nargs="?", default="origin")
    p.add_argument("branch", nargs="?")

    p = command(
        "sync",
        do_sync,
        "fetch, reconcile without conflicts, and push to a bare remote",
    )
    p.add_argument("remote", nargs="?", default="origin")

    p = command(
        "serve",
        do_serve,
        "stay on: save each file change as a commit, sync, and take commands",
    )
    p.add_argument(
        "--sync", action="append", metavar="REMOTE", help="keep in sync (repeatable)"
    )
    p.add_argument(
        "--interval", type=float, default=0.5, help="seconds between file checks"
    )
    p.add_argument(
        "--settle",
        type=float,
        default=1.0,
        help="seconds files must be still before they're saved",
    )
    p.add_argument(
        "--sync-every", type=float, default=2.0, help="seconds between sync checks"
    )
    p.add_argument(
        "--max-wait",
        type=float,
        default=30.0,
        help="save after this many seconds even if files keep changing",
    )

    p = command(
        "instance", do_instance, "show an instance and the histories that reach it"
    )
    p.add_argument("rev", nargs="?", default="HEAD")

    p = command(
        "history", do_history, "list the changes behind a revision, in apply order"
    )
    p.add_argument("rev", nargs="?", default="HEAD")
    p.add_argument(
        "--minimal", action="store_true", help="only the changes the files need"
    )

    p = command(
        "verify", do_verify, "check that a revision's history builds its instance"
    )
    p.add_argument("rev", nargs="?", default="HEAD")

    p = command(
        "domain",
        do_domain,
        "declare the project's domains (folders, submodules, dependencies, metadata)",
    )
    p.add_argument("action", nargs="?", choices=["list", "add", "set", "pin", "rm"])
    p.add_argument("name", nargs="?")
    p.add_argument("arg", nargs="?", metavar="KIND|VALUE")
    p.add_argument("--path", help="for folder and submodule domains")
    p.add_argument("--source", help="where a submodule or dependency comes from")
    p.add_argument("--value", help="the initial value (JSON or text)")

    p = command(
        "config", do_config, "show the configuration: each domain's value (equations)"
    )
    p.add_argument(
        "rev", nargs="?", default="work", help="work (default), index, or a revision"
    )
    p.add_argument("--json", action="store_true", help="the project as a dict")

    p = command("blame", do_blame, "show who wrote each line of a file")
    p.add_argument("path")
    p.add_argument("rev", nargs="?", default="HEAD")

    p = command(
        "squash", do_squash, "replace the commits after BASE with one (same files)"
    )
    p.add_argument("base", help="the last commit to keep as it is")
    p.add_argument("-m", "--message")
    p.add_argument(
        "--strategy",
        choices=["blame", "diff"],
        default="blame",
        help="blame: keep line identity and authors (default); diff: a fresh patch",
    )

    p = command("cat-file", do_cat_file, "print a stored object")
    p.add_argument("id")

    p = command("journal", do_journal, "list every command run here, numbered")
    p.add_argument("-n", "--max-count", type=int, default=None)

    p = command(
        "undo",
        do_undo,
        "undo a command (default: the last that changed anything) and replay "
        "the ones after it",
    )
    p.add_argument("number", nargs="?", type=int, help="journal entry to undo")

    return parser


def check_remote_args(args) -> None:
    if args.command == "remote" and args.action:
        if args.name is None or (args.action == "add" and args.location is None):
            raise CliError(
                "usage: cit remote add NAME LOCATION | cit remote remove NAME"
            )


def command_argv(argv: list[str]) -> list[str]:
    """The arguments from the command name on, without -C options."""
    rest = list(argv)
    while rest and rest[0].startswith("-C"):
        rest = rest[2:] if rest[0] == "-C" else rest[1:]
    return rest


def run_recorded(args, repo: Repo, cwd: Path) -> None:
    """Runs a command in a repository and records it in the journal. Undo
    records itself when it succeeds."""
    args.author, args.time = author_of(repo), now()
    journal = jr.open_journal(repo, execute)
    current = jr.catch_up(journal, args.author, args.time)
    rel = cwd.relative_to(repo.root).as_posix()
    record = jr.Record(
        "command", args.time, args.author, argv=args.argv, cwd="" if rel == "." else rel
    )
    if args.command == "serve":  # recorded as started; runs unlocked
        jr.record_command(journal, record, current, lambda: None)
        return
    if args.command != "undo":
        jr.record_command(
            journal, record, current, lambda: args.handler(args, repo, cwd)
        )
        return
    try:
        args.handler(args, repo, cwd)
    except Exception as error:

        def fail() -> None:
            raise error

        jr.record_command(journal, record, current, fail)


def main(argv: list[str] | None = None) -> int:
    """Runs one cc command. Returns the exit status."""
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(argv)
    args.argv = command_argv(argv)
    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    try:
        check_remote_args(args)
        if args.needs_repo:
            repo = open_repo(cwd)
            with locked(repo):
                run_recorded(args, repo, cwd)
            if args.command == "serve":
                args.handler(args, repo, cwd)
        else:
            args.author, args.time = author_of(None), now()
            args.handler(args, cwd)
    except (RepoError, CliError, MissingObject) as error:
        message = error.args[0] if error.args else str(error)
        print(f"cit: {message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
