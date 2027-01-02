"""Branches and tags: branch, checkout, merge, tag."""

from __future__ import annotations

from ff import commands as cmd
from ff import completers as comp
from ff.plugin import CliError, Command, Context, Result, short
from ff.repo import current_branch

# region branch


def run_branch(ctx: Context) -> Result:
    repo, a = ctx.repo, ctx.args
    if a.delete or a.force_delete:
        name = a.delete or a.force_delete
        return {"deleted": name, "was": cmd.delete_branch(repo, name, force=bool(a.force_delete))}
    if a.name:
        return {"created": a.name, "at": cmd.create_branch(repo, a.name, a.start or "HEAD")}
    current = current_branch(repo)
    return {"branches": [{"name": name, "current": name == current} for name in cmd.branches(repo)]}


def branch_lines(r: dict) -> list[str]:
    if "deleted" in r:
        return [f"Deleted branch {r['deleted']} (was {short(r['was'])})"]
    if "created" in r:
        return []
    return [f"{'*' if b['current'] else ' '} {b['name']}" for b in r["branches"]]


def branch_script(r: dict) -> list[str]:
    if "branches" in r:
        return [b["name"] for b in r["branches"]]
    return [r.get("deleted") or r["created"]]


def branch_options(p) -> None:
    p.add_argument("name", nargs="?")
    p.add_argument("start", nargs="?")
    p.add_argument("-d", "--delete", metavar="NAME")
    p.add_argument("-D", dest="force_delete", metavar="NAME", help="delete even if unmerged")


# endregion

# region checkout and merge


def run_checkout(ctx: Context) -> Result:
    a = ctx.args
    if a.target is None and a.branch is None:
        raise CliError("checkout needs a branch or revision")
    oid = cmd.checkout(ctx.repo, a.target or "HEAD", new_branch=a.branch)
    return {"branch": current_branch(ctx.repo), "new": bool(a.branch), "commit": oid}


def checkout_lines(r: dict) -> list[str]:
    if r["branch"]:
        return [f"Switched to{' a new' if r['new'] else ''} branch '{r['branch']}'"]
    return [f"HEAD is now at {short(r['commit'])}"]


def checkout_options(p) -> None:
    p.add_argument("target", nargs="?", help="branch or revision (default with -b: HEAD)")
    p.add_argument("-b", dest="branch", metavar="NEW", help="create branch NEW at target")


def merge_of(result: cmd.MergeResult) -> dict:
    """A merge as a result: how it went, the commit, and where concurrent
    edits were combined."""
    return {"kind": result.kind, "commit": result.commit, "overlaps": list(result.overlaps)}


def merge_lines(r: dict) -> list[str]:
    if r["kind"] == "up-to-date":
        return ["Already up to date."]
    if r["kind"] == "fast-forward":
        return [f"Fast-forward to {short(r['commit'])}"]
    lines = [f"Merged without conflicts: {short(r['commit'])}"]
    if r["overlaps"]:
        lines += ["Combined concurrent edits in:", *(f"  {path}" for path in r["overlaps"])]
    return lines


def merge_script(r: dict) -> list[str]:
    return [r["commit"]] if r["commit"] else []


def run_merge(ctx: Context) -> Result:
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
    return merge_of(result)


def merge_options(p) -> None:
    p.add_argument("rev")
    p.add_argument("-m", "--message")
    p.add_argument("--ff-only", action="store_true")
    p.add_argument("--no-ff", action="store_true")


# endregion

# region tag


def run_tag(ctx: Context) -> Result:
    repo, a = ctx.repo, ctx.args
    if a.delete:
        return {"deleted": a.delete, "was": cmd.delete_tag(repo, a.delete)}
    if a.name:
        return {"created": a.name, "at": cmd.create_tag(repo, a.name, a.rev or "HEAD", force=a.force)}
    return {"tags": list(cmd.tags(repo))}


def tag_lines(r: dict) -> list[str]:
    if "deleted" in r:
        return [f"Deleted tag '{r['deleted']}' (was {short(r['was'])})"]
    if "created" in r:
        return []
    return r["tags"]


def tag_script(r: dict) -> list[str]:
    return r["tags"] if "tags" in r else [r.get("deleted") or r["created"]]


def tag_options(p) -> None:
    p.add_argument("name", nargs="?")
    p.add_argument("rev", nargs="?")
    p.add_argument("-d", "--delete", metavar="NAME")
    p.add_argument("-f", "--force", action="store_true")


# endregion

COMMANDS = [
    Command(
        "branch",
        "list, create, or delete branches",
        run_branch,
        branch_options,
        human_lines=branch_lines,
        script_lines=branch_script,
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
        human_lines=checkout_lines,
        script_lines=lambda r: [r["branch"] or r["commit"]],
        complete={"target": comp.revisions},
    ),
    Command(
        "merge",
        "merge a revision into HEAD (never conflicts)",
        run_merge,
        merge_options,
        human_lines=merge_lines,
        script_lines=merge_script,
        complete={"rev": comp.revisions},
    ),
    Command(
        "tag",
        "list, create, or delete tags",
        run_tag,
        tag_options,
        human_lines=tag_lines,
        script_lines=tag_script,
        lists=True,
        complete={"rev": comp.revisions, "delete": comp.tags},
    ),
]
