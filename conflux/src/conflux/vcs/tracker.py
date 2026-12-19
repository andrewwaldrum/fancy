"""The issue tracker: Markdown files in `.ii/`, a cit repository of its own.

    .ii/items/<id>.md        one file per issue or requirement: edit it
    .ii/templates/<name>.md  what `new` starts from (issue, bug, requirement)
    .ii/tracker.json         optional settings over DEFAULTS

An item is `key: value` header lines, a blank line, then the body:

    title: Parser crashes on empty input
    kind: issue
    status: open
    parent: r-1a2b3c
    depends: i-77aa00
    ref: path:src/parser.py
    label: bug

    It fails when ...

Fields are free: kinds and statuses are whatever the templates and your
edits say. A few header keys are links, one value per line: `parent` and
`depends` (never in a cycle), `relates`, `ref` (commit:, branch:, path:,
...), and `label`. One per line means links added in two clones both
land when `.ii` merges; a field set in both keeps its last line, and
`check` says so.

`.ii` is the project's `store` domain: the project's commits skip it, and
it has its own history and remotes. Edits to the files are committed in
`.ii` the next time the tracker is used (or by `cit serve`).

This module reads and writes the files and answers questions about them;
graph.py answers the dependency questions.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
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
    status,
)

STORE = ".ii"
ITEMS = "items"
TEMPLATES = "templates"
SETTINGS = "tracker.json"
DOMAIN = "issues"

ItemId = str
Ref = str  # an item id, or "commit:<id>", "branch:<name>", "path:<path>", ...
Rel = str  # a link's header key: parent, depends, ...

DEFAULTS: dict[str, Any] = {
    "links": ["parent", "depends", "relates", "ref", "label"],
    "acyclic": ["parent", "depends"],
    "done": ["closed", "done", "met", "dropped"],
    "start": "active",
    "close": "closed",
}

STARTING_TEMPLATES = {
    "issue": "kind: issue\nstatus: open\n\nWhat's wrong or wanted, and why.\n",
    "bug": "kind: issue\nstatus: open\nlabel: bug\n\n"
    "## Steps\n\n## Expected\n\n## Actual\n",
    "requirement": "kind: requirement\nstatus: draft\n\n## Why\n\n## Done when\n",
}

PLACEHOLDER = re.compile(r"\{(title|author|date|id|kind)\}")


class TrackerError(RepoError):
    """A tracker lookup or edit that can't be done."""


@dataclass(frozen=True)
class Settings:
    """What the tracker is told in tracker.json (see DEFAULTS)."""

    links: tuple[Rel, ...]
    """Header keys that are links: one value per line, many lines."""
    acyclic: tuple[Rel, ...]
    """Links that must never form a cycle."""
    done: tuple[str, ...]
    """Statuses that count as finished."""
    start: str
    """The status `start` sets."""
    close: str
    """The status `close` sets."""


@dataclass(frozen=True)
class Item:
    """One issue, requirement, or other item, as read from its file."""

    id: ItemId
    path: Path
    """Its file: the thing to edit."""
    fields: Mapping[str, str] = field(default_factory=dict)
    links: tuple[tuple[Rel, Ref], ...] = ()
    body: str = ""
    conflicts: tuple[str, ...] = ()
    """Fields given more than once (a merge kept both lines)."""

    @property
    def title(self) -> str:
        return self.fields.get("title", "")

    @property
    def status(self) -> str:
        return self.fields.get("status", "")

    def linked(self, rel: Rel) -> list[Ref]:
        return [target for r, target in self.links if r == rel]


@dataclass(frozen=True)
class Store:
    """A project's tracker: the .ii repository and its settings."""

    repo: Repo
    settings: Settings

    @property
    def items_dir(self) -> Path:
        return self.repo.root / ITEMS

    @property
    def templates_dir(self) -> Path:
        return self.repo.root / TEMPLATES


Items = Mapping[ItemId, Item]


# ===================================================================
# Item files: reading, and editing header lines in place
# ===================================================================


def split(text: str) -> tuple[list[str], str]:
    """Header lines, and the body after the first blank line."""
    if text.startswith("\n"):
        return [], text[1:]
    head, _, body = text.partition("\n\n")
    return head.splitlines(), body


def join(head: list[str], body: str) -> str:
    return "\n".join(head) + "\n" + (f"\n{body}" if body else "")


def key_of(line: str) -> str:
    return line.partition(":")[0].strip()


