"""ff: version control built on Store.

The working tree is read into a sharded Store: directories become nested
dicts, and each file is decoded by its format (formats.py): structured files
(.json, .csv, ...) are parsed into a Parsed value, which marks them apart
from directories; other text becomes a list of lines; the rest stays bytes.
Parsing only sticks if it reproduces the exact bytes, so nothing is lost.
Formats come from the file extension, overridden by `.ffformats` lines of
`<pattern> <format>` (last match wins), e.g. `legacy/*.json text`. In
sharded mode every directory and every file is its own Store with its own
id (like git's trees and blobs), and every line is a leaf. Stores are
written to .ff/objects as loose content-addressed objects (objects.py), so
an unchanged line, file or directory is stored once across all versions.

Comparisons walk two trees by id: a directory whose id matches is skipped
without being opened, and files compare by id without reading their lines.

    .ff/HEAD               "ref: refs/heads/main", or a commit id when detached
    .ff/refs/heads/<name>  commit id of each branch
    .ff/refs/tags/<name>   id of any object: commit, tree, file, node, leaf,
                           or an annotated tag object
    .ff/index              tree id of the staging area
    .ff/objects/ab/cdef..  objects, as canonical JSON
    .ff/config.json        the project's domains (below)

Revisions: HEAD, a branch, a tag or an id prefix, then optionally ~N (first
parents) and :path, which walks into the tree and on into files, e.g.
`v1:src/conf.json/data/server/port`. So anything in a tree can be named,
tagged, shown and diffed.

Domains: a project is described by a set of domains, name -> ref, where the
ref (by convention "<name>-<version>") is a tag naming the domain's content:

    {
      "self": "fancy",                                  # the repo's own domain
      "domains": {"fancy": "fancy-0.1.0", "difflib": "difflib-3.12"},
      "submodules": {"difflib": "vendor/difflib"},      # mounted domains
      "sources": {"difflib": "/path/to/difflib"}        # where to fetch from
    }

The repo itself is the "self" domain; a submodule is a domain whose tree is
written to a path in the working tree (and not tracked by the repo); any
other domain is a dependency. Fetching copies a domain's objects from
another ff repo (or an archive file) into this one and tags them with the
ref, so dependencies share storage with everything else. Every commit
records self/domains/submodules plus the object id each ref resolved to.

Commands mirror git: init, add, rm, status, commit, log, show, diff, branch,
tag, checkout, ls-files, ls-tree, cat-file; plus archive/unarchive to move a
tree in and out as a single file, and domain (list/add/rm/fetch/sync).

Style: pure functions over plain data (Files = {path: value}, trees =
Stores); the IO lives in small functions at the edges (read_*/write_*/
save_*/load_*), and each command composes them and returns its output.

Requires Python 3.10+.
"""

import argparse
import difflib
import getpass
import json
import os
import sys
import time
from dataclasses import dataclass, field
from fnmatch import fnmatch
from functools import reduce
from itertools import groupby, islice
from pathlib import Path
from typing import Any, Iterator, Mapping

from . import formats
from .objects import (
    MissingObject,
    copy_objects,
    export_archive,
    import_archive,
    load_store,
    load_value,
    read_object,
    save_object,
    save_store,
)
from .store import (
    Object,
    Store,
    diff_values,
    format_changes,
    format_json,
    object_children,
    show,
    store_value,
    to_store,
    union,
)

FF_DIR = ".ff"
DEFAULT_BRANCH = "main"
ALWAYS_IGNORED = (FF_DIR, ".git", "__pycache__", ".DS_Store")
EMPTY_TREE = to_store({}, mode="sharded")

Files = dict[str, Any]  # repo-relative posix path -> file value
Config = dict[str, Any]  # .ff/config.json
Project = dict[str, Any]  # the versioned part of a config, as recorded in commits


class FFError(Exception):
    """A user-facing failure; printed as `fatal: ...`."""


# ===================================================================
# Pure: file values and trees
# ===================================================================

Rules = tuple[tuple[str, str], ...]  # (.ffformats pattern, format)


def decode_file(data: bytes, fmt: str = "text") -> Any:
    """Parsed, else a list of lines (line endings kept), else bytes."""
    return formats.decode(data, fmt)


def encode_file(value: Any) -> bytes:
    return formats.encode(value)


def matches(pattern: str, path: str) -> bool:
    return fnmatch(path, pattern) or fnmatch(path_parts(path)[-1], pattern)


def format_for(rules: Rules, path: str) -> str:
    """The last matching .ffformats rule, else the extension's default."""
    return next(
        (fmt for pattern, fmt in reversed(rules) if matches(pattern, path)),
        formats.format_for_extension(path),
    )


def parse_rules(text: str) -> Rules:
    lines = (line.split("#", 1)[0].split() for line in text.splitlines())
    rules = tuple((words[0], words[1]) for words in lines if len(words) == 2)
    unknown = sorted({fmt for _, fmt in rules} - set(formats.FORMATS))
    if unknown:
        raise FFError(
            f".ffformats: unknown format {unknown[0]!r} (known: {', '.join(formats.FORMATS)})"
        )
    return rules


def path_parts(path: str) -> list[str]:
    return path.split("/")


def nest(files: Files) -> dict:
    """{"a/b.txt": v} -> {"a": {"b.txt": v}}, entries sorted git-style."""
    head = lambda item: path_parts(item[0])[0]
    return {
        name: entry(list(group))
        for name, group in groupby(
            sorted(files.items(), key=lambda i: path_parts(i[0])), key=head
        )
    }


def entry(group: list[tuple[str, Any]]) -> Any:
    """One directory entry: a file's value, or a nested directory."""
    (path, value), *_ = group
    if "/" not in path:
        return value
    return nest({p.partition("/")[2]: v for p, v in group})


def flatten(tree: Mapping, prefix: str = "") -> Files:
    """Inverse of nest."""
    return union(
        flatten(v, f"{prefix}{k}/") if isinstance(v, Mapping) else {f"{prefix}{k}": v}
        for k, v in tree.items()
    )


def tree_store(files: Files) -> Store:
    return to_store(nest(files), mode="sharded")


def store_files(tree: Store) -> Files:
    return flatten(store_value(tree))


def is_dir(shape: Any) -> bool:
    """Directories are dict Stores; files are list Stores (text), leaves
    (binary) or Parsed nodes (structured)."""
    return isinstance(shape, Store) and shape.kind is dict


