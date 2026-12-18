"""The issue tracker: issues, requirements, and any kinds configuration
adds, kept in `.ii/` at the top of the project.

`.ii/` is a cit repository of its own, a store domain of the project (see
domains.py): the project's commits skip it, like any nested repository,
so tracking work never touches the code's history. Every edit is a commit
in `.ii`, so the tracker has its own history, blame, and sync:

    cit -C .ii log                       # who changed what, when
    cit -C .ii remote add origin ../shared/.ii && cit -C .ii sync

While a command runs, the items are a plain dict in memory, read from:

    .ii/items/<id>.md        one file per item
    .ii/templates/<name>.md  templates for new items
    .ii/tracker.json         configuration over DEFAULTS (optional)

An item file is a header of `key: value` lines, a blank line, then the
body (Markdown):

    title: Parser crashes on empty input
    kind: issue
    status: open
    parent: r-1a2b3c
    depends: i-77aa00
    ref: path:src/parser.py
    label: bug

    It fails when ...

Links (parent, depends, ref, label, ...) are one value per line, so
concurrent additions in two clones both land when `.ii` merges. A field
(title, status, ...) given twice after a merge takes its last value and is
reported by `cit issue check`.

Items, links, and the dependency questions (what's blocked, what's ready,
what's in a cycle) are answered by graph.py over the links.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import commands as cmd
from . import domains as dom
from . import graph
from .history import walk
from .objects import Commit, Id
from .repo import (
    Repo,
    RepoError,
    init_repo,
    is_repo_dir,
    list_refs,
    locked,
    open_repo,
    resolve,
)

STORE = ".ii"
ITEMS = "items"
TEMPLATES = "templates"
CONFIG_FILE = "tracker.json"
DOMAIN = "issues"

ItemId = str
Ref = str  # an item id, "commit:<id>", "branch:<name>", "path:<path>", ...
Rel = str  # a link's name: parent, depends, ref, label, ...
FieldName = str

FIRST_FIELDS = ("title", "kind", "status", "author", "created")

DEFAULTS: dict[str, Any] = {
    "kinds": {
        "issue": {
            "prefix": "i",
            "statuses": ["open", "active", "closed"],
            "done": ["closed"],
            "start": "active",
        },
        "requirement": {
            "prefix": "r",
            "statuses": ["draft", "accepted", "met", "dropped"],
            "done": ["met", "dropped"],
            "start": "accepted",
            "parents": ["requirement"],
        },
    },
    "links": {
        "parent": {"to": "items", "acyclic": True, "help": "is part of"},
        "depends": {"to": "items", "acyclic": True, "help": "needs done first"},
        "relates": {"to": "any", "help": "is related to"},
        "ref": {"to": "refs", "help": "is about a commit, branch, path, ..."},
        "label": {"to": "words", "help": "a tag"},
    },
    "fields": {},
    "id_length": 6,
}

TEMPLATE_TEXT = {
    "issue": "",
    "bug": "label: bug\n\n## Steps\n\n## Expected\n\n## Actual\n",
    "requirement": "kind: requirement\n\n## Why\n\n## Done when\n",
}

PLACEHOLDER = re.compile(r"\{(title|author|date|id|kind)\}")


class TrackerError(RepoError):
    """A tracker edit or lookup that can't be done."""


# ===================================================================
# Configuration
# ===================================================================


@dataclass(frozen=True)
class FieldSpec:
    """A field items may have, beyond title, kind, and status.

    Attributes:
        name: Its name, as written in item headers.
        choices: The values it may take, or None for any.
        default: Its value in new items, if any.
    """

    name: FieldName
    choices: tuple[str, ...] | None = None
    default: str | None = None


@dataclass(frozen=True)
class KindSpec:
    """A kind of item.

    Attributes:
        name: The kind ("issue").
        prefix: Its ids start with this and a dash ("i-3f9a2c").
        statuses: Its statuses; the first is a new item's.
        done: The statuses that count as finished.
        start: The status `cit issue start` sets.
        parents: The kinds its parent may be, or None for any.
        template: The template new items of this kind use.
        fields: Fields for this kind only.
    """

    name: str
    prefix: str
    statuses: tuple[str, ...]
    done: tuple[str, ...]
    start: str | None = None
    parents: tuple[str, ...] | None = None
    template: str = ""
    fields: Mapping[FieldName, FieldSpec] = field(default_factory=dict)