def parse_item(path: Path, text: str, links: Iterable[Rel]) -> Item:
    links = set(links)
    head, body = split(text)
    fields: dict[str, str] = {}
    pairs: list[tuple[str, str]] = []
    conflicts: list[str] = []
    for line in head:
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not sep or not key:
            continue
        if key in links:
            if (key, value) not in pairs:
                pairs.append((key, value))
            continue
        if fields.get(key, value) != value and key not in conflicts:
            conflicts.append(key)
        fields[key] = value
    return Item(path.stem, path, fields, tuple(pairs), body, tuple(conflicts))


def with_field(text: str, key: str, value: str) -> str:
    """The file with one `key: value` line where the key was (or last),
    replacing every line of that key: it also settles a merge's two."""
    head, body = split(text)
    at = next((n for n, line in enumerate(head) if key_of(line) == key), len(head))
    kept = [line for line in head if key_of(line) != key]
    return join(kept[:at] + [f"{key}: {value}"] + kept[at:], body)


def with_link(text: str, rel: Rel, target: Ref) -> str:
    """The file with a `rel: target` line, added if it isn't there."""
    head, body = split(text)
    line = f"{rel}: {target}"
    return text if line in (h.strip() for h in head) else join([*head, line], body)


def fill(text: str, values: Mapping[str, str]) -> str:
    return PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)


# ===================================================================
# The store
# ===================================================================


def store_path(project: Repo) -> Path:
    return project.root / STORE


def read_settings(root: Path) -> Settings:
    path = root / SETTINGS
    try:
        over = json.loads(path.read_text()) if path.is_file() else {}
    except ValueError as error:
        raise TrackerError(f"{path}: {error}") from None
    s = {**DEFAULTS, **over}
    return Settings(
        tuple(s["links"]), tuple(s["acyclic"]), tuple(s["done"]), s["start"], s["close"]
    )


def open_store(project: Repo) -> Store | None:
    path = store_path(project)
    return Store(open_repo(path), read_settings(path)) if is_repo_dir(path) else None


def require_store(project: Repo) -> Store:
    store = open_store(project)
    if store is None:
        raise TrackerError("no issue tracker here (start one: cit issues init)")
    return store


def store_domains(project: Repo) -> list[dom.Domain]:
    return [
        d for d in cmd.read_domains(project) if d.kind == "store" and d.path == STORE
    ]


def declare(project: Repo) -> bool:
    """Declares .ii as a store domain, unless it is. Returns whether it
    was added."""
    if store_domains(project):
        return False
    taken = {d.name for d in cmd.read_domains(project)}
    name = DOMAIN if DOMAIN not in taken else "issue-tracker"
    cmd.edit_domains(project, lambda ds: dom.add(ds, dom.Domain(name, "store", STORE)))
    return True


def init_store(project: Repo, *, author: str, time: int) -> tuple[Store, str]:
    """Starts the tracker: cloned from the store domain's source if it has
    one, else empty with the starting templates. Returns it and how.

    Raises:
        TrackerError: If there is one already.
    """
    path = store_path(project)
    if is_repo_dir(path):
        raise TrackerError(f"there's a tracker already: {path}")
    sources = [d.source for d in store_domains(project) if d.source]
    if sources:
        cmd.clone((project.root / sources[0]).resolve(), path)
        how = f"cloned from {sources[0]}"
    else:
        repo = init_repo(path)
        for name, text in STARTING_TEMPLATES.items():
            write_file(repo.root / TEMPLATES / f"{name}.md", text)
        write_file(repo.root / ITEMS / ".keep", "")
        commit_all(repo, "start the tracker", author=author, time=time)
        how = "started"
    if declare(project):
        how += f"; declared in {dom.DOMAINS_FILE} (commit that)"
    return require_store(project), how


def write_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def commit_all(repo: Repo, message: str, *, author: str, time: int) -> Id | None:
    """Commits everything in the store; None if nothing changed."""
    with locked(repo):
        cmd.add(repo, ["."])
        try:
            return cmd.commit(repo, message, author=author, time=time)
        except cmd.NothingToCommit:
            return None


def save_edits(store: Store, *, author: str, time: int) -> Id | None:
    """Commits edits made to the files since the tracker last ran."""
    st = status(store.repo)
    changed = sorted({*st.staged, *st.unstaged, *st.untracked})
    if not changed:
        return None
    names = ", ".join(Path(p).stem for p in changed[:5])
    return commit_all(store.repo, f"edit {names}", author=author, time=time)