def tree_paths(tree: Store, prefix: str = "") -> list[str]:
    """Every file path in a tree, without reading any file."""
    return [
        path
        for name, shape in tree.children.items()
        for path in (
            tree_paths(shape, f"{prefix}{name}/") if is_dir(shape) else [prefix + name]
        )
    ]


def lookup(tree: Store, path: str) -> Any:
    """A file's value by path, or None. Only that file is read."""
    *dirs, name = path_parts(path)
    folder = reduce(lambda s, d: s.children.get(d) if is_dir(s) else None, dirs, tree)
    return folder[name] if is_dir(folder) and name in folder.children else None


# ===================================================================
# Pure: comparing trees by id
# ===================================================================


def tree_changes(old: Store, new: Store, prefix: str = "") -> dict[str, str]:
    """path -> "new file" | "modified" | "deleted". Equal subtrees are skipped by id."""
    if old.id == new.id:
        return {}
    names = [*old.children, *(n for n in new.children if n not in old.children)]
    return union(
        entry_changes(old.children.get(n), new.children.get(n), prefix + n)
        for n in names
    )


def entry_changes(a: Any, b: Any, path: str) -> dict[str, str]:
    if a is not None and b is not None and a.id == b.id:
        return {}
    as_dir = lambda s: s if is_dir(s) else EMPTY_TREE
    as_file = lambda s: None if s is None or is_dir(s) else s
    return {
        **file_change(as_file(a), as_file(b), path),
        **tree_changes(as_dir(a), as_dir(b), path + "/"),
    }


def file_change(a: Any, b: Any, path: str) -> dict[str, str]:
    if a is None and b is None:
        return {}
    if a is None:
        return {path: "new file"}
    if b is None:
        return {path: "deleted"}
    return {path: "modified"} if a.id != b.id else {}


def changes(old: Store, new: Store) -> dict[str, str]:
    return dict(
        sorted(tree_changes(old, new).items(), key=lambda kv: path_parts(kv[0]))
    )


def under(prefix: str, path: str) -> bool:
    return prefix == "" or path == prefix or path.startswith(prefix + "/")


def select(files: Files, prefixes: list[str]) -> Files:
    return {p: v for p, v in files.items() if any(under(pre, p) for pre in prefixes)}


def tracked(paths, files: Files) -> Files:
    """Only the files whose paths are in `paths`."""
    return {p: v for p, v in files.items() if p in paths}


def without(files: Files, paths) -> Files:
    return {p: v for p, v in files.items() if p not in paths}


def stage(index: Files, work: Files, gone: set[str]) -> Files:
    """New index: work files added or updated, `gone` paths removed."""
    return without({**index, **work}, gone)


# ===================================================================
# Pure: names and domains
# ===================================================================

BAD_NAME_CHARS = set(" ~:^?*[\\") | {chr(c) for c in range(32)}


def valid_name(name: str) -> bool:
    """Usable as a tag, branch or domain name (no revision syntax inside)."""
    return (
        bool(name)
        and not name.startswith(("-", "/"))
        and not name.endswith(("/", "."))
        and ".." not in name
        and "//" not in name
        and not set(name) & BAD_NAME_CHARS
    )


def domain_ref(name: str, version: str) -> str:
    return f"{name}-{version}"


def default_config(name: str) -> Config:
    return {
        "self": name,
        "domains": {name: domain_ref(name, "0.0.0")},
        "submodules": {},
        "sources": {},
    }


def project_of(config: Config, pins: dict[str, str]) -> Project:
    """The versioned part of a config, plus what each ref resolved to."""
    return {
        "self": config["self"],
        "domains": config["domains"],
        "submodules": config["submodules"],
        "pins": pins,
    }


def with_project(config: Config, project: Project) -> Config:
    """`config` with the versioned fields from a commit's project."""
    return {**config, **{k: project[k] for k in ("self", "domains", "submodules")}}


def domain_kind(config: Config, name: str) -> str:
    if name == config["self"]:
        return "self"
    return "submodule" if name in config["submodules"] else "dependency"


def domain_entry(project: Project, name: str) -> tuple | None:
    if name not in project.get("domains", {}):
        return None
    return (
        project["domains"][name],
        project["submodules"].get(name),
        project["pins"].get(name),
        project["self"] == name,
    )


def domain_changes(old: Project | None, new: Project) -> dict[str, str]:
    """name -> "new domain" | "removed" | "modified"."""
    old = old or {"domains": {}}
    names = [*old["domains"], *(n for n in new["domains"] if n not in old["domains"])]

    def change(name: str) -> str | None:
        a, b = domain_entry(old, name), domain_entry(new, name)
        if a == b:
            return None
        return "new domain" if a is None else "removed" if b is None else "modified"

    return {name: kind for name in names if (kind := change(name))}


def mount_state(expected: dict[str, bytes], actual: dict[str, bytes]) -> str | None:
    """How a submodule's files on disk compare to its domain's tree:
    "modified" (something on disk would be lost), "incomplete" (files
    missing), or None (in sync)."""
    if any(expected.get(p) != data for p, data in actual.items()):
        return "modified"
    return "incomplete" if expected.keys() - actual.keys() else None


def overlaps(a: str, b: str) -> bool:
    return under(a, b) or under(b, a)


@dataclass(frozen=True)
class Status:
    staged: dict[str, str]
    unstaged: dict[str, str]
    untracked: list[str]
    domains: dict[str, str] = field(default_factory=dict)  # name -> change since HEAD
    submodules: dict[str, str] = field(default_factory=dict)  # mount -> state

    @property
    def dirty(self) -> bool:
        """Something to commit, or something checkout would lose."""
        return bool(
            self.staged
            or self.unstaged
            or self.domains
            or "modified" in self.submodules.values()
        )


def status_of(
    head: Store, index: Store, work: Files, domains=None, submodules=None
) -> Status:
    paths = set(tree_paths(index))
    return Status(
        staged=changes(head, index),
        unstaged=changes(index, tree_store(tracked(paths, work))),
        untracked=sorted(work.keys() - paths, key=path_parts),
        domains=domains or {},
        submodules=submodules or {},
    )


# ===================================================================
# Pure: formatting
# ===================================================================


def format_status(branch: str | None, head: str | None, status: Status) -> str:
    def section(title: str, items: dict[str, str]) -> list[str]:
        return (
            [title, *(f"\t{kind + ':':<12}{path}" for path, kind in items.items()), ""]
            if items
            else []
        )

    where = f"On branch {branch}" if branch else f"HEAD detached at {head[:7]}"
    lines = [
        where,
        *([] if head else ["", "No commits yet"]),
        "",
        *section("Changes to be committed:", status.staged),
        *section("Domain changes to be committed:", status.domains),
        *section("Changes not staged for commit:", status.unstaged),
        *section("Submodules not matching their domain:", status.submodules),
        *(
            ["Untracked files:", *(f"\t{p}" for p in status.untracked), ""]
            if status.untracked
            else []
        ),
    ]
    clean = not (status.dirty or status.untracked)
    return "\n".join(
        lines + (["nothing to commit, working tree clean"] if clean else [])
    ).rstrip()


