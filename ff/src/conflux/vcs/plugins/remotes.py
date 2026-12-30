"""Remotes: remote, fetch, pull, push, sync.

These show the journal effects for commands that reach other
repositories. fetch and push change only remote-tracking refs, which the
journal records ("refs"), so replay never contacts the remote. pull and
sync also change the branch: replay merges what their fetch recorded,
through their `replay` function ("remote").
"""

from __future__ import annotations

from conflux.vcs import commands as cmd
from conflux.vcs import completers as comp
from conflux.vcs.plugin import Command, Context, require, short
from conflux.vcs.repo import current_branch

from .branches import report_merge

REMOTE = {"remote": comp.remotes}


def remote_option(p) -> None:
    p.add_argument("remote", nargs="?", default="origin")


def run_remote(ctx: Context) -> None:
    repo, a = ctx.repo, ctx.args
    if a.action:
        require(
            a.name is not None and (a.action != "add" or a.location is not None),
            "usage: cit remote add NAME LOCATION | cit remote remove NAME",
        )
    if a.action == "add":
        cmd.add_remote(repo, a.name, str((ctx.cwd / a.location).resolve()))
    elif a.action == "remove":
        cmd.remove_remote(repo, a.name)
    else:
        for name, location in cmd.remotes(repo).items():
            print(f"{name}\t{location}" if a.verbose else name)


def remote_options(p) -> None:
    p.add_argument("action", nargs="?", choices=["add", "remove"])
    p.add_argument("name", nargs="?")
    p.add_argument("location", nargs="?")
    p.add_argument("-v", "--verbose", action="store_true")


def complete_remote_name(c) -> list[str]:
    return comp.remotes(c) if c.words[1:2] == ("remove",) else []


def run_fetch(ctx: Context) -> None:
    for branch, (old, new) in cmd.fetch(ctx.repo, ctx.args.remote).items():
        print(f"  {short(old)}..{short(new)}  {ctx.args.remote}/{branch}")


def run_pull(ctx: Context) -> None:
    a = ctx.args
    report_merge(
        cmd.pull(
            ctx.repo, a.remote, author=ctx.author, time=ctx.time, ff_only=a.ff_only
        )
    )


def replay_pull(ctx: Context) -> None:
    a = ctx.args
    cmd.merge_fetched(
        ctx.repo, a.remote, author=ctx.author, time=ctx.time, ff_only=a.ff_only
    )


def pull_options(p) -> None:
    remote_option(p)
    p.add_argument("--ff-only", action="store_true")


def run_push(ctx: Context) -> None:
    a = ctx.args
    update = cmd.push(ctx.repo, a.remote, a.branch)
    if update is None:
        print("Everything up to date")
        return
    old, new = update
    branch = a.branch or current_branch(ctx.repo)
    print(f"  {short(old)}..{short(new)}  {branch} -> {a.remote}/{branch}")


def push_options(p) -> None:
    remote_option(p)
    p.add_argument("branch", nargs="?")


def sync_line(name: str, result: cmd.SyncResult) -> str:
    pushed = ", pushed" if result.pushed else ""
    return f"{name}: {result.kind} at {short(result.commit)}{pushed}"


def run_sync(ctx: Context) -> None:
    result = cmd.sync(ctx.repo, ctx.args.remote, author=ctx.author, time=ctx.time)
    print(sync_line(ctx.args.remote, result))


def replay_sync(ctx: Context) -> None:
    cmd.reconcile(ctx.repo, ctx.args.remote, author=ctx.author, time=ctx.time)


COMMANDS = [
    Command(
        "remote",
        "manage remotes",
        run_remote,
        remote_options,
        lists=True,
        complete={"name": complete_remote_name, "location": comp.paths},
    ),
    Command(
        "fetch",
        "copy a remote's branches",
        run_fetch,
        remote_option,
        effect="refs",
        complete=REMOTE,
    ),
    Command(
        "pull",
        "fetch, then merge the current branch",
        run_pull,
        pull_options,
        effect="remote",
        replay=replay_pull,
        complete=REMOTE,
    ),
    Command(
        "push",
        "send a branch to a remote",
        run_push,
        push_options,
        effect="refs",
        complete={**REMOTE, "branch": comp.branches},
    ),
    Command(
        "sync",
        "fetch, reconcile without conflicts, and push to a bare remote",
        run_sync,
        remote_option,
        effect="remote",
        replay=replay_sync,
        complete=REMOTE,
    ),
]
