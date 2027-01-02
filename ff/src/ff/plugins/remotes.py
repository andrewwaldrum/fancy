"""Remotes: remote, fetch, pull, push, sync.

These show the journal effects for commands that reach other
repositories. fetch and push change only remote-tracking refs, which the
journal records ("refs"), so replay never contacts the remote. pull and
sync also change the branch: replay merges what their fetch recorded,
through their `replay` function ("remote").
"""

from __future__ import annotations

from ff import commands as cmd
from ff import completers as comp
from ff.plugin import Command, Context, Result, require, short
from ff.repo import current_branch

from .branches import merge_lines, merge_of, merge_script

REMOTE = {"remote": comp.remotes}

# region remote


def remote_option(p) -> None:
    p.add_argument("remote", nargs="?", default="origin")


def run_remote(ctx: Context) -> Result:
    repo, a = ctx.repo, ctx.args
    if a.action:
        require(
            a.name is not None and (a.action != "add" or a.location is not None),
            "usage: ff remote add NAME LOCATION | ff remote remove NAME",
        )
    if a.action == "add":
        location = str((ctx.cwd / a.location).resolve())
        cmd.add_remote(repo, a.name, location)
        return {"added": a.name, "location": location}
    if a.action == "remove":
        cmd.remove_remote(repo, a.name)
        return {"removed": a.name}
    return {"remotes": dict(cmd.remotes(repo)), "verbose": a.verbose}


def remote_lines(r: dict) -> list[str]:
    if "remotes" not in r:
        return []
    return [f"{name}\t{location}" if r["verbose"] else name for name, location in r["remotes"].items()]


def remote_script(r: dict) -> list[str]:
    return list(r["remotes"]) if "remotes" in r else [r.get("added") or r["removed"]]


def remote_options(p) -> None:
    p.add_argument("action", nargs="?", choices=["add", "remove"])
    p.add_argument("name", nargs="?")
    p.add_argument("location", nargs="?")
    p.add_argument("-v", "--verbose", action="store_true")


def complete_remote_name(c) -> list[str]:
    return comp.remotes(c) if c.words[1:2] == ("remove",) else []


# endregion

# region fetch, pull, push, sync


def run_fetch(ctx: Context) -> Result:
    updates = cmd.fetch(ctx.repo, ctx.args.remote)
    return {
        "remote": ctx.args.remote,
        "updates": [{"branch": b, "old": old, "new": new} for b, (old, new) in updates.items()],
    }


def fetch_lines(r: dict) -> list[str]:
    return [f"  {short(u['old'])}..{short(u['new'])}  {r['remote']}/{u['branch']}" for u in r["updates"]]


def run_pull(ctx: Context) -> Result:
    a = ctx.args
    return merge_of(cmd.pull(ctx.repo, a.remote, author=ctx.author, time=ctx.time, ff_only=a.ff_only))


def replay_pull(ctx: Context) -> Result:
    a = ctx.args
    cmd.merge_fetched(ctx.repo, a.remote, author=ctx.author, time=ctx.time, ff_only=a.ff_only)


def pull_options(p) -> None:
    remote_option(p)
    p.add_argument("--ff-only", action="store_true")


def run_push(ctx: Context) -> Result:
    a = ctx.args
    update = cmd.push(ctx.repo, a.remote, a.branch)
    if update is None:
        return {"remote": a.remote, "up_to_date": True}
    old, new = update
    branch = a.branch or current_branch(ctx.repo)
    return {"remote": a.remote, "branch": branch, "old": old, "new": new, "up_to_date": False}


def push_lines(r: dict) -> list[str]:
    if r["up_to_date"]:
        return ["Everything up to date"]
    b = r["branch"]
    return [f"  {short(r['old'])}..{short(r['new'])}  {b} -> {r['remote']}/{b}"]


def push_options(p) -> None:
    remote_option(p)
    p.add_argument("branch", nargs="?")


def run_sync(ctx: Context) -> Result:
    result = cmd.sync(ctx.repo, ctx.args.remote, author=ctx.author, time=ctx.time)
    return {"remote": ctx.args.remote, "kind": result.kind, "commit": result.commit, "pushed": result.pushed}


def sync_lines(r: dict) -> list[str]:
    pushed = ", pushed" if r["pushed"] else ""
    return [f"{r['remote']}: {r['kind']} at {short(r['commit'])}{pushed}"]


def replay_sync(ctx: Context) -> Result:
    cmd.reconcile(ctx.repo, ctx.args.remote, author=ctx.author, time=ctx.time)


# endregion

COMMANDS = [
    Command(
        "remote",
        "manage remotes",
        run_remote,
        remote_options,
        human_lines=remote_lines,
        script_lines=remote_script,
        lists=True,
        complete={"name": complete_remote_name, "location": comp.paths},
    ),
    Command(
        "fetch",
        "copy a remote's branches",
        run_fetch,
        remote_option,
        human_lines=fetch_lines,
        script_lines=lambda r: [f"{r['remote']}/{u['branch']}" for u in r["updates"]],
        effect="refs",
        complete=REMOTE,
    ),
    Command(
        "pull",
        "fetch, then merge the current branch",
        run_pull,
        pull_options,
        human_lines=merge_lines,
        script_lines=merge_script,
        effect="remote",
        replay=replay_pull,
        complete=REMOTE,
    ),
    Command(
        "push",
        "send a branch to a remote",
        run_push,
        push_options,
        human_lines=push_lines,
        script_lines=lambda r: [] if r["up_to_date"] else [r["new"]],
        effect="refs",
        complete={**REMOTE, "branch": comp.branches},
    ),
    Command(
        "sync",
        "fetch, reconcile without conflicts, and push to a bare remote",
        run_sync,
        remote_option,
        human_lines=sync_lines,
        script_lines=lambda r: [r["commit"]] if r["commit"] else [],
        effect="remote",
        replay=replay_sync,
        complete=REMOTE,
    ),
]