def text_lines(value: Any) -> list[str]:
    """Lines for display, each ending in a newline."""
    return [
        line if line.endswith("\n") else line + "\n"
        for line in (formats.text_of(value) or [])
    ]


def same_format(old: Any, new: Any) -> bool:
    return (
        isinstance(old, formats.Parsed)
        and isinstance(new, formats.Parsed)
        and old.format == new.format
    )


def diff_parsed(path: str, old: formats.Parsed, new: formats.Parsed) -> str:
    """A structural diff: one line per changed value, by its path in the data."""
    style = [f"~ <style>: {old.style} -> {new.style}"] if old.style != new.style else []
    body = "\n".join(
        filter(None, [format_changes(diff_values(old.data, new.data)), *style])
    )
    return f"--- a/{path}\n+++ b/{path}\n@@ {new.format} @@\n{body}\n"


def diff_file(path: str, old: Any, new: Any) -> str:
    if isinstance(old, bytes) or isinstance(new, bytes):
        return f"Binary files a/{path} and b/{path} differ\n"
    if same_format(old, new):
        return diff_parsed(path, old, new)
    return "".join(
        difflib.unified_diff(
            text_lines(old),
            text_lines(new),
            fromfile="/dev/null" if old is None else f"a/{path}",
            tofile="/dev/null" if new is None else f"b/{path}",
        )
    )


def diff_trees(old: Store, new: Store) -> str:
    """Unified diff of the files whose ids differ; only those files are read."""
    return "".join(
        diff_file(p, lookup(old, p), lookup(new, p)) for p in changes(old, new)
    ).rstrip("\n")


def summary(commit: Object) -> str:
    return next(iter(commit["message"].splitlines()), "")


def format_date(timestamp: int) -> str:
    return time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(timestamp))


def format_commit(cid: str, commit: Object, oneline: bool = False) -> str:
    if oneline:
        return f"{cid[:7]} {summary(commit)}"
    body = "\n".join(f"    {line}" for line in commit["message"].splitlines())
    return f"commit {cid}\nAuthor: {commit['author']}\nDate:   {format_date(commit['timestamp'])}\n\n{body}\n"


def make_commit(
    tree: str,
    parents: list[str],
    message: str,
    author: str,
    timestamp: int,
    project: Project | None = None,
) -> Object:
    commit = {
        "type": "commit",
        "tree": tree,
        "parents": parents,
        "message": message,
        "author": author,
        "timestamp": timestamp,
    }
    return {**commit, "project": project} if project else commit


def make_tag(
    target: str, target_type: str, name: str, message: str, tagger: str, timestamp: int
) -> Object:
    return {
        "type": "tag",
        "object": target,
        "target_type": target_type,
        "name": name,
        "message": message,
        "tagger": tagger,
        "timestamp": timestamp,
    }


def format_tag(tag: Object) -> str:
    body = "\n".join(f"    {line}" for line in tag["message"].splitlines())
    date = format_date(tag["timestamp"])
    return f"tag {tag['name']}\nTagger: {tag['tagger']}\nDate:   {date}\n\n{body}\n"


def format_domain_changes(domains: dict[str, str]) -> str:
    return "".join(f"    domain {kind}: {name}\n" for name, kind in domains.items())


def format_domains(
    config: Config, resolved: dict[str, str | None], states: dict[str, str]
) -> str:
    """One line per domain: name, ref, kind, what the ref resolves to, mount."""
    domains = config["domains"]
    width = max(map(len, domains), default=0)
    ref_width = max(map(len, domains.values()), default=0)

    def line(name: str, ref: str) -> str:
        kind = domain_kind(config, name)
        missing = "untagged" if kind == "self" else "missing (ff domain fetch)"
        mount = config["submodules"].get(name)
        state = f" ({states[mount]})" if mount in states else ""
        where = f"  at {mount}{state}" if mount else ""
        found = resolved.get(name) or missing
        return f"{name:<{width}}  {ref:<{ref_width}}  {kind:<10}  {found}{where}"

    return "\n".join(line(n, r) for n, r in domains.items())


# ===================================================================
# IO: repository, objects, refs
# ===================================================================


def ff_path(root: Path, *parts: str) -> Path:
    return root.joinpath(FF_DIR, *parts)


def objdir(root: Path) -> Path:
    return ff_path(root, "objects")


def find_root(start: Path) -> Path:
    found = next((d for d in (start, *start.parents) if ff_path(d).is_dir()), None)
    if found is None:
        raise FFError(f"not an ff repository (or any parent): {FF_DIR}")
    return found


def read_text(path: Path) -> str | None:
    return path.read_text().strip() if path.is_file() else None


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n")


def get_object(root: Path, oid: str) -> Object:
    try:
        return read_object(objdir(root), oid)
    except MissingObject:
        raise FFError(f"no such object: {oid}") from None


def expand_id(root: Path, prefix: str) -> str | None:
    """A full object id from an unambiguous prefix (4+ hex chars)."""
    if len(prefix) < 4 or not all(c in "0123456789abcdef" for c in prefix):
        return None
    folder = objdir(root) / prefix[:2]
    matches = (
        [prefix[:2] + p.name for p in folder.glob(prefix[2:] + "*")]
        if folder.is_dir()
        else []
    )
    if len(matches) > 1:
        raise FFError(f"ambiguous object id: {prefix}")
    return matches[0] if matches else None


def save_tree(root: Path, files: Files) -> str:
    return save_store(objdir(root), tree_store(files))


def load_tree(root: Path, tree: str | None) -> Store:
    return load_store(objdir(root), tree) if tree else EMPTY_TREE


# --- refs ---
def branch_path(root: Path, name: str) -> Path:
    return ff_path(root, "refs", "heads", name)


def branches(root: Path) -> list[str]:
    heads = ff_path(root, "refs", "heads")
    return sorted(
        p.relative_to(heads).as_posix() for p in heads.rglob("*") if p.is_file()
    )


def current_branch(root: Path) -> str | None:
    head = read_text(ff_path(root, "HEAD")) or ""
    return head.removeprefix("ref: refs/heads/") if head.startswith("ref: ") else None