@dataclass(frozen=True)
class LinkSpec:
    """A kind of link.

    Attributes:
        name: The link's name, as written in item headers.
        to: What it points to: "items", "refs" (commit:, branch:, path:,
            domain:, url:...), "any" of those, or "words" (free text).
        acyclic: Refuse links that close a cycle.
        help: What it means.
    """

    name: Rel
    to: str = "any"
    acyclic: bool = False
    help: str = ""


@dataclass(frozen=True)
class Config:
    kinds: Mapping[str, KindSpec]
    links: Mapping[Rel, LinkSpec]
    fields: Mapping[FieldName, FieldSpec]
    id_length: int = 6

    def kind(self, name: str) -> KindSpec:
        if name not in self.kinds:
            raise TrackerError(f"no kind {name!r}; kinds: {', '.join(self.kinds)}")
        return self.kinds[name]

    def fields_of(self, kind: str) -> dict[FieldName, FieldSpec]:
        spec = self.kinds.get(kind)
        return {**self.fields, **(spec.fields if spec else {})}

    @property
    def statuses(self) -> list[str]:
        return list(dict.fromkeys(s for k in self.kinds.values() for s in k.statuses))


def merged(base: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    """Configuration `over` laid on `base`: kinds, links, and fields merge
    by name (a kind's settings too; null removes one); the rest replace."""
    out = dict(base)
    for key, value in over.items():
        if key in ("kinds", "links", "fields") and isinstance(value, Mapping):
            table = dict(base.get(key, {}))
            for name, spec in value.items():
                if spec is None:
                    table.pop(name, None)
                else:
                    table[name] = {**table.get(name, {}), **spec}
            out[key] = table
        else:
            out[key] = value
    return out


def field_specs(table: Mapping[str, Any]) -> dict[FieldName, FieldSpec]:
    return {
        name: FieldSpec(
            name,
            tuple(spec["choices"]) if spec.get("choices") else None,
            spec.get("default"),
        )
        for name, spec in table.items()
    }


def config_of(raw: Mapping[str, Any]) -> Config:
    """A Config from merged settings.

    Raises:
        TrackerError: If they don't make sense.
    """
    try:
        kinds = {
            name: KindSpec(
                name,
                spec.get("prefix", name[:1]),
                tuple(spec["statuses"]),
                tuple(spec.get("done", spec["statuses"][-1:])),
                spec.get("start") if spec.get("start") in spec["statuses"] else None,
                tuple(spec["parents"]) if spec.get("parents") is not None else None,
                spec.get("template", name),
                field_specs(spec.get("fields", {})),
            )
            for name, spec in raw["kinds"].items()
        }
        links = {
            name: LinkSpec(
                name,
                spec.get("to", "any"),
                bool(spec.get("acyclic")),
                spec.get("help", ""),
            )
            for name, spec in raw["links"].items()
        }
        config = Config(
            kinds, links, field_specs(raw.get("fields", {})), int(raw["id_length"])
        )
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise TrackerError(f"{CONFIG_FILE}: {type(error).__name__}: {error}") from None
    for kind in kinds.values():
        if not kind.statuses or not set(kind.done) <= set(kind.statuses):
            raise TrackerError(f"{CONFIG_FILE}: kind {kind.name}: bad statuses")
    prefixes = [k.prefix for k in kinds.values()]
    if len(set(prefixes)) != len(prefixes):
        raise TrackerError(f"{CONFIG_FILE}: two kinds share a prefix")
    return config


# ===================================================================
# Items and their files
# ===================================================================


@dataclass(frozen=True)
class Item:
    """One issue, requirement, or other kind of item.

    Attributes:
        id: Its id ("i-3f9a2c").
        fields: title, kind, status, and any others, by name.
        links: (link name, target) pairs, in the order written.
        body: The text after the header.
        conflicts: Fields given more than once (after a merge).
    """

    id: ItemId
    fields: Mapping[FieldName, str] = field(default_factory=dict)
    links: tuple[tuple[Rel, Ref], ...] = ()
    body: str = ""
    conflicts: tuple[FieldName, ...] = ()

    @property
    def title(self) -> str:
        return self.fields.get("title", "")

    @property
    def kind(self) -> str:
        return self.fields.get("kind", "issue")

    @property
    def status(self) -> str:
        return self.fields.get("status", "")

    def linked(self, rel: Rel) -> list[Ref]:
        return [target for r, target in self.links if r == rel]


def parse_item(item_id: ItemId, text: str, rels: Iterable[Rel]) -> Item:
    """Reads an item file: header lines, a blank line, the body."""
    rels = set(rels)
    head, _, body = (
        text.partition("\n\n") if not text.startswith("\n") else ("", "", text[1:])
    )
    fields: dict[str, str] = {}
    links: list[tuple[str, str]] = []
    conflicts: list[str] = []
    for line in head.splitlines():
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not sep or not key:
            continue
        if key in rels:
            if (key, value) not in links:
                links.append((key, value))
        else:
            if key in fields and fields[key] != value and key not in conflicts:
                conflicts.append(key)
            fields[key] = value
    return Item(item_id, fields, tuple(links), body, tuple(conflicts))


def dump_item(item: Item, rels: Iterable[Rel]) -> str:
    """Writes an item file: fields (title, kind, status first), links in
    configuration order, a blank line, the body."""
    order = [*FIRST_FIELDS, *sorted(k for k in item.fields if k not in FIRST_FIELDS)]
    lines = [f"{k}: {item.fields[k]}" for k in order if item.fields.get(k)]
    rank = {rel: n for n, rel in enumerate(rels)}
    lines += [
        f"{rel}: {target}"
        for rel, target in sorted(item.links, key=lambda l: rank.get(l[0], len(rank)))
    ]
    body = item.body.strip("\n")
    return "\n".join(lines) + "\n" + (f"\n{body}\n" if body else "")


# ===================================================================
# The store
# ===================================================================


@dataclass(frozen=True)
class Store:
    """The tracker of a project.

    Attributes:
        repo: The `.ii` repository.
        config: Its configuration.
    """

    repo: Repo
    config: Config

    @property
    def items_dir(self) -> Path:
        return self.repo.root / ITEMS

    @property
    def templates_dir(self) -> Path:
        return self.repo.root / TEMPLATES


def store_path(project: Repo) -> Path:
    return project.root / STORE


def read_settings(root: Path) -> dict[str, Any]:
    """DEFAULTS with the store's tracker.json laid over them."""
    path = root / CONFIG_FILE
    try:
        over = json.loads(path.read_text()) if path.is_file() else {}
    except ValueError as error:
        raise TrackerError(f"{CONFIG_FILE}: {error}") from None
    return merged(DEFAULTS, over)


def open_store(project: Repo) -> Store | None:
    """The project's tracker, or None if it has none."""
    path = store_path(project)
    if not is_repo_dir(path):
        return None
    return Store(open_repo(path), config_of(read_settings(path)))


def require_store(project: Repo) -> Store:
    store = open_store(project)
    if store is None:
        raise TrackerError("no issue tracker here (start one: cit issue init)")
    return store


def store_domain(project: Repo) -> dom.Domain | None:
    """The store domain declared for .ii, if any."""
    found = [
        d for d in cmd.read_domains(project) if d.kind == "store" and d.path == STORE
    ]
    return found[0] if found else None


def declare(project: Repo) -> bool:
    """Declares .ii as a store domain of the project, unless it is.
    Returns whether it was added."""
    if store_domain(project) is not None:
        return False
    names = {d.name for d in cmd.read_domains(project)}
    name = DOMAIN if DOMAIN not in names else "issue-tracker"
    cmd.edit_domains(project, lambda ds: dom.add(ds, dom.Domain(name, "store", STORE)))
    return True


def init_store(project: Repo, *, author: str, time: int) -> tuple[Store, str]:
    """Starts the project's tracker: cloned from the store domain's source
    if it has one, else empty with the built-in templates. Returns it and
    how it was made.

    Raises:
        TrackerError: If there is one already.
    """
    path = store_path(project)
    if is_repo_dir(path):
        raise TrackerError(f"there's a tracker already: {path}")
    domain = store_domain(project)
    if domain is not None and domain.source:
        source = (project.root / domain.source).resolve()
        cmd.clone(source, path)
        how = f"cloned from {domain.source}"
    else:
        repo = init_repo(path)
        for name, text in TEMPLATE_TEXT.items():
            write_file(repo.root / TEMPLATES / f"{name}.md", text)
        write_file(repo.root / ITEMS / ".keep", "")
        commit_all(repo, "start the tracker", author=author, time=time)
        how = "started"
    declared = declare(project)
    note = (
        f"; declared the {STORE} store domain in {dom.DOMAINS_FILE}" if declared else ""
    )
    return require_store(project), how + note


def write_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def commit_all(repo: Repo, message: str, *, author: str, time: int) -> Id | None:
    """Commits everything in the store; None if nothing changed."""
    cmd.add(repo, ["."])
    try:
        return cmd.commit(repo, message, author=author, time=time)
    except cmd.NothingToCommit:
        return None


def load_items(store: Store) -> dict[ItemId, Item]:
    rels = list(store.config.links)
    return {
        path.stem: parse_item(path.stem, path.read_text(), rels)
        for path in sorted(store.items_dir.glob("*.md"))
    }


def save(
    store: Store,
    changed: Item | Iterable[Item],
    message: str,
    *,
    author: str,
    time: int,
    removed: Iterable[ItemId] = (),
) -> Id | None:
    """Writes items (and deletes `removed`) and commits them in .ii."""
    changed = [changed] if isinstance(changed, Item) else list(changed)
    rels = list(store.config.links)
    with locked(store.repo):
        for item in changed:
            write_file(store.items_dir / f"{item.id}.md", dump_item(item, rels))
        for item_id in removed:
            (store.items_dir / f"{item_id}.md").unlink(missing_ok=True)
        return commit_all(store.repo, message, author=author, time=time)


def templates(store: Store) -> dict[str, str]:
    """Template name -> text: the built-ins, then the store's own."""
    own = {p.stem: p.read_text() for p in sorted(store.templates_dir.glob("*.md"))}
    return {**TEMPLATE_TEXT, **own}


# ===================================================================
# Ids
# ===================================================================


def new_id(spec: KindSpec, length: int, seed: str, taken: Iterable[ItemId]) -> ItemId:
    """A short id from a hash, so ids made in two clones don't collide."""
    taken = set(taken)
    for n in range(1000):
        digest = hashlib.sha1(f"{seed}\0{n}".encode()).hexdigest()[:length]
        candidate = f"{spec.prefix}-{digest}"
        if candidate not in taken:
            return candidate
    raise TrackerError("no free id")  # pragma: no cover


def resolve_id(items: Mapping[ItemId, Item], text: str) -> ItemId:
    """An item id from its full id or a unique prefix of it.

    Raises:
        TrackerError: If none or several match.
    """
    if text in items:
        return text
    found = [i for i in items if i.startswith(text)]
    if len(found) == 1:
        return found[0]
    raise TrackerError(
        f"{'ambiguous' if found else 'no'} item {text!r}"
        + (f": {', '.join(sorted(found))}" if found else "")
    )


# ===================================================================
# Making and editing items
# ===================================================================


def with_article(word: str) -> str:
    """The word with its article: "a requirement", "an issue"."""
    return f"{'an' if word[:1].lower() in 'aeiou' else 'a'} {word}"


def fill(text: str, values: Mapping[str, str]) -> str:
    return PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)


