"""`cit issue` and `cit req`: the issue tracker in .ii (see tracker.py).

    cit issue init                          start it (declares the store domain)
    cit issue new "Parser crashes" --template bug --depends i-77aa
    cit req new "Inputs are validated"      a requirement
    cit issue link i-3f9a parent r-1a2b     attach an issue to a requirement
    cit issue list --tree                   unfinished items, by parent
    cit issue start i-3f9a                  a branch for it; status active
    cit commit -m "fix it" --issue i-3f9a   (completes active issues)

`cit req` is `cit issue` with requirements as the default kind.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from conflux.vcs import commands as cmd
from conflux.vcs import completers as comp
from conflux.vcs import graph
from conflux.vcs import tracker as tr
from conflux.vcs.plugin import (
    CliError,
    Command,
    Completer,
    Completion,
    Context,
    require,
    short,
)
from conflux.vcs.repo import Repo, head_commit, point_head, read_ref
from conflux.vcs.tracker import Item, ItemId, Store

USAGE = """usage: cit issue ACTION ...
  init                                 start the tracker in .ii
  new TITLE [--kind K] [--template T] [--parent ID] [--depends ID] [--label L]
            [--set FIELD=VALUE] [--body TEXT]
  list [PATH...] [--all] [--kind K] [--status S] [--label L] [--tree]
       [--ready] [--blocked]          unfinished items (PATH: items about it)
  show ID                              fields, links, children, commits, body
  set ID FIELD=VALUE...                status=closed, title=..., priority=high
  close ID... | reopen ID...
  link ID LINK TARGET... | unlink ID LINK TARGET...
                                       LINK: parent, depends, relates, ref, label
                                       TARGET: an item, commit:REV, branch:NAME,
                                       path:PATH, domain:NAME, or a word
  deps ID                              what it waits on, and what waits on it
  start ID                             a branch for it, made current; status active
  rm ID...
  export [FILE] [ID...]                as JSON (default: stdout)
  import FILE                          from an export (or a JSON list)
  templates | config | check"""

ACTIONS = [
    "list", "new", "show", "set", "close", "reopen", "link", "unlink",
    "deps", "start", "rm", "export", "import", "templates", "config", "check", "init",
]  # fmt: skip

WRITES_OUTSIDE = ("init", "start")  # change the project, not just .ii


def action_of(argv: list[str]) -> str | None:
    """The action word: the first argument after the command that isn't
    an option or an option's value (approximately: options come later)."""
    words = [a for a in argv[1:] if not a.startswith("-")]
    return words[0] if words else None


def effect(argv: list[str]) -> str:
    """Only init and start change the project; the rest change .ii, whose
    history is its own, so the project's journal needn't replay them."""
    return "writes" if action_of(argv) in WRITES_OUTSIDE else "reads"


# ===================================================================
# Showing items
# ===================================================================


def label_text(item: Item) -> str:
    labels = item.linked("label")
    return f"  [{', '.join(labels)}]" if labels else ""


def progress_text(items, config, item: Item) -> str:
    done, total = tr.progress(items, config, item.id)
    return f"  ({done}/{total} done)" if total else ""


def item_line(items, config, item: Item, indent: int = 0) -> str:
    return (
        f"{'  ' * indent}{item.id:<9} {item.status:<9} {item.title}"
        f"{label_text(item)}{progress_text(items, config, item)}"
    )


def tree_lines(items, config, shown: list[ItemId]) -> list[str]:
    """Items under their parents (an item with several shown parents
    appears under each); roots are shown items with no shown parent."""
    keep, all_edges = set(shown), tr.edges(items)
    roots = [i for i in shown if not set(graph.targets(all_edges, i, "parent")) & keep]
    lines = []

    def visit(node: ItemId, depth: int, path: set[ItemId]) -> None:
        lines.append(item_line(items, config, items[node], depth))
        for child in sorted(graph.sources(all_edges, node, "parent")):
            if child in keep and child not in path:
                visit(child, depth + 1, path | {child})

    for root in roots:
        visit(root, 0, {root})
    return lines


def ref_line(items: Mapping[ItemId, Item], target: str) -> str:
    item = items.get(target)
    return f"{target}  {item.title} ({item.status})" if item else target


def section(name: str, values: list[str]) -> list[str]:
    return [
        f"{name + ':':<10}{v}" if n == 0 else f"{'':<10}{v}"
        for n, v in enumerate(values)
    ]