def head_commit(root: Path) -> str | None:
    head = read_text(ff_path(root, "HEAD")) or ""
    return (
        read_text(ff_path(root, head[5:])) if head.startswith("ref: ") else head or None
    )


def move_head(root: Path, cid: str) -> None:
    """Advance the current branch (or a detached HEAD) to `cid`."""
    branch = current_branch(root)
    write_text(branch_path(root, branch) if branch else ff_path(root, "HEAD"), cid)


def point_head(root: Path, branch: str | None, cid: str) -> None:
    write_text(ff_path(root, "HEAD"), f"ref: refs/heads/{branch}" if branch else cid)


def read_commit(root: Path, cid: str) -> Object:
    obj = get_object(root, cid)
    if obj["type"] != "commit":
        raise FFError(f"{cid[:7]} is a {obj['type']}, not a commit")
    return obj


def history(root: Path, cid: str | None) -> Iterator[tuple[str, Object]]:
    """Commits from `cid` back along first parents."""
    while cid:
        commit = read_commit(root, cid)
        yield cid, commit
        cid = commit["parents"][0] if commit["parents"] else None


def tag_path(root: Path, name: str) -> Path:
    return ff_path(root, "refs", "tags", name)


def tags(root: Path) -> list[str]:
    folder = ff_path(root, "refs", "tags")
    return sorted(
        p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()
    )


def named_object(root: Path, name: str) -> str | None:
    """HEAD, a branch, a tag, or an id prefix -> object id."""
    if name == "HEAD":
        return head_commit(root)
    if not valid_name(name):
        return None
    return (
        read_text(branch_path(root, name))
        or read_text(tag_path(root, name))
        or expand_id(root, name)
    )


def peel(root: Path, oid: str, want: str) -> str:
    """Follow annotated tags (and a commit to its tree, when a store is
    wanted) until an object of type `want`."""
    obj = get_object(root, oid)
    if obj["type"] == want:
        return oid
    if obj["type"] == "tag":
        return peel(root, obj["object"], want)
    if obj["type"] == "commit" and want == "store":
        return obj["tree"]
    wanted = "tree" if want == "store" else want
    raise FFError(f"{oid[:7]} is a {obj['type']}, not a {wanted}")


def rev_object(root: Path, rev: str) -> str:
    """A name, optionally followed by ~N: its Nth first-parent ancestor."""
    base, tilde, back = rev.partition("~")
    oid = named_object(root, base)
    if oid is None or not (back or "1").isdigit():
        raise FFError(f"unknown revision: {rev}")
    if not tilde:
        return oid
    steps = int(back or 1)
    start = peel(root, oid, "commit")
    walked = [c for c, _ in islice(history(root, start), steps + 1)]
    if len(walked) <= steps:
        raise FFError(f"unknown revision: {rev}")
    return walked[steps]


def child_id(obj: Object, part: str) -> str | None:
    """A store's or node's child id by key (or index), from the object alone."""
    if obj["type"] not in ("store", "node"):
        return None
    listed = obj["entries"] if obj["type"] == "store" else obj["children"]
    if obj["kind"] == "list":
        return listed[int(part)] if part.isdigit() and int(part) < len(listed) else None
    return dict(listed).get(part)


def walk_path(root: Path, oid: str, path: str) -> str:
    def step(current: str, part: str) -> str:
        found = child_id(get_object(root, current), part)
        if found is None:
            raise FFError(f"path '{path}' does not exist")
        return found

    return reduce(step, [p for p in path.split("/") if p], oid)


def object_of(root: Path, spec: str) -> str:
    """Any object: a revision, then optionally :path into its tree."""
    rev, colon, path = spec.partition(":")
    oid = rev_object(root, rev or "HEAD")
    return walk_path(root, peel(root, oid, "store"), path) if colon else oid


def try_object(root: Path, spec: str) -> str | None:
    try:
        return object_of(root, spec)
    except FFError:
        return None


def resolve(root: Path, rev: str) -> str:
    """A commit id."""
    return peel(root, object_of(root, rev), "commit")


def tree_of(root: Path, rev: str) -> str:
    """The store a revision names: a commit's tree, or a store itself."""
    return peel(root, object_of(root, rev), "store")


def value_id(root: Path, oid: str) -> str:
    """Through annotated tags and commits to something with a value."""
    obj = get_object(root, oid)
    if obj["type"] == "tag":
        return value_id(root, obj["object"])
    return obj["tree"] if obj["type"] == "commit" else oid


def links(obj: Object) -> list[str]:
    """What an object needs: a commit its tree and parents, a tag its target."""
    if obj["type"] == "commit":
        return [obj["tree"], *obj["parents"]]
    if obj["type"] == "tag":
        return [obj["object"]]
    return object_children(obj)


def commit_tree(root: Path, cid: str | None) -> Store:
    return load_tree(root, read_commit(root, cid)["tree"]) if cid else EMPTY_TREE


# --- index ---
def index_id(root: Path) -> str | None:
    return read_text(ff_path(root, "index"))


def index_tree(root: Path) -> Store:
    return load_tree(root, index_id(root))


def index_files(root: Path) -> Files:
    return store_files(index_tree(root))


def write_index(root: Path, files: Files) -> str:
    tree = save_tree(root, files)
    write_text(ff_path(root, "index"), tree)
    return tree


# --- config and domains ---
def config_path(root: Path) -> Path:
    return ff_path(root, "config.json")


def read_config(root: Path) -> Config:
    path = config_path(root)
    config = json.loads(path.read_text()) if path.is_file() else {}
    return {**default_config(root.name), **config}


def write_config(root: Path, config: Config) -> None:
    text = json.dumps(config, indent=2, ensure_ascii=False)
    config_path(root).write_text(text + "\n")


def resolve_domains(root: Path, config: Config) -> dict[str, str | None]:
    return {name: try_object(root, ref) for name, ref in config["domains"].items()}


def pins(root: Path, config: Config) -> dict[str, str]:
    """What each domain's ref points at now. The self domain isn't pinned:
    its tag usually comes after the commit it names."""
    return {
        name: oid
        for name, oid in resolve_domains(root, config).items()
        if oid and name != config["self"]
    }


def current_project(root: Path) -> Project:
    config = read_config(root)
    return project_of(config, pins(root, config))


def commit_project(root: Path, cid: str | None) -> Project | None:
    return read_commit(root, cid).get("project") if cid else None


def mount_tree(root: Path, config: Config, name: str) -> Store | None:
    """A submodule's tree, or None if its ref doesn't resolve to one."""
    oid = try_object(root, config["domains"][name])
    try:
        return load_tree(root, peel(root, oid, "store")) if oid else None
    except FFError:
        return None