def check_value(config: Config, kind: str, name: FieldName, value: str) -> None:
    """Raises: TrackerError, if `value` isn't allowed for the field."""
    if name == "kind":
        config.kind(value)
        return
    if name == "status":
        statuses = config.kind(kind).statuses
        if value not in statuses:
            raise TrackerError(
                f"{with_article(kind)}'s status is one of: {', '.join(statuses)} (not {value!r})"
            )
        return
    spec = config.fields_of(kind).get(name)
    if spec is not None and spec.choices and value not in spec.choices:
        raise TrackerError(f"{name} is one of: {', '.join(spec.choices)}")


def set_fields(
    item: Item, config: Config, values: Mapping[FieldName, str | None]
) -> Item:
    """Sets fields (None or "" removes one). Setting kind keeps the status
    only if the new kind has it."""
    fields = dict(item.fields)
    for name, value in values.items():
        if not value:
            if name in ("title", "kind", "status"):
                raise TrackerError(f"an item needs a {name}")
            fields.pop(name, None)
            continue
        value = " ".join(str(value).split())  # one line: the file is line based
        check_value(
            config,
            fields.get("kind", "issue") if name != "kind" else value,
            name,
            value,
        )
        fields[name] = value
        if name == "kind" and fields.get("status") not in config.kind(value).statuses:
            fields["status"] = config.kind(value).statuses[0]
    return replace(item, fields=fields, conflicts=())