def show_lines(project: Repo, store: Store, items, item: Item) -> list[str]:
    config, all_edges = store.config, tr.edges(items)
    extra = {k: v for k, v in item.fields.items() if k not in tr.FIRST_FIELDS}
    lines = [
        f"{item.id}  {item.title}",
        f"kind: {item.kind}   status: {item.status}   author: "
        f"{item.fields.get('author', '')}   created: {item.fields.get('created', '')}",
        *[f"{k}: {v}" for k, v in sorted(extra.items())],
        *[
            f"warning: {k} was set twice (a merge): set it again"
            for k in item.conflicts
        ],
    ]
    for rel in config.links:
        if rel != "label":
            lines += section(rel, [ref_line(items, t) for t in item.linked(rel)])
    lines += section(
        "children", [ref_line(items, c) for c in tr.children(items, item.id)]
    )
    lines += section(
        "blocks",
        [ref_line(items, b) for b in graph.sources(all_edges, item.id, "depends")],
    )
    lines += section(
        "labels", [", ".join(item.linked("label"))] if item.linked("label") else []
    )
    lines += section("branches", tr.branches_for(project, item))
    lines += section(
        "commits",
        [
            f"{short(oid)} {c.message.splitlines()[0] if c.message else ''}"
            for oid, c in tr.commits_for(project, item)
        ],
    )
    return lines + (
        [""] + item.body.rstrip("\n").splitlines() if item.body.strip() else []
    )


def deps_lines(store: Store, items, item_id: ItemId) -> list[str]:
    done, all_edges = tr.is_done(items, store.config), tr.edges(items)

    def mark(node: str) -> str:
        return "[x]" if done(node) else "[ ]"

    lines = [item_line(items, store.config, items[item_id]), "waits on:"]
    needs = list(graph.walk(all_edges, item_id, "depends"))
    lines += [f"{'  ' * d}{mark(n)} {ref_line(items, n)}" for n, d in needs] or [
        "  nothing"
    ]
    lines.append("waited on by:")
    blocks = list(graph.walk(all_edges, item_id, "depends", reverse=True))
    lines += [f"{'  ' * d}{mark(n)} {ref_line(items, n)}" for n, d in blocks] or [
        "  nothing"
    ]
    return lines


# ===================================================================
# Actions
# ===================================================================


def assignments(texts: Iterable[str]) -> dict[str, str]:
    """FIELD=VALUE words as a dict (an empty VALUE removes the field)."""
    found = {}
    for text in texts:
        name, sep, value = text.partition("=")
        require(bool(sep and name), f"expected FIELD=VALUE, got {text!r}")
        found[name] = value
    return found


def save(ctx: Context, store: Store, changed, message: str, removed=()) -> None:
    tr.save(store, changed, message, author=ctx.author, time=ctx.time, removed=removed)


def first(ctx: Context, items, usage: str = USAGE) -> Item:
    require(bool(ctx.args.args), usage)
    return items[tr.resolve_id(items, ctx.args.args[0])]


def ref_of(ctx: Context, target: str) -> str:
    return tr.normalize_ref(ctx.repo, target, ctx.path)


def do_new(ctx: Context, store: Store, items) -> None:
    a = ctx.args
    require(bool(a.args), "usage: cit issue new TITLE [options]")
    title = " ".join(a.args)
    texts = tr.templates(store)
    kind = a.kind or (None if a.template else ctx_default_kind(ctx))
    if a.template:
        require(
            a.template in texts,
            f"no template {a.template!r}; templates: {', '.join(texts)}",
        )
    spec = store.config.kinds.get(kind or "issue")
    # A kind's own template if there is one (its name by default), else none.
    template = texts.get(a.template or (spec.template if spec else ""), "")
    item = tr.new_item(
        store.config, kind=kind, title=title, author=ctx.author, time=ctx.time,
        template=template, fields=assignments(a.set or []), taken=items,
    )  # fmt: skip
    if a.body:
        item = tr.Item(item.id, item.fields, item.links, a.body.replace("\\n", "\n"))
    pairs = [("parent", t) for t in a.parent or []] + [
        ("depends", t) for t in a.depends or []
    ]
    pairs = [(rel, tr.resolve_id(items, t)) for rel, t in pairs]
    pairs += [("label", label) for label in a.label or []]
    item = tr.with_links(items, store.config, item, pairs)
    save(ctx, store, item, f"new {item.id}: {item.title}")
    print(item.id)


