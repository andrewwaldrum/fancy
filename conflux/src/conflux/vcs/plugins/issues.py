"""`cit issues` (or just `ii`): the issue tracker in .ii (see tracker.py).

Items are files: `new` makes one from a template and prints its path; edit
it to change anything. Every line shown starts with the item's file.

    ii new "Parser crashes"              .ii/items/i-3f9a2c.md
    ii new -t requirement "Validated"    .ii/items/r-1a2b3c.md
    ii                                   unfinished items
    ii show i-3f      ii close i-3f      ii start i-3f (a branch for it)

Any other word is a cit command run in .ii, which is a repository of its
own: `ii log`, `ii remote add origin ../shared/.ii`, `ii sync origin`.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from conflux.vcs import commands as cmd
from conflux.vcs import completers as comp
from conflux.vcs import tracker as tr
from conflux.vcs.plugin import CliError, Command, Completion, Context, require, short
from conflux.vcs.repo import head_commit, point_head, read_ref
from conflux.vcs.tracker import Item, Items, Store

USAGE = """\
  ii [list] [-a] [PATH...]        unfinished items (-a: all; PATH: about it)
  ii new [-t TEMPLATE] TITLE      make one from .ii/templates/; prints its file
  ii show ID                      its file, then children, blockers, commits
  ii close ID...                  status: closed
  ii start ID                     a branch for it, made current; status: active
  ii check                        links to nothing, cycles, merge leftovers
  ii export [FILE] [ID...]        ii import FILE
  ii init                         start the tracker
  ii CIT-COMMAND ...              any other cit command, run in .ii

Edit an item's file to change it: title, status, and links, one per line:
  parent: r-1a2b3c    depends: i-77aa00    ref: path:src/parser.py
  ref: branch:fix     ref: commit:5ff4aa65  label: bug
cit issues ... is the same as ii ..."""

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
# Lines: each starts with the item's file
# ===================================================================


def where(ctx: Context, path: Path) -> str:
    """A path as seen from where cit runs: clickable, and easy to open."""
    return os.path.relpath(path, ctx.cwd)


def line(ctx: Context, item: Item, note: str = "") -> str:
    return f"{where(ctx, item.path)}  {item.status:<8} {item.title}{note}"


def section(ctx: Context, items: Items, ids: list[str], heading: str) -> list[str]:
    shown = [f"  {line(ctx, items[i])}" for i in ids if i in items]
    return [heading, *shown] if shown else []


# ===================================================================
# Actions
# ===================================================================


def take(args: list[str], *names: str) -> tuple[str | None, list[str]]:
    """An option's value out of the words (they arrive unparsed)."""
    for n, word in enumerate(args[:-1]):
        if word in names:
            return args[n + 1], args[:n] + args[n + 2 :]
    return None, args


def do_new(ctx: Context, store: Store, items: Items, args: list[str]) -> None:
    template, words = take(args, "-t", "--template")
    require(bool(words), "usage: ii new [-t TEMPLATE] TITLE")
    template = template or ctx.args.template or "issue"
    title = " ".join(words)
    item = tr.new_item(store, title, template, author=ctx.author, time=ctx.time)
    print(where(ctx, item.path))


def order(item: Item) -> tuple[str, str, str]:
    return item.fields.get("kind", ""), item.fields.get("created", ""), item.id


def do_list(ctx: Context, store: Store, items: Items, args: list[str]) -> None:
    every = ctx.args.all or bool({"-a", "--all"} & set(args))
    paths = [a for a in args if not a.startswith("-")]
    shown = list(items.values()) if every else tr.active(items, store.settings)
    if paths:
        near = {i for p in paths for i in tr.about_path(items, ctx.path(p))}
        shown = [i for i in shown if i.id in near]
    if not shown:
        print("nothing open" if items else "no items yet: ii new TITLE")
    for item in sorted(shown, key=order):
        waits = tr.waiting_on(items, store.settings, item.id)
        print(line(ctx, item, f"  (waits on {', '.join(waits)})" if waits else ""))