def files_under(base: Path) -> dict[str, bytes]:
    """Every file below `base` (relative paths), skipping ALWAYS_IGNORED."""
    found = {}
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in ALWAYS_IGNORED]
        for name in filenames:
            if name not in ALWAYS_IGNORED:
                path = Path(dirpath, name)
                found[path.relative_to(base).as_posix()] = path.read_bytes()
    return found


def expected_files(tree: Store | None) -> dict[str, bytes]:
    return {p: encode_file(v) for p, v in store_files(tree).items()} if tree else {}


def submodule_states(root: Path, config: Config) -> dict[str, str]:
    """mount -> "modified" | "incomplete" | "missing domain", for the
    submodules that aren't in sync."""

    def state(name: str, mount: str) -> str | None:
        tree = mount_tree(root, config, name)
        if tree is None:
            return "missing domain"
        return mount_state(expected_files(tree), files_under(root / mount))

    return {
        mount: st
        for name, mount in config["submodules"].items()
        if (st := state(name, mount))
    }


def sync_mount(root: Path, mount: str, tree: Store | None) -> None:
    """Make the files under `mount` match `tree` (None: remove them)."""
    expected, actual = expected_files(tree), files_under(root / mount)
    remove_work(root, [f"{mount}/{p}" for p in actual.keys() - expected.keys()])
    write_work_bytes(
        root, {f"{mount}/{p}": b for p, b in expected.items() if actual.get(p) != b}
    )


def sync_mounts(root: Path, old: Config | None, new: Config) -> list[str]:
    """Write every submodule of `new`; remove the mounts only `old` had.
    Returns warnings for submodules whose ref can't be resolved."""
    gone = set((old or {}).get("submodules", {}).values()) - set(
        new["submodules"].values()
    )
    for mount in gone:
        sync_mount(root, mount, None)
    warnings = []
    for name, mount in new["submodules"].items():
        tree = mount_tree(root, new, name)
        if tree is None:
            ref = new["domains"][name]
            warnings.append(f"warning: submodule {name} at {mount}: {ref} not found")
        else:
            sync_mount(root, mount, tree)
    return warnings


def fetch_domain(
    root: Path, ref: str, source: Path, rev: str | None, force: bool
) -> str:
    """Copy a domain's objects into this repo from an ff repo (`rev`, by
    default the ref itself) or an archive file, and tag them `ref`."""
    if source.is_file():
        try:
            oid = import_archive(objdir(root), source)
        except ValueError as e:
            raise FFError(str(e)) from None
    else:
        src = find_root(source)
        oid = object_of(src, rev or ref)
        copy_objects(objdir(src), objdir(root), oid, links)
    existing = read_text(tag_path(root, ref))
    if existing and existing != oid and not force:
        raise FFError(
            f"tag '{ref}' already points at {existing[:7]}, not {oid[:7]} (use --force)"
        )
    write_text(tag_path(root, ref), oid)
    return oid


# --- working tree ---
def format_rules(root: Path) -> Rules:
    return parse_rules(read_text(root / ".ffformats") or "")


def ignore_patterns(root: Path) -> tuple[str, ...]:
    text = read_text(root / ".ffignore") or ""
    custom = (line.strip() for line in text.splitlines())
    return ALWAYS_IGNORED + tuple(p for p in custom if p and not p.startswith("#"))


def is_ignored(patterns: tuple[str, ...], path: str) -> bool:
    return any(
        fnmatch(path, pat) or any(fnmatch(part, pat) for part in path_parts(path))
        for pat in patterns
    )


def walk(root: Path, skip=()) -> Iterator[str]:
    """Every non-ignored file under root, as a repo path. `skip` paths
    (submodule mounts) are left out entirely."""
    patterns, skipped = ignore_patterns(root), set(skip)
    keep = lambda path: path not in skipped and not is_ignored(patterns, path)
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath).relative_to(root)
        dirnames[:] = sorted(d for d in dirnames if keep((here / d).as_posix()))
        yield from (
            path
            for path in ((here / f).as_posix() for f in sorted(filenames))
            if keep(path)
        )


def work_files(root: Path, prefixes: tuple[str, ...] | list[str] = ("",)) -> Files:
    rules = format_rules(root)
    mounts = read_config(root)["submodules"].values()
    return {
        p: decode_file((root / p).read_bytes(), format_for(rules, p))
        for p in walk(root, mounts)
        if any(under(pre, p) for pre in prefixes)
    }


def write_work_bytes(root: Path, files: dict[str, bytes]) -> None:
    for path, data in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(data)


def write_work(root: Path, files: Files) -> None:
    write_work_bytes(root, {p: encode_file(v) for p, v in files.items()})


def remove_work(root: Path, paths) -> None:
    for path in paths:
        (root / path).unlink(missing_ok=True)
        remove_empty_dirs(root, (root / path).parent)


def remove_empty_dirs(root: Path, folder: Path) -> None:
    if folder != root and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
        remove_empty_dirs(root, folder.parent)


def repo_path(root: Path, cwd: Path, arg: str) -> str:
    try:
        rel = (cwd / arg).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        raise FFError(f"{arg!r} is outside repository at {root}") from None
    return "" if rel == "." else rel


def author() -> str:
    return os.environ.get("FF_AUTHOR") or getpass.getuser()


def current_status(root: Path) -> Status:
    head = head_commit(root)
    return status_of(
        commit_tree(root, head),
        index_tree(root),
        work_files(root),
        domains=domain_changes(commit_project(root, head), current_project(root)),
        submodules=submodule_states(root, read_config(root)),
    )


# ===================================================================
# Commands: (root, cwd, args) -> output
# ===================================================================


def cmd_init(cwd: Path, args) -> str:
    root = (cwd / args.directory).resolve()
    if ff_path(root).exists():
        raise FFError(f"{ff_path(root)} already exists")
    objdir(root).mkdir(parents=True)
    ff_path(root, "refs", "heads").mkdir(parents=True)
    ff_path(root, "refs", "tags").mkdir(parents=True)
    point_head(root, DEFAULT_BRANCH, "")
    write_config(root, default_config(root.name))
    return f"Initialized empty ff repository in {ff_path(root)}"


def cmd_add(root: Path, cwd: Path, args) -> str:
    prefixes = [repo_path(root, cwd, p) for p in args.paths]
    index, work = index_files(root), work_files(root, prefixes)
    gone = {p for p in select(index, prefixes) if not (root / p).exists()}
    if not work and not gone and not select(index, prefixes):
        raise FFError(f"pathspec {args.paths[0]!r} did not match any files")
    write_index(root, stage(index, work, gone))
    return ""