def new_item(
    config: Config,
    *,
    kind: str | None,
    title: str,
    author: str,
    time: int,
    template: str = "",
    fields: Mapping[FieldName, str] = {},
    taken: Iterable[ItemId] = (),
) -> Item:
    """A new item: its kind's first status, its fields' defaults, then the
    template's header and body, then `fields`."""
    from_template = parse_item("", template, config.links)
    kind = kind or from_template.fields.get("kind") or "issue"
    spec = config.kind(kind)
    date = datetime.fromtimestamp(time, timezone.utc).strftime("%Y-%m-%d")
    item_id = new_id(spec, config.id_length, f"{title}\0{author}\0{time}", taken)
    values = {
        "title": title,
        "author": author,
        "date": date,
        "id": item_id,
        "kind": kind,
    }
    defaults = {n: s.default for n, s in config.fields_of(kind).items() if s.default}
    start = {"title": title, "kind": kind, "status": spec.statuses[0], "author": author}
    item = Item(
        item_id,
        {**start, "created": date, **defaults},
        tuple((rel, fill(t, values)) for rel, t in from_template.links),
        fill(from_template.body, values),
    )
    picked = {
        k: fill(v, values) for k, v in from_template.fields.items() if k != "kind"
    }
    return set_fields(item, config, {**picked, **fields})


