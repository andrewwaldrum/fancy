"""`ff wip`: stage everything and commit it as work in progress. A plugin
that writes: it's journaled like any command, `ff undo` takes it back,
and replay after an earlier undo runs it again.

It's built from other commands' functions, the way most plugins will be.
"""

from ff.plugin import Command, Context, short
from ff.repo import status

from ff import commands as cmd


def message(changed: list[str], note: str | None) -> str:
    shown = ", ".join(changed[:5]) + (
        f" and {len(changed) - 5} more" if len(changed) > 5 else ""
    )
    return f"wip: {note or shown}"


def run(ctx: Context) -> dict:
    st = status(ctx.repo)
    changed = sorted(set(st.staged) | set(st.unstaged) | set(st.untracked))
    if not changed:
        raise cmd.NothingToCommit("nothing to save")  # replay skips it
    cmd.add(ctx.repo, ["."])
    oid = cmd.commit(
        ctx.repo, message(changed, ctx.args.message), author=ctx.author, time=ctx.time
    )
    return {"commit": oid, "files": changed}


COMMANDS = [
    Command(
        "wip",
        "stage everything and commit it as work in progress",
        run,
        lambda p: p.add_argument("-m", "--message", help="instead of the file list"),
        human_lines=lambda r: [f"saved {len(r['files'])} file(s) as {short(r['commit'])}"],
        script_lines=lambda r: [r["commit"]],
    )
]