def selected(ctx: Context, store: Store, items) -> list[ItemId]:
    a, config = ctx.args, store.config
    pool = list(items) if a.all else [i.id for i in tr.active(items, config)]
    if a.ready:
        pool = [i for i in tr.ready(items, config) if i in pool]
    if a.blocked:
        pool = [i for i in tr.blocked(items, config) if i in pool]
    if a.kind:
        pool = [i for i in pool if items[i].kind == a.kind]
    if a.status:
        pool = [i for i in pool if items[i].status == a.status]
    for label in a.label or []:
        pool = [i for i in pool if label in items[i].linked("label")]
    if a.args:
        near = {i for p in a.args for i in tr.about_path(items, ctx.path(p))}
        pool = [i for i in pool if i in near]
    return sorted(
        pool, key=lambda i: (items[i].kind, items[i].fields.get("created", ""), i)
    )


def do_list(ctx: Context, store: Store, items) -> None:
    shown = selected(ctx, store, items)
    if not shown:
        print("no items" if not items else "nothing to show (--all for finished items)")
        return
    if ctx.args.tree:
        print("\n".join(tree_lines(items, store.config, shown)))
        return
    blocked = tr.blocked(items, store.config) if ctx.args.blocked else {}
    for i in shown:
        waiting = f"  (waits on {', '.join(blocked[i])})" if i in blocked else ""
        print(item_line(items, store.config, items[i]) + waiting)


def do_set(ctx: Context, store: Store, items) -> None:
    item = first(ctx, items, "usage: cit issue set ID FIELD=VALUE...")
    values = assignments(ctx.args.args[1:] + (ctx.args.set or []))
    require(bool(values), "usage: cit issue set ID FIELD=VALUE...")
    changed = tr.set_fields(item, store.config, values)
    save(
        ctx,
        store,
        changed,
        f"set {item.id}: " + ", ".join(f"{k}={v}" for k, v in values.items()),
    )
    print(item_line(items, store.config, changed))


def do_status(ctx: Context, store: Store, items, closing: bool) -> None:
    require(
        bool(ctx.args.args),
        f"usage: cit issue {'close' if closing else 'reopen'} ID...",
    )
    changed = []
    for text in ctx.args.args:
        item = items[tr.resolve_id(items, text)]
        spec = store.config.kind(item.kind)
        status = spec.done[0] if closing else spec.statuses[0]
        changed.append(tr.set_fields(item, store.config, {"status": status}))
    verb = "close" if closing else "reopen"
    save(ctx, store, changed, f"{verb} " + ", ".join(i.id for i in changed))
    for item in changed:
        print(item_line(items, store.config, item))


def do_link(ctx: Context, store: Store, items, adding: bool) -> None:
    usage = f"usage: cit issue {'link' if adding else 'unlink'} ID LINK TARGET..."
    require(len(ctx.args.args) >= 3, usage)
    item = first(ctx, items, usage)
    rel, raw = ctx.args.args[1], ctx.args.args[2:]
    spec = store.config.links.get(rel)
    words = spec is not None and spec.to == "words"
    targets = [
        t if words else ref_of(ctx, t) if tr.is_ref(t) else tr.resolve_id(items, t)
        for t in raw
    ]
    changed = (
        tr.link(items, store.config, item, rel, targets)
        if adding
        else tr.unlink(item, rel, targets)
    )
    verb = "link" if adding else "unlink"
    save(ctx, store, changed, f"{verb} {item.id} {rel} {' '.join(targets)}")
    print(f"{item.id} {rel if adding else 'no longer ' + rel}: {', '.join(targets)}")


def slug(title: str) -> str:
    words = "".join(c if c.isalnum() else " " for c in title.lower()).split()
    out = ""
    for word in words:
        if len(out) + len(word) + 1 > 30:
            break
        out = f"{out}-{word}" if out else word
    return out


def do_start(ctx: Context, store: Store, items) -> None:
    item = first(ctx, items, "usage: cit issue start ID")
    project = ctx.repo
    existing = tr.branches_for(project, item)
    name = existing[0] if existing else f"{item.id}-{slug(item.title)}".rstrip("-")
    if read_ref(project, f"refs/heads/{name}"):
        cmd.checkout(project, name)
    else:
        if head_commit(project) is not None:
            cmd.create_branch(project, name)  # at HEAD: the files stay as they are
        point_head(project, branch=name)
    spec = store.config.kind(item.kind)
    changed = tr.link(items, store.config, item, "ref", [f"branch:{name}"])
    if spec.start:
        changed = tr.set_fields(changed, store.config, {"status": spec.start})
    if changed != item:
        save(ctx, store, changed, f"start {item.id} on {name}")
    print(f"on branch {name}; {item.id} is {changed.status}")


