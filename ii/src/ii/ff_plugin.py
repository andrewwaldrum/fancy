"""`ff issues` (or just `ii`): the issue tracker in .ii (see tracker.py).

Items are files: `new` makes one from a template and prints its path; edit
it to change anything. Every line shown starts with the item's file.

    ii new "Parser crashes"              .ii/items/i-3f9a2c.md
    ii new -t requirement "Validated"    .ii/items/r-1a2b3c.md
    ii                                   unfinished items
    ii show i-3f      ii close i-3f      ii start i-3f (a branch for it)

Any other word is an ff command run in .ii, which is a repository of its
own: `ii log`, `ii remote add origin ../shared/.ii`, `ii sync origin`.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from ff.plugin import CliError, Command, Completion, Context, Result, require, short
from ff.repo import head_commit, point_head, read_ref

from ff import commands as cmd
from ff import completers as comp
from ii import tracker as tr
from ii.tracker import Item, Items, Store

USAGE = """\
  ii [list] [-a] [PATH...]        unfinished items (-a: all; PATH: about it)
  ii new [-t TEMPLATE] TITLE      make one from .ii/templates/; prints its file
  ii show ID                      its file, then children, blockers, commits
  ii close ID...                  status: closed
  ii start ID                     a branch for it, made current; status: active
  ii check                        links to nothing, cycles, merge leftovers
  ii export [FILE] [ID...]        ii import FILE
  ii init                         start the tracker
  ii FF-COMMAND ...              any other ff command, run in .ii

Edit an item's file to change it: title, status, and links, one per line:
  parent: r-1a2b3c    depends: i-77aa00    ref: path:src/parser.py
  ref: branch:fix     ref: commit:5ff4aa65  label: bug
ff issues ... is the same as ii ..."""

ACTIONS = ["list", "new", "show", "close", "start", "check", "export", "import", "init"]
CHANGES_PROJECT = ("init", "start")


def action_of(argv: list[str]) -> str:
    words = [a for a in argv[1:] if not a.startswith("-")]
    return words[0] if words else "list"


def effect(argv: list[str]) -> str:
    """For the project's journal: init and start change the project; the
    rest change only .ii, which keeps its own history."""
    return "writes" if action_of(argv) in CHANGES_PROJECT else "reads"


# ===================================================================
# Results, and their lines: each line starts with the item's file
# ===================================================================


def where(ctx: Context, path: Path) -> str:
    """A path as seen from where ff runs: clickable, and easy to open."""
    return os.path.relpath(path, ctx.cwd)


def item_of(ctx: Context, item: Item, waits: list[str] | None = None) -> dict:
    return {
        "id": item.id,
        "file": where(ctx, item.path),
        "status": item.status,
        "title": item.title,
        "waits_on": waits or [],
    }


def line(i: dict) -> str:
    waits = f"  (waits on {', '.join(i['waits_on'])})" if i["waits_on"] else ""
    return f"{i['file']}  {i['status']:<8} {i['title']}{waits}"


def section(ctx: Context, items: Items, ids: list[str]) -> list[dict]:
    return [item_of(ctx, items[i]) for i in ids if i in items]


# ===================================================================
# Actions: each returns its result, with "action" saying which it was
# ===================================================================


def take(args: list[str], *names: str) -> tuple[str | None, list[str]]:
    """An option's value out of the words (they arrive unparsed)."""
    for n, word in enumerate(args[:-1]):
        if word in names:
            return args[n + 1], args[:n] + args[n + 2 :]
    return None, args


def do_new(ctx: Context, store: Store, items: Items, args: list[str]) -> Result:
    template, words = take(args, "-t", "--template")
    require(bool(words), "usage: ii new [-t TEMPLATE] TITLE")
    template = template or ctx.args.template or "issue"
    title = " ".join(words)
    item = tr.new_item(store, title, template, author=ctx.author, time=ctx.time)
    return {"action": "new", "item": item_of(ctx, item)}


def order(item: Item) -> tuple[str, str, str]:
    return item.fields.get("kind", ""), item.fields.get("created", ""), item.id


def do_list(ctx: Context, store: Store, items: Items, args: list[str]) -> Result:
    every = ctx.args.all or bool({"-a", "--all"} & set(args))
    paths = [a for a in args if not a.startswith("-")]
    shown = list(items.values()) if every else tr.active(items, store.settings)
    if paths:
        near = {i for p in paths for i in tr.about_path(items, ctx.path(p))}
        shown = [i for i in shown if i.id in near]
    listed = [
        item_of(ctx, item, tr.waiting_on(items, store.settings, item.id))
        for item in sorted(shown, key=order)
    ]
    return {"action": "list", "any": bool(items), "items": listed}