def cmd_rm(root: Path, cwd: Path, args) -> str:
    index = index_files(root)
    matched = select(index, [repo_path(root, cwd, p) for p in args.paths])
    if not matched:
        raise FFError(f"pathspec {args.paths[0]!r} did not match any tracked files")
    if not args.cached:
        remove_work(root, matched)
    write_index(root, without(index, matched))
    return "\n".join(f"rm '{p}'" for p in matched)


def cmd_status(root: Path, cwd: Path, args) -> str:
    return format_status(current_branch(root), head_commit(root), current_status(root))


def cmd_commit(root: Path, cwd: Path, args) -> str:
    if args.all:
        index, work = index_files(root), work_files(root)
        write_index(
            root, stage(index, tracked(index, work), index.keys() - work.keys())
        )
    parent = head_commit(root)
    tree = index_id(root) or save_store(objdir(root), EMPTY_TREE)
    project = current_project(root)
    same_tree = (read_commit(root, parent)["tree"] if parent else EMPTY_TREE.id) == tree
    if same_tree and not domain_changes(commit_project(root, parent), project):
        return "nothing to commit, working tree clean"
    parents = [parent] if parent else []
    commit = make_commit(
        tree, parents, args.message, author(), int(time.time()), project
    )
    cid = save_object(objdir(root), commit)
    move_head(root, cid)
    root_note = "" if parent else " (root-commit)"
    return f"[{current_branch(root) or 'detached HEAD'}{root_note} {cid[:7]}] {summary(commit)}"


def cmd_log(root: Path, cwd: Path, args) -> str:
    start = resolve(root, args.rev) if args.rev else head_commit(root)
    if start is None:
        raise FFError(
            f"your current branch '{current_branch(root)}' does not have any commits yet"
        )
    commits = list(history(root, start))[: args.n] if args.n else history(root, start)
    return "\n".join(format_commit(cid, c, args.oneline) for cid, c in commits).rstrip()


def cmd_show(root: Path, cwd: Path, args) -> str:
    return show_object(root, object_of(root, args.rev))


def show_object(root: Path, oid: str) -> str:
    """A commit with its changes, an annotated tag then its target, a store
    drawn as a tree, or any other object's value."""
    obj = get_object(root, oid)
    if obj["type"] == "tag":
        return format_tag(obj) + "\n" + show_object(root, obj["object"])
    if obj["type"] == "commit":
        return show_commit(root, oid, obj)
    if obj["type"] == "store":
        return show(load_store(objdir(root), oid))
    return format_json(load_value(objdir(root), oid))


def show_commit(root: Path, cid: str, commit: Object) -> str:
    parent = commit["parents"][0] if commit["parents"] else None
    project = commit.get("project")
    domains = domain_changes(commit_project(root, parent), project) if project else {}
    return (
        format_commit(cid, commit)
        + format_domain_changes(domains)
        + "\n"
        + diff_trees(commit_tree(root, parent), commit_tree(root, cid))
    )


def cmd_diff(root: Path, cwd: Path, args) -> str:
    """No revs: index vs work. --staged: HEAD vs index. One rev: rev vs work. Two: rev vs rev."""
    if args.staged:
        return diff_trees(commit_tree(root, head_commit(root)), index_tree(root))
    if len(args.revs) == 2:
        return diff_revs(root, *args.revs)
    index = index_tree(root)
    if len(args.revs) == 1:
        old = commit_tree(root, resolve(root, args.revs[0]))
        paths = {*tree_paths(index), *tree_paths(old)}
        return diff_trees(old, tree_store(tracked(paths, work_files(root))))
    return diff_trees(
        index, tree_store(tracked(set(tree_paths(index)), work_files(root)))
    )


def diff_revs(root: Path, a: str, b: str) -> str:
    """Two commits: a file diff of their trees. Anything else (trees, files,
    parsed data, single values): a structural diff of their values."""
    ids = [object_of(root, r) for r in (a, b)]
    if all(try_commit(root, i) for i in ids):
        return diff_trees(*(commit_tree(root, try_commit(root, i)) for i in ids))
    values = [load_value(objdir(root), value_id(root, i)) for i in ids]
    return format_changes(diff_values(*values))


def try_commit(root: Path, oid: str) -> str | None:
    try:
        return peel(root, oid, "commit")
    except FFError:
        return None


def cmd_branch(root: Path, cwd: Path, args) -> str:
    if args.delete:
        if args.delete == current_branch(root):
            raise FFError(f"cannot delete the checked-out branch '{args.delete}'")
        if not branch_path(root, args.delete).is_file():
            raise FFError(f"branch '{args.delete}' not found")
        branch_path(root, args.delete).unlink()
        return f"Deleted branch {args.delete}"
    if args.name:
        create_branch(root, args.name, args.start or "HEAD")
        return ""
    current = current_branch(root)
    return "\n".join(f"{'*' if b == current else ' '} {b}" for b in branches(root))


def create_branch(root: Path, name: str, start: str) -> None:
    if not valid_name(name):
        raise FFError(f"'{name}' is not a valid branch name")
    if branch_path(root, name).exists():
        raise FFError(f"a branch named '{name}' already exists")
    if head_commit(root) is None:
        raise FFError(
            f"not a valid object name: '{current_branch(root)}' has no commits yet"
        )
    write_text(branch_path(root, name), resolve(root, start))


def cmd_checkout(root: Path, cwd: Path, args) -> str:
    status = current_status(root)
    edited = [m for m, st in status.submodules.items() if st == "modified"]
    if edited:
        raise FFError(
            "submodule files are modified and would be overwritten by checkout: "
            + ", ".join(edited)
            + " (`ff domain sync --force` discards the edits)"
        )
    if status.dirty:
        raise FFError(
            "your local changes would be overwritten by checkout; commit them first"
        )
    if args.b:
        create_branch(root, args.b, args.target or "HEAD")
    target = args.b or args.target
    if not target:
        raise FFError("checkout needs a branch or commit")
    cid = resolve(root, target)
    new = commit_tree(root, cid)
    config = read_config(root)
    project = commit_project(root, cid)
    new_config = with_project(config, project) if project else config
    old_mounts = set(config["submodules"].values())
    new_mounts = [m for m in new_config["submodules"].values() if m not in old_mounts]
    incoming = set(tree_paths(new))
    clobbered = [
        p
        for p in status.untracked
        if p in incoming or any(under(m, p) for m in new_mounts)
    ]
    if clobbered:
        raise FFError(
            "untracked files would be overwritten by checkout: " + ", ".join(clobbered)
        )
    delta = changes(index_tree(root), new)  # clean, so index == working tree
    remove_work(root, [p for p, kind in delta.items() if kind == "deleted"])
    write_work(
        root, {p: lookup(new, p) for p, kind in delta.items() if kind != "deleted"}
    )
    write_text(ff_path(root, "index"), new.id)
    write_config(root, new_config)
    warnings = sync_mounts(root, config, new_config)
    branch = target if branch_path(root, target).is_file() else None
    point_head(root, branch, cid)
    done = (
        f"Switched to branch '{branch}'"
        if branch
        else f"HEAD is now at {format_commit(cid, read_commit(root, cid), True)}"
    )
    return "\n".join([*warnings, done])


