"""Branches and tags: branch, checkout, merge, tag."""

from __future__ import annotations

from conflux.vcs import commands as cmd
from conflux.vcs import completers as comp
from conflux.vcs.plugin import CliError, Command, Context, short
from conflux.vcs.repo import current_branch


def run_branch(ctx: Context) -> None:
    repo, a = ctx.repo, ctx.args
    if a.delete or a.force_delete:
        name = a.delete or a.force_delete
        oid = cmd.delete_branch(repo, name, force=bool(a.force_delete))
        print(f"Deleted branch {name} (was {short(oid)})")
    elif a.name:
        cmd.create_branch(repo, a.name, a.start or "HEAD")
    else:
        current = current_branch(repo)
        for name in cmd.branches(repo):
            print(f"{'*' if name == current else ' '} {name}")


def branch_options(p) -> None:
    p.add_argument("name", nargs="?")
    p.add_argument("start", nargs="?")
    p.add_argument("-d", "--delete", metavar="NAME")
    p.add_argument(
        "-D", dest="force_delete", metavar="NAME", help="delete even if unmerged"
    )


def run_checkout(ctx: Context) -> None:
    a = ctx.args
    if a.target is None and a.branch is None:
        raise CliError("checkout needs a branch or revision")
    oid = cmd.checkout(ctx.repo, a.target or "HEAD", new_branch=a.branch)
    branch = current_branch(ctx.repo)
    if branch:
        print(f"Switched to{' a new' if a.branch else ''} branch '{branch}'")
    else:
        print(f"HEAD is now at {short(oid)}")


def checkout_options(p) -> None:
    p.add_argument(
        "target", nargs="?", help="branch or revision (default with -b: HEAD)"
    )
    p.add_argument(
        "-b", dest="branch", metavar="NEW", help="create branch NEW at target"
    )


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


def run_merge(ctx: Context) -> None:
    a = ctx.args
    result = cmd.merge(
        ctx.repo,
        a.rev,
        author=ctx.author,
        time=ctx.time,
        message=a.message,
        ff_only=a.ff_only,
        no_ff=a.no_ff,
    )
    report_merge(result)


def merge_options(p) -> None:
    p.add_argument("rev")
    p.add_argument("-m", "--message")
    p.add_argument("--ff-only", action="store_true")
    p.add_argument("--no-ff", action="store_true")


def run_tag(ctx: Context) -> None:
    repo, a = ctx.repo, ctx.args
    if a.delete:
        oid = cmd.delete_tag(repo, a.delete)
        print(f"Deleted tag '{a.delete}' (was {short(oid)})")
    elif a.name:
        cmd.create_tag(repo, a.name, a.rev or "HEAD", force=a.force)
    else:
        for name in cmd.tags(repo):
            print(name)


def tag_options(p) -> None:
    p.add_argument("name", nargs="?")
    p.add_argument("rev", nargs="?")
    p.add_argument("-d", "--delete", metavar="NAME")
    p.add_argument("-f", "--force", action="store_true")


COMMANDS = [
    Command(
        "branch",
        "list, create, or delete branches",
        run_branch,
        branch_options,
        lists=True,
        complete={
            "start": comp.revisions,
            "delete": comp.branches,
            "force_delete": comp.branches,
        },
    ),
    Command(
        "checkout",
        "switch branches or check out a revision",
        run_checkout,
        checkout_options,
        complete={"target": comp.revisions},
    ),
    Command(
        "merge",
        "merge a revision into HEAD (never conflicts)",
        run_merge,
        merge_options,
        complete={"rev": comp.revisions},
    ),
    Command(
        "tag",
        "list, create, or delete tags",
        run_tag,
        tag_options,
        lists=True,
        complete={"rev": comp.revisions, "delete": comp.tags},
    ),
]