def load_items(store: Store) -> dict[ItemId, Item]:
    links = store.settings.links
    return {
        p.stem: parse_item(p, p.read_text(), links)
        for p in sorted(store.items_dir.glob("*.md"))
    }


def templates(store: Store) -> dict[str, str]:
    return {p.stem: p.read_text() for p in sorted(store.templates_dir.glob("*.md"))}


# ===================================================================
# Ids, new items, edits
# ===================================================================


def new_id(kind: str, seed: str, taken: Iterable[ItemId]) -> ItemId:
    """The kind's first letter and a short hash, so ids made in two clones
    don't collide."""
    taken = set(taken)
    for n in range(1000):
        digest = hashlib.sha1(f"{seed}\0{n}".encode()).hexdigest()[:6]
        if f"{kind[:1] or 'i'}-{digest}" not in taken:
            return f"{kind[:1] or 'i'}-{digest}"
    raise TrackerError("no free id")  # pragma: no cover


def resolve_id(items: Items, text: str) -> ItemId:
    """An id from the full id or a unique prefix.

    Raises:
        TrackerError: If none or several match.
    """
    if text in items:
        return text
    found = sorted(i for i in items if i.startswith(text))
    if len(found) == 1:
        return found[0]
    listed = f": {', '.join(found)}" if found else ""
    raise TrackerError(f"{'ambiguous' if found else 'no'} item {text!r}{listed}")


def new_item(
    store: Store, title: str, template: str = "issue", *, author: str, time: int
) -> Item:
    """Writes a new item from a template and commits it.

    Raises:
        TrackerError: If there's no such template.
    """
    texts = templates(store)
    if template not in texts:
        raise TrackerError(f"no template {template!r}; templates: {', '.join(texts)}")
    title = " ".join(title.split())
    kind = parse_item(Path(template), texts[template], ()).fields.get("kind", template)
    item_id = new_id(kind, f"{title}\0{author}\0{time}", load_items(store))
    date = datetime.fromtimestamp(time, timezone.utc).strftime("%Y-%m-%d")
    values = {
        "title": title,
        "author": author,
        "date": date,
        "id": item_id,
        "kind": kind,
    }
    text = with_field(
        with_field(fill(texts[template], values), "author", author), "created", date
    )
    text = f"title: {title}\n{text}"
    path = store.items_dir / f"{item_id}.md"
    write_file(path, text)
    commit_all(store.repo, f"new {item_id}: {title}", author=author, time=time)
    return parse_item(path, text, store.settings.links)


def edit(
    store: Store,
    item: Item,
    change: Callable[[str], str],
    message: str,
    *,
    author: str,
    time: int,
) -> Item:
    """Applies a change to an item's file and commits it."""
    text = change(item.path.read_text())
    write_file(item.path, text)
    commit_all(store.repo, message, author=author, time=time)
    return parse_item(item.path, text, store.settings.links)


# ===================================================================
# Questions
# ===================================================================


def edges(items: Items) -> graph.Edges:
    return tuple(graph.Edge(i.id, rel, t) for i in items.values() for rel, t in i.links)


def is_done(items: Items, settings: Settings) -> Callable[[str], bool]:
    """Whether a node is finished; refs aren't work, so they never wait."""
    return lambda node: node not in items or items[node].status in settings.done


def active(items: Items, settings: Settings) -> list[Item]:
    done = is_done(items, settings)
    return [i for i in items.values() if not done(i.id)]


def waiting_on(items: Items, settings: Settings, item_id: ItemId) -> list[ItemId]:
    """Unfinished items it depends on, however indirectly."""
    return graph.waiting_on(edges(items), item_id, "depends", is_done(items, settings))


def children(items: Items, item_id: ItemId) -> list[ItemId]:
    return graph.sources(edges(items), item_id, "parent")


def covers(ref: str, path: str) -> bool:
    """Whether two paths overlap: one is the other, or inside it."""
    ref, path = ref.strip("/"), path.strip("/")
    inside = lambda a, b: a == b or a.startswith(f"{b}/")  # noqa: E731
    return not ref or not path or inside(ref, path) or inside(path, ref)


def about_path(items: Items, path: str) -> list[ItemId]:
    """Items with a `ref: path:...` at, inside, or around `path`."""
    return [
        i.id
        for i in items.values()
        if any(t.startswith("path:") and covers(t[5:], path) for t in i.linked("ref"))
    ]