def do_rm(ctx: Context, store: Store, items) -> None:
    require(bool(ctx.args.args), "usage: cit issue rm ID...")
    gone = [tr.resolve_id(items, t) for t in ctx.args.args]
    linked_to = [
        f"{i.id} {rel} {t}"
        for i in items.values() if i.id not in gone
        for rel, t in i.links if t in gone
    ]  # fmt: skip
    if linked_to:
        raise CliError("still linked: " + "; ".join(linked_to) + " (unlink them first)")
    save(ctx, store, [], "rm " + ", ".join(gone), removed=gone)
    print("removed: " + ", ".join(gone))


def do_export(ctx: Context, store: Store, items) -> None:
    target, *ids = ctx.args.args or ["-"]
    chosen = (
        [items[tr.resolve_id(items, i)] for i in ids] if ids else list(items.values())
    )
    text = tr.export(chosen)
    if target == "-":
        sys.stdout.write(text)
        return
    (ctx.cwd / Path(target).expanduser()).write_text(text)
    print(f"exported {len(chosen)} item(s) to {target}")


def do_import(ctx: Context, store: Store, items) -> None:
    require(len(ctx.args.args) == 1, "usage: cit issue import FILE")
    source = ctx.cwd / Path(ctx.args.args[0]).expanduser()
    try:
        text = source.read_text()
    except OSError as error:
        raise CliError(f"can't read {ctx.args.args[0]}: {error.strerror}") from None
    new, ids = tr.import_items(
        text, items, store.config, author=ctx.author, time=ctx.time
    )
    if new:
        save(ctx, store, new, f"import {len(new)} item(s) from {source.name}")
    renamed = {old: n for old, n in ids.items() if old != n and old}
    print(
        f"imported {len(new)} item(s)"
        + (f", {len(ids) - len(new)} already here" if len(ids) > len(new) else "")
    )
    for old, n in renamed.items():
        print(f"  {old} is now {n}")


def do_templates(ctx: Context, store: Store, items) -> None:
    for name, text in tr.templates(store).items():
        first_line = next((l for l in text.splitlines() if l.strip()), "(empty)")
        print(f"{name:<14} {first_line}")
    print(f"(add your own in {tr.STORE}/{tr.TEMPLATES}/NAME.md)")


def do_config(ctx: Context, store: Store, items) -> None:
    print(json.dumps(tr.read_settings(store.repo.root), indent=2))
    print(f"(change it in {tr.STORE}/{tr.CONFIG_FILE}; your settings go over these)")


def do_check(ctx: Context, store: Store, items) -> None:
    found = tr.problems(items, store.config)
    if found:
        raise CliError(f"{len(found)} problem(s):\n" + "\n".join(found))
    print(f"ok: {len(items)} item(s)")


def ctx_default_kind(ctx: Context) -> str | None:
    return getattr(ctx.args, "default_kind", None)


def run_tracker(ctx: Context) -> None:
    a = ctx.args
    action = a.action or "list"
    if action == "init":
        _, how = tr.init_store(ctx.repo, author=ctx.author, time=ctx.time)
        print(f"issue tracker {how}: {tr.store_path(ctx.repo)}")
        return
    store = tr.require_store(ctx.repo)
    items = tr.load_items(store)
    if a.kind is None and ctx_default_kind(ctx) and action == "list":
        a.kind = ctx_default_kind(ctx)
    if action in ("show", "deps"):
        item = first(ctx, items, f"usage: cit issue {action} ID")
        lines = (
            show_lines(ctx.repo, store, items, item)
            if action == "show"
            else deps_lines(store, items, item.id)
        )
        print("\n".join(lines))
        return
    handlers = {
        "new": do_new, "list": do_list, "set": do_set, "start": do_start,
        "rm": do_rm, "export": do_export, "import": do_import,
        "templates": do_templates, "config": do_config, "check": do_check,
        "close": lambda c, s, i: do_status(c, s, i, True),
        "reopen": lambda c, s, i: do_status(c, s, i, False),
        "link": lambda c, s, i: do_link(c, s, i, True),
        "unlink": lambda c, s, i: do_link(c, s, i, False),
    }  # fmt: skip
    handlers[action](ctx, store, items)


def as_requirements(ctx: Context) -> None:
    ctx.args.default_kind = "requirement"
    run_tracker(ctx)


