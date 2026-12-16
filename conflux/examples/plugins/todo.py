"""`cit todo`: TODO and FIXME lines in the tracked files, with who wrote
them. A read-only plugin with its own options and completions.

    cit todo                    # every TODO and FIXME at HEAD
    cit todo src --tag FIXME    # just FIXMEs under src
"""

from conflux.vcs import commands as cmd
from conflux.vcs import completers
from conflux.vcs.plugin import Command, Context, as_list, short
from conflux.vcs.repo import resolve

TAGS = ("TODO", "FIXME", "XXX", "HACK")


def under(path: str, prefixes: list[str]) -> bool:
    return not prefixes or any(
        p == "" or path == p or path.startswith(p.rstrip("/") + "/") for p in prefixes
    )


def run(ctx: Context) -> None:
    tip = resolve(ctx.repo, ctx.args.rev)
    tags = as_list(ctx.args.tag) or list(TAGS[:2])
    prefixes = ctx.paths(ctx.args.paths)
    found = 0
    for path in sorted(cmd.files_of(ctx.repo, tip)):
        if not under(path, prefixes):
            continue
        for b in cmd.blame_file(ctx.repo, path, tip):
            if any(tag in b.text for tag in tags):
                found += 1
                print(
                    f"{path}:{b.number}  {b.origin.author:<10} {short(b.commit)}  "
                    f"{b.text.strip()}"
                )
    if not found:
        print(f"no {' or '.join(tags)} lines")


def options(p) -> None:
    p.add_argument("paths", nargs="*", help="files or folders (default: all)")
    p.add_argument("--rev", default="HEAD")
    p.add_argument("--tag", action="append", choices=TAGS, help="repeatable")


COMMANDS = [
    Command(
        "todo",
        "list TODO and FIXME lines and who wrote them",
        run,
        options,
        effect="reads",
        complete={"paths": completers.tracked, "rev": completers.revisions},
    )
]