def is_ref(target: Ref) -> bool:
    """commit:, branch:, path:, domain:, url, ... (anything with a colon)."""
    return ":" in target


def check_link(
    items: Mapping[ItemId, Item], config: Config, item: Item, rel: Rel, target: Ref
) -> None:
    """Raises: TrackerError, if the link isn't allowed."""
    spec = config.links.get(rel)
    if spec is None:
        raise TrackerError(f"no link {rel!r}; links: {', '.join(config.links)}")
    if target == item.id:
        raise TrackerError(f"{item.id} can't {rel} itself")
    if spec.to == "items" and target not in items:
        raise TrackerError(f"{rel} links to items; no item {target!r}")
    if spec.to == "refs" and not is_ref(target):
        raise TrackerError(f"{rel} links to refs like commit:ID, branch:NAME, path:P")
    if spec.to == "any" and not is_ref(target) and target not in items:
        raise TrackerError(f"no item {target!r} (refs look like branch:NAME)")
    if rel == "parent":
        allowed = config.kind(item.kind).parents
        parent_kind = items[target].kind
        if allowed is not None and parent_kind not in allowed:
            raise TrackerError(
                f"{with_article(item.kind)}'s parent is {' or '.join(map(with_article, allowed))}, "
                f"not {with_article(parent_kind)}"
            )
    if spec.acyclic:
        cycle = graph.cycle_if_added(edges(items), graph.Edge(item.id, rel, target))
        if cycle:
            raise TrackerError(f"that {rel} link makes a cycle: {' -> '.join(cycle)}")


def link(
    items: Mapping[ItemId, Item],
    config: Config,
    item: Item,
    rel: Rel,
    targets: Iterable[Ref],
) -> Item:
    """Adds links, checking each. Raises: TrackerError."""
    links = list(item.links)
    current = {**items, item.id: item}
    for target in targets:
        check_link(current, config, replace(item, links=tuple(links)), rel, target)
        if (rel, target) not in links:
            links.append((rel, target))
        current[item.id] = replace(item, links=tuple(links))
    return replace(item, links=tuple(links))


def unlink(item: Item, rel: Rel, targets: Iterable[Ref]) -> Item:
    """Removes links. Raises: TrackerError, if one isn't there."""
    gone = {(rel, t) for t in targets}
    missing = gone - set(item.links)
    if missing:
        raise TrackerError(f"{item.id} has no {rel} link to {sorted(missing)[0][1]}")
    return replace(item, links=tuple(l for l in item.links if l not in gone))


# ===================================================================
# Questions: dependencies, progress, what's where
# ===================================================================


def edges(items: Mapping[ItemId, Item]) -> graph.Edges:
    return tuple(
        graph.Edge(item.id, rel, target)
        for item in items.values()
        for rel, target in item.links
    )


def is_done(items: Mapping[ItemId, Item], config: Config) -> Callable[[str], bool]:
    """Whether a node is finished. Refs aren't work, so they never block."""

    def done(node: str) -> bool:
        item = items.get(node)
        if item is None:
            return True
        spec = config.kinds.get(item.kind)
        return spec is not None and item.status in spec.done

    return done


def active(items: Mapping[ItemId, Item], config: Config) -> list[Item]:
    done = is_done(items, config)
    return [i for i in items.values() if not done(i.id)]