def tracker_options(p) -> None:
    p.add_argument("action", nargs="?", choices=ACTIONS)
    p.add_argument("args", nargs="*", help="see cit issue -h")
    p.add_argument("--kind", help="issue, requirement, or a configured kind")
    p.add_argument("--template", help="see cit issue templates")
    p.add_argument("--parent", action="append", help="new: part of this item")
    p.add_argument("--depends", action="append", help="new: needs this item first")
    p.add_argument("--label", action="append", help="new: tag; list: only these")
    p.add_argument("--set", action="append", metavar="FIELD=VALUE")
    p.add_argument("--body", help="new: the text (\\n for new lines)")
    p.add_argument("--status", help="list: only this status")
    p.add_argument("--all", action="store_true", help="list: finished items too")
    p.add_argument("--tree", action="store_true", help="list: under their parents")
    p.add_argument("--ready", action="store_true", help="list: nothing they wait on")
    p.add_argument("--blocked", action="store_true", help="list: waiting on others")
    p.epilog = USAGE
    p.formatter_class = argparse.RawDescriptionHelpFormatter


# ===================================================================
# Completion
# ===================================================================


def loaded(c: Completion) -> tuple[Store, dict[ItemId, Item]] | None:
    store = tr.open_store(c.repo) if c.repo is not None else None
    return (store, tr.load_items(store)) if store else None


def complete_ids(c: Completion, every: bool = False) -> list[str]:
    found = loaded(c)
    if found is None:
        return []
    store, items = found
    return (
        sorted(items) if every else sorted(i.id for i in tr.active(items, store.config))
    )


def complete_args(c: Completion) -> list[str]:
    """By action and position: ids, link names, targets, FIELD=VALUE."""
    action, done = (c.words[1] if len(c.words) > 1 else None), len(c.words) - 2
    found = loaded(c)
    if action in ("list", "import") or (action == "export" and done == 0):
        return comp.paths(c)
    if found is None or action in (None, "new", "templates", "config", "check", "init"):
        return []
    store, items = found
    active = sorted(i.id for i in tr.active(items, store.config))
    if done == 0 or action in ("close", "rm", "export"):
        return (
            sorted(items)
            if action in ("show", "deps", "reopen", "rm", "export", "set")
            else active
        )
    if action == "set":
        return field_values(store, items, items.get(c.words[2]))
    if action in ("link", "unlink") and done == 1:
        return list(store.config.links)
    if action in ("link", "unlink"):
        return link_targets(c, store, items, c.words[3])
    return []


def field_values(store: Store, items, item: Item | None) -> list[str]:
    kind = item.kind if item else "issue"
    spec = store.config.kinds.get(kind)
    statuses = [
        f"status={s}" for s in (spec.statuses if spec else store.config.statuses)
    ]
    fields = store.config.fields_of(kind)
    choices = [f"{n}={v}" for n, f in fields.items() for v in (f.choices or ())]
    free = [f"{n}=" for n, f in fields.items() if not f.choices]
    return [*statuses, "title=", *choices, *free]


def link_targets(c: Completion, store: Store, items, rel: str) -> list[str]:
    spec = store.config.links.get(rel)
    if spec is None:
        return []
    if spec.to == "words":
        return sorted({t for i in items.values() for t in i.linked(rel)})
    ids = sorted(items) if spec.to in ("items", "any") else []
    if spec.to == "items":
        return ids
    if c.prefix.startswith("path:"):
        inner = Completion(c.repo, c.cwd, c.prefix[5:], c.words)
        return [f"path:{p}" for p in comp.paths(inner)]
    branches = [f"branch:{b}" for b in comp.branches(c)]
    return [*ids, *branches, "commit:", "path:", "domain:"]


def complete_labels(c: Completion) -> list[str]:
    found = loaded(c)
    return (
        sorted({t for i in found[1].values() for t in i.linked("label")})
        if found
        else []
    )


def complete_option(
    pick: Callable[[Store, dict[ItemId, Item]], list[str]],
) -> Completer:
    """A completer from a function of the store and its items."""

    def complete(c: Completion) -> list[str]:
        found = loaded(c)
        return pick(*found) if found else []

    return complete


TRACKER_COMPLETERS = {
    "args": complete_args,
    "kind": complete_option(lambda s, i: list(s.config.kinds)),
    "template": complete_option(lambda s, i: list(tr.templates(s))),
    "status": complete_option(lambda s, i: s.config.statuses),
    "parent": complete_ids,
    "depends": complete_ids,
    "label": complete_labels,
    "set": complete_option(lambda s, i: field_values(s, i, None)),
}

COMMANDS = [
    Command(
        "issue",
        "track issues, requirements, and their dependencies (in .ii)",
        run_tracker,
        tracker_options,
        effect=effect,
        complete=TRACKER_COMPLETERS,
    ),
    Command(
        "req",
        "cit issue, for requirements",
        as_requirements,
        tracker_options,
        effect=effect,
        complete=TRACKER_COMPLETERS,
    ),
]