def cmd_ls_files(root: Path, cwd: Path, args) -> str:
    tree = index_tree(root)
    if args.format:
        return "\n".join(
            f"{formats.format_of(lookup(tree, p)):<7} {p}" for p in tree_paths(tree)
        )
    return "\n".join(tree_paths(tree))


def cmd_ls_tree(root: Path, cwd: Path, args) -> str:
    tree = index_id(root) if args.rev is None else tree_of(root, args.rev)
    if tree is None:
        raise FFError("nothing staged or committed yet")
    return show(load_tree(root, tree), values=args.values, references=args.refs)


def cmd_cat_file(root: Path, cwd: Path, args) -> str:
    oid = object_of(root, args.object)
    obj = get_object(root, oid)
    return obj["type"] if args.t else format_json(obj)


def cmd_tag(root: Path, cwd: Path, args) -> str:
    """List, create (lightweight, or annotated with -m) or delete tags. The
    target is any revision: HEAD, v1:src/app.py, an object id, another tag."""
    if args.delete:
        if not tag_path(root, args.delete).is_file():
            raise FFError(f"tag '{args.delete}' not found")
        tag_path(root, args.delete).unlink()
        return f"Deleted tag '{args.delete}'"
    if not args.name:
        return "\n".join(tag_line(root, t) if args.verbose else t for t in tags(root))
    if not valid_name(args.name):
        raise FFError(f"'{args.name}' is not a valid tag name")
    if tag_path(root, args.name).exists() and not args.force:
        raise FFError(f"tag '{args.name}' already exists")
    oid = object_of(root, args.target)
    if args.message:
        kind = get_object(root, oid)["type"]
        tag = make_tag(oid, kind, args.name, args.message, author(), int(time.time()))
        oid = save_object(objdir(root), tag)
    write_text(tag_path(root, args.name), oid)
    return ""


def tag_line(root: Path, name: str) -> str:
    """Name, the type and short id of what it tags, an annotation's summary."""
    oid = read_text(tag_path(root, name))
    obj = get_object(root, oid)
    if obj["type"] == "tag":
        return f"{name:<20} {obj['target_type']:<7} {obj['object'][:7]}  {summary(obj)}"
    return f"{name:<20} {obj['type']:<7} {oid[:7]}"


# --- domains ---
def cmd_domain_list(root: Path, cwd: Path, args) -> str:
    config = read_config(root)
    resolved = {
        name: f"{get_object(root, oid)['type']} {oid[:7]}" if oid else None
        for name, oid in resolve_domains(root, config).items()
    }
    return format_domains(config, resolved, submodule_states(root, config))


def cmd_domain_add(root: Path, cwd: Path, args) -> str:
    """Add a domain, or change its version/ref, mount or source."""
    config = read_config(root)
    name = args.name
    if not valid_name(name):
        raise FFError(f"'{name}' is not a valid domain name")
    if not (args.version or args.ref):
        raise FFError("give a version (the ref is <name>-<version>) or --ref")
    ref = args.ref or domain_ref(name, args.version)
    if not valid_name(ref):
        raise FFError(f"'{ref}' is not a valid ref")
    if name == config["self"] and (args.path or args.source):
        raise FFError(f"'{name}' is this repo's own domain; it has no source or mount")

    mounts = dict(config["submodules"])
    if args.path:
        mount = repo_path(root, cwd, args.path)
        others = [m for n, m in mounts.items() if n != name]
        if not mount or any(overlaps(mount, m) for m in others):
            raise FFError(f"can't mount {name} at '{mount or '.'}': it overlaps")
        if any(under(mount, p) for p in tree_paths(index_tree(root))):
            raise FFError(f"'{mount}' has tracked files; `ff rm --cached` them first")
        mounts[name] = mount
    sources = dict(config["sources"])
    if args.source:
        sources[name] = str((cwd / args.source).resolve())

    out = []
    if name in sources and (args.source or ref != config["domains"].get(name)):
        oid = fetch_domain(root, ref, Path(sources[name]), args.rev, args.force)
        out.append(f"fetched {ref} -> {get_object(root, oid)['type']} {oid[:7]}")
    new = {
        **config,
        "domains": {**config["domains"], name: ref},
        "submodules": mounts,
        "sources": sources,
    }
    write_config(root, new)
    return "\n".join(out + sync_mounts(root, config, new))


def cmd_domain_rm(root: Path, cwd: Path, args) -> str:
    """Remove a domain from the project (its tag is kept). A submodule's
    files are removed too, unless they've been modified."""
    config = read_config(root)
    name = args.name
    if name not in config["domains"]:
        raise FFError(f"no domain named '{name}'")
    if name == config["self"]:
        raise FFError(f"'{name}' is this repo's own domain")
    mount = config["submodules"].get(name)
    if mount and submodule_states(root, config).get(mount) == "modified":
        raise FFError(f"submodule files at {mount} are modified")
    drop = lambda table: {k: v for k, v in table.items() if k != name}
    new = {
        **config,
        **{k: drop(config[k]) for k in ("domains", "submodules", "sources")},
    }
    write_config(root, new)
    return "\n".join(sync_mounts(root, config, new))


def cmd_domain_fetch(root: Path, cwd: Path, args) -> str:
    """Fetch domains (all with a source, or the named ones), then sync mounts."""
    config = read_config(root)
    names = args.names or list(config["sources"])
    missing = [n for n in names if n not in config["sources"]]
    if missing:
        raise FFError(f"no source for domain '{missing[0]}'")

    def fetch(name: str) -> str:
        ref = config["domains"][name]
        source = Path(config["sources"][name])
        oid = fetch_domain(root, ref, source, None, args.force)
        return f"fetched {ref} -> {oid[:7]}"

    return "\n".join([fetch(n) for n in names] + sync_mounts(root, None, config))