def children(items: Mapping[ItemId, Item], item_id: ItemId) -> list[ItemId]:
    return graph.sources(edges(items), item_id, "parent")


def progress(
    items: Mapping[ItemId, Item], config: Config, item_id: ItemId
) -> tuple[int, int]:
    """(done, all) of an item's descendants."""
    below = graph.reachable(edges(items), item_id, "parent", reverse=True)
    done = is_done(items, config)
    return sum(1 for n in below if done(n)), len(below)


def blocked(items: Mapping[ItemId, Item], config: Config) -> dict[ItemId, list[ItemId]]:
    """Unfinished items, and the unfinished items they depend on."""
    done, all_edges = is_done(items, config), edges(items)
    found = {
        i.id: graph.waiting_on(all_edges, i.id, "depends", done)
        for i in active(items, config)
    }
    return {k: v for k, v in found.items() if v}


def ready(items: Mapping[ItemId, Item], config: Config) -> list[ItemId]:
    """Unfinished items whose dependencies are all done."""
    return graph.ready(items, edges(items), "depends", is_done(items, config))


def covers(ref_path: str, path: str) -> bool:
    """Whether a path ref and a path overlap: one is the other or inside it."""
    a, b = ref_path.strip("/"), path.strip("/")
    return not a or not b or a == b or a.startswith(b + "/") or b.startswith(a + "/")


def about_path(items: Mapping[ItemId, Item], path: str) -> list[ItemId]:
    """Items with a path: ref at, inside, or around `path`."""
    return [
        i.id
        for i in items.values()
        if any(t.startswith("path:") and covers(t[5:], path) for _, t in i.links)
    ]


def mentions(text: str, item_id: ItemId) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(item_id)}(?![\w-])", text) is not None


def commits_for(project: Repo, item: Item) -> list[tuple[Id, Commit]]:
    """Commits on any branch whose message names the item (an `Issue:`
    trailer, or the id anywhere), and commits it links to."""
    tips = list(list_refs(project, "refs/heads").values())
    linked = {t[7:] for t in item.linked("ref") if t.startswith("commit:")}
    found = [
        (oid, c)
        for oid, c in walk(project.objects, tips)
        if oid in linked or mentions(c.message, item.id)
    ]
    return sorted(found, key=lambda pair: (pair[1].time, pair[0]))


def branches_for(project: Repo, item: Item) -> list[str]:
    """Branches it links to, and branches whose name has its id."""
    linked = [t[7:] for t in item.linked("ref") if t.startswith("branch:")]
    named = [b for b in list_refs(project, "refs/heads") if mentions(b, item.id)]
    return list(dict.fromkeys([*linked, *named]))


def problems(items: Mapping[ItemId, Item], config: Config) -> list[str]:
    """What's wrong: merge leftovers, unknown kinds and statuses, links to
    missing items, parents of the wrong kind, cycles."""
    found = []
    for item in items.values():
        found += [
            f"{item.id}: {k} was set twice (a merge): set it again"
            for k in item.conflicts
        ]
        spec = config.kinds.get(item.kind)
        if spec is None:
            found.append(f"{item.id}: unknown kind {item.kind!r}")
            continue
        if item.status not in spec.statuses:
            found.append(f"{item.id}: unknown status {item.status!r}")
        for rel, target in item.links:
            link_spec = config.links.get(rel)
            if link_spec is None:
                found.append(f"{item.id}: unknown link {rel!r}")
            elif link_spec.to == "items" and target not in items:
                found.append(f"{item.id}: {rel} {target} doesn't exist")
            elif (
                rel == "parent"
                and spec.parents is not None
                and items[target].kind not in spec.parents
            ):
                found.append(
                    f"{item.id}: {with_article(item.kind)} can't have {with_article(items[target].kind)} parent"
                )
    acyclic = [name for name, s in config.links.items() if s.acyclic]
    found += [
        f"cycle: {' -> '.join([*c, c[0]])}" for c in graph.cycles(edges(items), acyclic)
    ]
    return found


# ===================================================================
# Commits that name issues; refs from the command line
# ===================================================================


def issue_trailer(ids: Iterable[ItemId]) -> str:
    return "\n".join(f"Issue: {i}" for i in ids)


def active_ids(project: Repo) -> list[ItemId]:
    """Unfinished items' ids, for completion; [] without a tracker."""
    try:
        store = open_store(project)
        if store is None:
            return []
        return sorted(i.id for i in active(load_items(store), store.config))
    except (RepoError, OSError):
        return []