def mentions(text: str, item_id: ItemId) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(item_id)}(?![\w-])", text) is not None


def commits_for(project: Repo, item: Item) -> list[tuple[Id, Commit]]:
    """Commits on any branch whose message names the item, or that its
    `ref: commit:...` lines name."""
    tips = list(list_refs(project, "refs/heads").values())
    referred = [t[7:] for t in item.linked("ref") if t.startswith("commit:")]
    found = [
        (oid, c)
        for oid, c in walk(project.objects, tips)
        if mentions(c.message, item.id)
        or any(r and oid.startswith(r) for r in referred)
    ]
    return sorted(found, key=lambda pair: (pair[1].time, pair[0]))


def branches_for(project: Repo, item: Item) -> list[str]:
    """Branches it refers to, and branches whose name has its id."""
    referred = [t[7:] for t in item.linked("ref") if t.startswith("branch:")]
    named = [b for b in list_refs(project, "refs/heads") if mentions(b, item.id)]
    return list(dict.fromkeys([*referred, *named]))


def problems(items: Items, settings: Settings) -> list[str]:
    """Fields a merge set twice, links to missing items, cycles."""
    twice = [
        f"{i.id}: {key} is set twice (a merge): keep one line"
        for i in items.values()
        for key in i.conflicts
    ]
    missing = [
        f"{i.id}: {rel} {t} doesn't exist"
        for i in items.values()
        for rel, t in i.links
        if rel in settings.acyclic and t not in items
    ]
    cycles = graph.cycles(edges(items), settings.acyclic)
    return twice + missing + [f"cycle: {' -> '.join([*c, c[0]])}" for c in cycles]


def active_ids(project: Repo) -> list[ItemId]:
    """Unfinished items, for completion; [] without a tracker."""
    try:
        store = open_store(project)
        if store is None:
            return []
        return sorted(i.id for i in active(load_items(store), store.settings))
    except (RepoError, OSError):
        return []


# ===================================================================
# Export and import: the item files, as JSON
# ===================================================================

FORMAT = "cit-issues"


def export(items: Iterable[Item]) -> str:
    listed = [{"id": i.id, "text": i.path.read_text()} for i in items]
    doc = {"format": FORMAT, "version": 1, "items": listed}
    return json.dumps(doc, indent=1, ensure_ascii=False) + "\n"


def relink(text: str, renamed: Mapping[ItemId, ItemId], links: Iterable[Rel]) -> str:
    """The file with link targets renamed."""
    links = set(links)
    head, body = split(text)

    def line_of(line: str) -> str:
        key, value = key_of(line), line.partition(":")[2].strip()
        return f"{key}: {renamed[value]}" if key in links and value in renamed else line

    return join([line_of(line) for line in head], body)


def import_items(
    store: Store, text: str, *, author: str, time: int
) -> dict[ItemId, ItemId | None]:
    """Adds an export's items. One keeps its id unless another item has it;
    then it gets a new id and a `was: OLD` line, and links to it follow.
    One already here (same id and title, or a `was:` line for it) is
    skipped. Returns each old id's new id (None: already here).

    Raises:
        TrackerError: If it isn't an export.
    """
    try:
        incoming = [(str(d["id"]), str(d["text"])) for d in json.loads(text)["items"]]
    except (ValueError, KeyError, TypeError) as error:
        raise TrackerError(f"not an issues export: {error}") from None
    items, links = load_items(store), store.settings.links
    here = {i.fields["was"]: i.id for i in items.values() if "was" in i.fields}
    taken, result, renamed = set(items), {}, {}
    for n, (old, body) in enumerate(incoming):
        title = parse_item(Path(old), body, links).title
        same = here.get(old) or (
            old if old in items and items[old].title == title else None
        )
        if same:
            result[old], renamed[old] = None, same
            continue
        kind = parse_item(Path(old), body, links).fields.get("kind", "issue")
        new = old if old not in taken else new_id(kind, f"{old}\0{time}\0{n}", taken)
        taken.add(new)
        result[old] = renamed[old] = new
    for old, body in incoming:
        new = result[old]
        if new is not None:
            body = relink(body, renamed, links)
            write_file(
                store.items_dir / f"{new}.md",
                body if new == old else with_field(body, "was", old),
            )
    added = sum(1 for v in result.values() if v)
    commit_all(store.repo, f"import {added} item(s)", author=author, time=time)
    return result