def do_show(ctx: Context, store: Store, items: Items, args: list[str]) -> None:
    require(len(args) == 1, "usage: ii show ID")
    item = items[tr.resolve_id(items, args[0])]
    blocks = [
        e.source for e in tr.edges(items) if e.rel == "depends" and e.target == item.id
    ]
    branches = tr.branches_for(ctx.repo, item)
    commits = [
        f"  {short(oid)} {c.message.splitlines()[0] if c.message else ''}"
        for oid, c in tr.commits_for(ctx.repo, item)
    ]
    out = [
        where(ctx, item.path),
        "",
        item.path.read_text().rstrip(),
        "",
        *section(ctx, items, tr.children(items, item.id), "children:"),
        *section(
            ctx, items, tr.waiting_on(items, store.settings, item.id), "waits on:"
        ),
        *section(ctx, items, blocks, "blocks:"),
        *(["branches:", *(f"  {b}" for b in branches)] if branches else []),
        *(["commits:", *commits] if commits else []),
    ]
    print("\n".join(out).rstrip())


def do_close(ctx: Context, store: Store, items: Items, args: list[str]) -> None:
    require(bool(args), "usage: ii close ID...")
    status = store.settings.close
    for text in args:
        item = items[tr.resolve_id(items, text)]
        closed = tr.edit(
            store,
            item,
            lambda t: tr.with_field(t, "status", status),
            f"close {item.id}",
            author=ctx.author,
            time=ctx.time,
        )
        print(line(ctx, closed))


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


def do_start(ctx: Context, store: Store, items: Items, args: list[str]) -> None:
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
    print(f"on branch {branch}")
    print(line(ctx, item))


def do_check(ctx: Context, store: Store, items: Items, args: list[str]) -> None:
    found = tr.problems(items, store.settings)
    if found:
        raise CliError(f"{len(found)} problem(s):\n" + "\n".join(found))
    print(f"ok: {len(items)} item(s)")


def do_export(ctx: Context, store: Store, items: Items, args: list[str]) -> None:
    target, *ids = args or ["-"]
    chosen = [items[tr.resolve_id(items, i)] for i in ids] or list(items.values())
    text = tr.export(chosen)
    if target == "-":
        sys.stdout.write(text)
        return
    (ctx.cwd / target).write_text(text)
    print(f"exported {len(chosen)} item(s) to {target}")


def do_import(ctx: Context, store: Store, items: Items, args: list[str]) -> None:
    require(len(args) == 1, "usage: ii import FILE")
    try:
        text = (ctx.cwd / args[0]).read_text()
    except OSError as error:
        raise CliError(f"can't read {args[0]}: {error.strerror}") from None
    result = tr.import_items(store, text, author=ctx.author, time=ctx.time)
    for old, new in result.items():
        if new is None:
            print(f"already here: {old}")
        else:
            was = f"  (was {old})" if new != old else ""
            print(where(ctx, store.items_dir / f"{new}.md") + was)


def forward(store: Store, argv: list[str]) -> None:
    """Runs a cit command in .ii, which journals it there."""
    from conflux.vcs.cli import main

    if main(["-C", str(store.repo.root), *argv]) != 0:
        raise CliError(f"(that ran in {tr.STORE})")


HANDLERS = {
    "new": do_new, "list": do_list, "show": do_show, "close": do_close,
    "start": do_start, "check": do_check, "export": do_export, "import": do_import,
}  # fmt: skip


def run(ctx: Context) -> None:
    action, args = ctx.args.action or "list", list(ctx.args.args)
    if action == "init":
        _, how = tr.init_store(ctx.repo, author=ctx.author, time=ctx.time)
        print(f"{where(ctx, tr.store_path(ctx.repo))}  issue tracker {how}")
        return
    store = tr.require_store(ctx.repo)
    tr.save_edits(store, author=ctx.author, time=ctx.time)  # your edits, first
    if action in HANDLERS:
        HANDLERS[action](ctx, store, tr.load_items(store), args)
    else:
        forward(store, [action, *args])


def options(p) -> None:
    p.add_argument("action", nargs="?", help="an action, or a cit command for .ii")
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
        effect=effect,
        complete={
            "action": lambda c: [*ACTIONS, "log", "sync", "remote"],
            "args": complete_args,
            "template": complete_template,
        },
    ),
]