def resolve_ids(project: Repo, texts: Iterable[str]) -> list[ItemId]:
    """Item ids from full ids or prefixes; given as-is without a tracker."""
    texts = list(texts)
    store = open_store(project)
    if store is None:
        return texts
    items = load_items(store)
    return [resolve_id(items, t) for t in texts]


def normalize_ref(project: Repo, ref: Ref, as_path: Callable[[str], str]) -> Ref:
    """A ref as stored: commit:REV becomes the commit's id, path:P a path
    in the project (via `as_path`); others stay as written."""
    kind, _, value = ref.partition(":")
    if kind == "commit":
        return f"commit:{resolve(project, value)}"
    if kind == "path":
        return f"path:{as_path(value) or '.'}"
    return ref


# ===================================================================
# Import and export
# ===================================================================

FORMAT = "cit-issues"


def to_json(item: Item) -> dict[str, Any]:
    links: dict[str, list[str]] = {}
    for rel, target in item.links:
        links.setdefault(rel, []).append(target)
    return {"id": item.id, **dict(item.fields), "links": links, "body": item.body}


def export(items: Iterable[Item]) -> str:
    doc = {"format": FORMAT, "version": 1, "items": [to_json(i) for i in items]}
    return json.dumps(doc, indent=1, ensure_ascii=False) + "\n"


def from_json(data: Mapping[str, Any]) -> Item:
    """An item from export's form; links may be a dict or [[rel, target]]."""
    links = data.get("links") or {}
    pairs = (
        [
            (rel, t)
            for rel, ts in links.items()
            for t in ([ts] if isinstance(ts, str) else ts)
        ]
        if isinstance(links, Mapping)
        else [tuple(pair) for pair in links]
    )
    fields = {
        k: str(v)
        for k, v in data.items()
        if k not in ("id", "links", "body") and v is not None
    }
    return Item(
        str(data.get("id", "")), fields, tuple(pairs), str(data.get("body", ""))
    )


def import_items(
    text: str, items: Mapping[ItemId, Item], config: Config, *, author: str, time: int
) -> tuple[list[Item], dict[str, ItemId]]:
    """Items from an export (or a JSON list of items), ready to save, and
    how their ids were mapped. An item keeps its id unless that's taken by
    a different item; links between imported items follow the new ids.
    Identical items already here are left out.

    Raises:
        TrackerError: If it isn't valid, or an item or link isn't allowed.
    """
    try:
        doc = json.loads(text)
        raw = doc["items"] if isinstance(doc, Mapping) else doc
        incoming = [from_json(d) for d in raw]
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise TrackerError(f"not an issues export: {error}") from None
    taken, ids, keep = set(items), {}, []
    for n, item in enumerate(incoming):
        title = item.fields.get("title") or f"imported {n + 1}"
        if item.id in items and items[item.id] == replace(item, conflicts=()):
            ids[item.id] = item.id
            continue
        kind = item.fields.get("kind", "issue")
        spec = config.kind(kind)
        fresh = (
            item.id and item.id not in taken and item.id.startswith(spec.prefix + "-")
        )
        new = (
            item.id
            if fresh
            else new_id(
                spec, config.id_length, f"{title}\0{author}\0{time}\0{n}", taken
            )
        )
        taken.add(new)
        ids[item.id or new] = new
        keep.append(item if fresh else replace(item, id=new))
    remapped = [
        replace(i, links=tuple((rel, ids.get(t, t)) for rel, t in i.links))
        for i in keep
    ]
    # Every item first, then the links, so imported items can link each other.
    current = dict(items)
    for item in remapped:
        spec = config.kind(item.kind)
        start = Item(
            item.id,
            {
                "title": "untitled",
                "kind": spec.name,
                "status": spec.statuses[0],
                "author": author,
            },
            body=item.body,
        )
        current[item.id] = set_fields(start, config, dict(item.fields))
    for item in remapped:
        current[item.id] = with_links(current, config, current[item.id], item.links)
    return [current[i.id] for i in remapped], ids


def with_links(
    items: Mapping[ItemId, Item],
    config: Config,
    item: Item,
    pairs: Iterable[tuple[Rel, Ref]],
) -> Item:
    """Adds (link, target) pairs one at a time, checking each."""
    for rel, target in pairs:
        item = link(items, config, item, rel, [target])
    return item
