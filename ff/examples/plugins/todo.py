"""`ff todo`: TODO and FIXME lines in the tracked files, with who wrote
them. A read-only plugin with its own options and completions.

    ff todo                    # every TODO and FIXME at HEAD
    ff todo src --tag FIXME    # just FIXMEs under src
"""

from ff.plugin import Command, Context, as_list, short
from ff.repo import resolve

from ff import commands as cmd
from ff import completers

TAGS = ("TODO", "FIXME", "XXX", "HACK")


def under(path: str, prefixes: list[str]) -> bool:
    return not prefixes or any(
        p == "" or path == p or path.startswith(p.rstrip("/") + "/") for p in prefixes
    )


def run(ctx: Context) -> dict:
    """The tags looked for, and each line that has one, with who wrote it."""
    tip = resolve(ctx.repo, ctx.args.rev)
    tags = as_list(ctx.args.tag) or list(TAGS[:2])
    prefixes = ctx.paths(ctx.args.paths)
    found = [
        {"path": path, "number": b.number, "author": b.origin.author, "commit": b.commit, "text": b.text.strip()}
        for path in sorted(cmd.files_of(ctx.repo, tip))
        if under(path, prefixes)
        for b in cmd.blame_file(ctx.repo, path, tip)
        if any(tag in b.text for tag in tags)
    ]
    return {"tags": tags, "lines": found}


def todo_lines(r: dict) -> list[str]:
    if not r["lines"]:
        return [f"no {' or '.join(r['tags'])} lines"]
    return [
        f"{t['path']}:{t['number']}  {t['author']:<10} {short(t['commit'])}  {t['text']}"
        for t in r["lines"]
    ]


def options(p) -> None:
    p.add_argument("paths", nargs="*", help="files or folders, typed or piped (default: all)")
    p.add_argument("--rev", default="HEAD")
    p.add_argument("--tag", action="append", choices=TAGS, help="repeatable")


COMMANDS = [
    Command(
        "todo",
        "list TODO and FIXME lines and who wrote them",
        run,
        options,
        human_lines=todo_lines,
        script_lines=lambda r: [f"{t['path']}:{t['number']}" for t in r["lines"]],
        piped="paths",
        effect="reads",
        complete={"paths": completers.tracked, "rev": completers.revisions},
    )
]