def do_show(ctx: Context, store: Store, items: Items, args: list[str]) -> Result:
    require(len(args) == 1, "usage: ii show ID")
    item = items[tr.resolve_id(items, args[0])]
    blocks = [
        e.source for e in tr.edges(items) if e.rel == "depends" and e.target == item.id
    ]
    return {
        "action": "show",
        "item": item_of(ctx, item),
        "text": item.path.read_text().rstrip(),
        "children": section(ctx, items, tr.children(items, item.id)),
        "waits_on": section(ctx, items, tr.waiting_on(items, store.settings, item.id)),
        "blocks": section(ctx, items, blocks),
        "branches": tr.branches_for(ctx.repo, item),
        "commits": [
            {"commit": oid, "subject": c.subject} for oid, c in tr.commits_for(ctx.repo, item)
        ],
    }


def show_lines(r: dict) -> list[str]:
    def listed(heading: str, found: list[dict]) -> list[str]:
        return [heading, *(f"  {line(i)}" for i in found)] if found else []

    out = [
        r["item"]["file"],
        "",
        r["text"],
        "",
        *listed("children:", r["children"]),
        *listed("waits on:", r["waits_on"]),
        *listed("blocks:", r["blocks"]),
        *(["branches:", *(f"  {b}" for b in r["branches"])] if r["branches"] else []),
        *(["commits:", *(f"  {short(c['commit'])} {c['subject']}" for c in r["commits"])] if r["commits"] else []),
    ]
    return "\n".join(out).rstrip().splitlines()


def do_close(ctx: Context, store: Store, items: Items, args: list[str]) -> Result:
    require(bool(args), "usage: ii close ID...")
    status = store.settings.close
    closed = []
    for text in args:
        item = items[tr.resolve_id(items, text)]
        closed.append(
            tr.edit(
                store,
                item,
                lambda t: tr.with_field(t, "status", status),
                f"close {item.id}",
                author=ctx.author,
                time=ctx.time,
            )
        )
    return {"action": "close", "items": [item_of(ctx, i) for i in closed]}


def slug(title: str) -> str:
    words = "".join(c if c.isalnum() else " " for c in title.lower()).split()
    out = ""
    for word in words:
        if len(out) + len(word) >= 30:
            break
        out = f"{out}-{word}" if out else word
    return out


def switch_to(ctx: Context, branch: str) -> None:
    """Makes `branch` current, creating it at HEAD (the files stay)."""
    project = ctx.repo
    if read_ref(project, f"refs/heads/{branch}"):
        cmd.checkout(project, branch)
        return
    if head_commit(project) is not None:
        cmd.create_branch(project, branch)
    point_head(project, branch=branch)


def do_start(ctx: Context, store: Store, items: Items, args: list[str]) -> Result:
    require(len(args) == 1, "usage: ii start ID")
    item = items[tr.resolve_id(items, args[0])]
    known = tr.branches_for(ctx.repo, item)
    branch = known[0] if known else f"{item.id}-{slug(item.title)}".rstrip("-")
    switch_to(ctx, branch)

    def started(text: str) -> str:
        text = tr.with_field(text, "status", store.settings.start)
        return tr.with_link(text, "ref", f"branch:{branch}")

    message = f"start {item.id} on {branch}"
    item = tr.edit(store, item, started, message, author=ctx.author, time=ctx.time)
    return {"action": "start", "branch": branch, "item": item_of(ctx, item)}


def do_check(ctx: Context, store: Store, items: Items, args: list[str]) -> Result:
    found = tr.problems(items, store.settings)
    if found:
        raise CliError(f"{len(found)} problem(s):\n" + "\n".join(found))
    return {"action": "check", "ok": True, "items": len(items)}


def do_export(ctx: Context, store: Store, items: Items, args: list[str]) -> Result:
    target, *ids = args or ["-"]
    chosen = [items[tr.resolve_id(items, i)] for i in ids] or list(items.values())
    text = tr.export(chosen)
    if target == "-":
        return {"action": "export", "file": "-", "items": len(chosen), "text": text}
    (ctx.cwd / target).write_text(text)
    return {"action": "export", "file": target, "items": len(chosen), "text": None}


def do_import(ctx: Context, store: Store, items: Items, args: list[str]) -> Result:
    require(len(args) == 1, "usage: ii import FILE")
    try:
        text = (ctx.cwd / args[0]).read_text()
    except OSError as error:
        raise CliError(f"can't read {args[0]}: {error.strerror}") from None
    result = tr.import_items(store, text, author=ctx.author, time=ctx.time)
    imported = [
        {"was": old, "id": new, "file": where(ctx, store.items_dir / f"{new}.md") if new else None}
        for old, new in result.items()
    ]
    return {"action": "import", "items": imported}