def cmd_domain_sync(root: Path, cwd: Path, args) -> str:
    """Write each submodule's tree into its mount."""
    config = read_config(root)
    states = submodule_states(root, config)
    modified = [m for m, st in states.items() if st == "modified"]
    if modified and not args.force:
        raise FFError(
            "submodule files are modified (--force overwrites): " + ", ".join(modified)
        )
    return "\n".join(sync_mounts(root, None, config))


def cmd_archive(root: Path, cwd: Path, args) -> str:
    tree = tree_of(root, args.rev)
    out = cwd / args.output
    export_archive(objdir(root), tree, out, indent=2 if args.pretty else None)
    return f"wrote tree {tree[:7]} to {args.output}"


def cmd_unarchive(root: Path, cwd: Path, args) -> str:
    try:
        tree = import_archive(objdir(root), cwd / args.file)
    except ValueError as e:
        raise FFError(str(e)) from None
    return tree


# ===================================================================
# CLI
# ===================================================================


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ff", description="Version control built on Store."
    )
    parser.add_argument("-C", metavar="path", help="run as if started in <path>")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name: str, func, help: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help)
        p.set_defaults(func=func)
        return p

    command("init", cmd_init, "create an empty repository").add_argument(
        "directory", nargs="?", default="."
    )
    command("add", cmd_add, "stage file contents").add_argument("paths", nargs="+")
    rm = command("rm", cmd_rm, "remove files from the index (and working tree)")
    rm.add_argument("paths", nargs="+")
    rm.add_argument("--cached", action="store_true", help="keep the working tree file")
    command("status", cmd_status, "show the working tree status")
    commit = command("commit", cmd_commit, "record staged changes")
    commit.add_argument("-m", "--message", required=True)
    commit.add_argument(
        "-a", "--all", action="store_true", help="stage tracked changes first"
    )
    log = command("log", cmd_log, "show commit history")
    log.add_argument("rev", nargs="?")
    log.add_argument("--oneline", action="store_true")
    log.add_argument("-n", type=int, help="limit the number of commits")
    command("show", cmd_show, "show a commit, tag, tree or any object").add_argument(
        "rev", nargs="?", default="HEAD"
    )
    diff = command("diff", cmd_diff, "show changes")
    diff.add_argument("revs", nargs="*")
    diff.add_argument("--staged", "--cached", action="store_true", help="HEAD vs index")
    branch = command("branch", cmd_branch, "list, create or delete branches")
    branch.add_argument("name", nargs="?")
    branch.add_argument("start", nargs="?")
    branch.add_argument("-d", "--delete", metavar="name")
    checkout = command("checkout", cmd_checkout, "switch branches or commits")
    checkout.add_argument("target", nargs="?")
    checkout.add_argument(
        "-b", metavar="new_branch", help="create and switch to a branch"
    )
    tag = command("tag", cmd_tag, "list, create or delete tags of any object")
    tag.add_argument("name", nargs="?")
    tag.add_argument(
        "target", nargs="?", default="HEAD", help="any revision, e.g. HEAD:src/app.py"
    )
    tag.add_argument("-m", "--message", help="make an annotated tag")
    tag.add_argument("-d", "--delete", metavar="name")
    tag.add_argument("-f", "--force", action="store_true", help="replace a tag")
    tag.add_argument("-v", "--verbose", action="store_true", help="list targets")

    domain = command("domain", cmd_domain_list, "list or change the project's domains")
    dsub = domain.add_subparsers(dest="action")
    dadd = dsub.add_parser("add", help="add or update a domain")
    dadd.set_defaults(func=cmd_domain_add)
    dadd.add_argument("name")
    dadd.add_argument("version", nargs="?", help="the ref becomes <name>-<version>")
    dadd.add_argument("--ref", help="use this ref instead of <name>-<version>")
    dadd.add_argument("--source", help="ff repo or archive file to fetch from")
    dadd.add_argument("--rev", help="revision in the source (default: the ref)")
    dadd.add_argument("--path", help="mount it as a submodule at this path")
    dadd.add_argument("-f", "--force", action="store_true", help="move an existing tag")
    drm = dsub.add_parser("rm", help="remove a domain")
    drm.set_defaults(func=cmd_domain_rm)
    drm.add_argument("name")
    dfetch = dsub.add_parser("fetch", help="fetch domains from their sources")
    dfetch.set_defaults(func=cmd_domain_fetch)
    dfetch.add_argument("names", nargs="*")
    dfetch.add_argument("-f", "--force", action="store_true", help="move changed tags")
    dsync = dsub.add_parser("sync", help="write submodules into their mounts")
    dsync.set_defaults(func=cmd_domain_sync)
    dsync.add_argument("-f", "--force", action="store_true", help="overwrite edits")

    ls_files = command("ls-files", cmd_ls_files, "list tracked files")
    ls_files.add_argument(
        "-f", "--format", action="store_true", help="show each file's format"
    )
    ls_tree = command("ls-tree", cmd_ls_tree, "draw a tree's store (index by default)")
    ls_tree.add_argument("rev", nargs="?", help="commit revision or tree id")
    ls_tree.add_argument("--values", action="store_true", help="show line contents")
    ls_tree.add_argument("--refs", action="store_true", help="show reference tables")
    cat = command("cat-file", cmd_cat_file, "print an object")
    cat.add_argument("object")
    cat.add_argument("-t", action="store_true", help="print only the object's type")
    arch = command(
        "archive", cmd_archive, "write a tree and all its objects to one file"
    )
    arch.add_argument(
        "rev", nargs="?", default="HEAD", help="commit revision or tree id"
    )
    arch.add_argument(
        "-o", "--output", required=True, help="file to write (.gz to compress)"
    )
    arch.add_argument("--pretty", action="store_true", help="indent the JSON")
    command(
        "unarchive", cmd_unarchive, "import an archive's objects; prints its tree id"
    ).add_argument("file")
    return parser


def run(argv: list[str], cwd: Path) -> str:
    args = build_parser().parse_args(argv)
    cwd = (cwd / args.C).resolve() if args.C else cwd.resolve()
    if args.command == "init":
        return cmd_init(cwd, args)
    return args.func(find_root(cwd), cwd, args)


def main(argv: list[str] | None = None) -> None:
    try:
        output = run(sys.argv[1:] if argv is None else argv, Path.cwd())
    except FFError as e:
        sys.exit(f"fatal: {e}")
    if output:
        print(output)


if __name__ == "__main__":
    main()