def import_line(i: dict) -> str:
    if i["id"] is None:
        return f"already here: {i['was']}"
    was = f"  (was {i['was']})" if i["id"] != i["was"] else ""
    return i["file"] + was


def forward(store: Store, argv: list[str]) -> Result:
    """Runs an ff command in .ii, which journals it there and shows its
    own result."""
    from ff.cli import main

    if main(["-C", str(store.repo.root), *argv]) != 0:
        raise CliError(f"(that ran in {tr.STORE})")
    return None


HANDLERS = {
    "new": do_new, "list": do_list, "show": do_show, "close": do_close,
    "start": do_start, "check": do_check, "export": do_export, "import": do_import,
}  # fmt: skip


HUMAN_LINES = {
    "init": lambda r: [f"{r['store']}  issue tracker {r['how']}"],
    "new": lambda r: [r["item"]["file"]],
    "list": lambda r: (
        [line(i) for i in r["items"]]
        or ["nothing open" if r["any"] else "no items yet: ii new TITLE"]
    ),
    "show": show_lines,
    "close": lambda r: [line(i) for i in r["items"]],
    "start": lambda r: [f"on branch {r['branch']}", line(r["item"])],
    "check": lambda r: [f"ok: {r['items']} item(s)"],
    "export": lambda r: (
        r["text"].splitlines() if r["text"] is not None
        else [f"exported {r['items']} item(s) to {r['file']}"]
    ),
    "import": lambda r: [import_line(i) for i in r["items"]],
}
"""Each action's result as lines."""

SCRIPT_LINES = {
    "init": lambda r: [r["store"]],
    "new": lambda r: [r["item"]["file"]],
    "list": lambda r: [i["file"] for i in r["items"]],
    "show": lambda r: [r["item"]["file"]],
    "close": lambda r: [i["file"] for i in r["items"]],
    "start": lambda r: [r["branch"]],
    "check": lambda r: [str(r["items"])],
    "export": lambda r: HUMAN_LINES["export"](r) if r["text"] is not None else [r["file"]],
    "import": lambda r: [i["file"] for i in r["items"] if i["file"]],
}
"""Each action's result as its least lines: the files it's about."""


def lines_by_action(table: dict):
    return lambda r: [] if r is None else table[r["action"]](r)


def run(ctx: Context) -> Result:
    action, args = ctx.args.action or "list", list(ctx.args.args)
    if action == "init":
        _, how = tr.init_store(ctx.repo, author=ctx.author, time=ctx.time)
        return {"action": "init", "store": where(ctx, tr.store_path(ctx.repo)), "how": how}
    store = tr.require_store(ctx.repo)
    tr.save_edits(store, author=ctx.author, time=ctx.time)  # your edits, first
    if action in HANDLERS:
        return HANDLERS[action](ctx, store, tr.load_items(store), args)
    return forward(store, [action, *args])


def options(p) -> None:
    p.add_argument("action", nargs="?", help="an action, or an ff command for .ii")
    p.add_argument("args", nargs=argparse.REMAINDER)
    p.add_argument("-t", "--template", help="new: the template (default: issue)")
    p.add_argument("-a", "--all", action="store_true", help="list: finished too")
    p.epilog = USAGE
    p.formatter_class = argparse.RawDescriptionHelpFormatter


# ===================================================================
# Completion
# ===================================================================


def store_of(c: Completion) -> Store | None:
    return tr.open_store(c.repo) if c.repo is not None else None


def complete_args(c: Completion) -> list[str]:
    """Ids for show, close, start, export; paths for list and import."""
    action = c.words[1] if len(c.words) > 1 else "list"
    if action in ("list", "import") or (action == "export" and len(c.words) == 2):
        return comp.paths(c)
    store = store_of(c)
    if store is None or action not in ("show", "close", "start", "export"):
        return []
    items = tr.load_items(store)
    if action in ("close", "start"):
        return sorted(i.id for i in tr.active(items, store.settings))
    return sorted(items)


def complete_template(c: Completion) -> list[str]:
    store = store_of(c)
    return list(tr.templates(store)) if store else []


COMMANDS = [
    Command(
        "issues",
        "the issue tracker in .ii: items are files (also: ii)",
        run,
        options,
        human_lines=lines_by_action(HUMAN_LINES),
        script_lines=lines_by_action(SCRIPT_LINES),
        effect=effect,
        complete={
            "action": lambda c: [*ACTIONS, "log", "sync", "remote"],
            "args": complete_args,
            "template": complete_template,
        },
    ),
]
