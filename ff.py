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
    .ff/index              tree id of the staging area
    .ff/objects/ab/cdef..  objects, as canonical JSON

Commands mirror git: init, add, rm, status, commit, log, show, diff, branch,
checkout, ls-files, ls-tree, cat-file; plus archive/unarchive to move a tree
in and out as a single file.

Style: pure functions over plain data (Files = {path: value}, trees =
Stores); the IO lives in small functions at the edges (read_*/write_*/
save_*/load_*), and each command composes them and returns its output.

Requires Python 3.10+.
"""

import argparse
import difflib
import getpass
import os
import sys
import time
from dataclasses import dataclass
from fnmatch import fnmatch
from functools import reduce
from itertools import groupby
from pathlib import Path
from typing import Any, Iterator, Mapping

import formats
from objects import (
    MissingObject,
    export_archive,
    import_archive,
    load_store,
    read_object,
    save_object,
    save_store,
)
from store import (
    Object,
    Store,
    diff_values,
    format_changes,
    format_json,
    show,
    to_store,
    union,
)

FF_DIR = ".ff"
DEFAULT_BRANCH = "main"
ALWAYS_IGNORED = (FF_DIR, ".git", "__pycache__", ".DS_Store")
EMPTY_TREE = to_store({}, mode="sharded")

Files = dict[str, Any]  # repo-relative posix path -> file value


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
    return flatten(tree.value())


def is_dir(shape: Any) -> bool:
    """Directories are dict Stores; files are list Stores (text), leaves
    (binary) or Parsed nodes (structured)."""
    return isinstance(shape, Store) and shape.kind is dict


def tree_paths(tree: Store, prefix: str = "") -> list[str]:
    """Every file path in a tree, without reading any file."""
    return [
        path
        for name, shape in tree.structure.items()
        for path in (
            tree_paths(shape, f"{prefix}{name}/") if is_dir(shape) else [prefix + name]
        )
    ]


def lookup(tree: Store, path: str) -> Any:
    """A file's value by path, or None. Only that file is read."""
    *dirs, name = path_parts(path)
    folder = reduce(lambda s, d: s.structure.get(d) if is_dir(s) else None, dirs, tree)
    return folder[name] if is_dir(folder) and name in folder.structure else None


# ===================================================================
# Pure: comparing trees by id
# ===================================================================


def tree_changes(old: Store, new: Store, prefix: str = "") -> dict[str, str]:
    """path -> "new file" | "modified" | "deleted". Equal subtrees are skipped by id."""
    if old.id == new.id:
        return {}
    names = [*old.structure, *(n for n in new.structure if n not in old.structure)]
    return union(
        entry_changes(old.structure.get(n), new.structure.get(n), prefix + n)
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


@dataclass(frozen=True)
class Status:
    staged: dict[str, str]
    unstaged: dict[str, str]
    untracked: list[str]

    @property
    def dirty(self) -> bool:
        return bool(self.staged or self.unstaged)


def status_of(head: Store, index: Store, work: Files) -> Status:
    paths = set(tree_paths(index))
    return Status(
        staged=changes(head, index),
        unstaged=changes(index, tree_store(tracked(paths, work))),
        untracked=sorted(work.keys() - paths, key=path_parts),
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
        *section("Changes not staged for commit:", status.unstaged),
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
    tree: str, parents: list[str], message: str, author: str, timestamp: int
) -> Object:
    return {
        "type": "commit",
        "tree": tree,
        "parents": parents,
        "message": message,
        "author": author,
        "timestamp": timestamp,
    }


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


def resolve(root: Path, rev: str) -> str:
    """HEAD, a branch, or an id prefix, optionally followed by ~N."""
    base, _, back = rev.partition("~")
    cid = (
        head_commit(root)
        if base == "HEAD"
        else read_text(branch_path(root, base)) or expand_id(root, base)
    )
    if cid is None:
        raise FFError(f"unknown revision: {rev}")
    steps = int(back or 1) if "~" in rev else 0
    walked = [c for c, _ in history(root, cid)][: steps + 1]
    if len(walked) <= steps:
        raise FFError(f"unknown revision: {rev}")
    return walked[steps]


def tree_of(root: Path, rev: str) -> str:
    """The tree id of a commit revision, or `rev` itself if it names a tree."""
    oid = expand_id(root, rev)
    if oid and get_object(root, oid)["type"] == "store":
        return oid
    return read_commit(root, resolve(root, rev))["tree"]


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


def walk(root: Path) -> Iterator[str]:
    """Every non-ignored file under root, as a repo path."""
    patterns = ignore_patterns(root)
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath).relative_to(root)
        dirnames[:] = sorted(
            d for d in dirnames if not is_ignored(patterns, (here / d).as_posix())
        )
        yield from (
            path
            for path in ((here / f).as_posix() for f in sorted(filenames))
            if not is_ignored(patterns, path)
        )


def work_files(root: Path, prefixes: tuple[str, ...] | list[str] = ("",)) -> Files:
    rules = format_rules(root)
    return {
        p: decode_file((root / p).read_bytes(), format_for(rules, p))
        for p in walk(root)
        if any(under(pre, p) for pre in prefixes)
    }


def write_work(root: Path, files: Files) -> None:
    for path, value in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(encode_file(value))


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
    return status_of(
        commit_tree(root, head_commit(root)), index_tree(root), work_files(root)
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
    point_head(root, DEFAULT_BRANCH, "")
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
    if (read_commit(root, parent)["tree"] if parent else EMPTY_TREE.id) == tree:
        return "nothing to commit, working tree clean"
    commit = make_commit(
        tree, [parent] if parent else [], args.message, author(), int(time.time())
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
    cid = resolve(root, args.rev)
    obj = get_object(root, cid)
    if obj["type"] == "commit":
        return cmd_show_commit(root, cwd, args)
    return obj


def cmd_show_commit(root: Path, cwd: Path, args) -> str:
    cid = resolve(root, args.rev)
    commit = read_commit(root, cid)
    parent = commit["parents"][0] if commit["parents"] else None
    return (
        format_commit(cid, commit)
        + "\n"
        + diff_trees(commit_tree(root, parent), commit_tree(root, cid))
    )


def cmd_diff(root: Path, cwd: Path, args) -> str:
    """No revs: index vs work. --staged: HEAD vs index. One rev: rev vs work. Two: rev vs rev."""
    if args.staged:
        return diff_trees(commit_tree(root, head_commit(root)), index_tree(root))
    if len(args.revs) == 2:
        return diff_trees(*(commit_tree(root, resolve(root, r)) for r in args.revs))
    index = index_tree(root)
    if len(args.revs) == 1:
        old = commit_tree(root, resolve(root, args.revs[0]))
        paths = {*tree_paths(index), *tree_paths(old)}
        return diff_trees(old, tree_store(tracked(paths, work_files(root))))
    return diff_trees(
        index, tree_store(tracked(set(tree_paths(index)), work_files(root)))
    )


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
    if branch_path(root, name).exists():
        raise FFError(f"a branch named '{name}' already exists")
    if head_commit(root) is None:
        raise FFError(
            f"not a valid object name: '{current_branch(root)}' has no commits yet"
        )
    write_text(branch_path(root, name), resolve(root, start))


def cmd_checkout(root: Path, cwd: Path, args) -> str:
    status = current_status(root)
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
    clobbered = sorted(set(status.untracked) & set(tree_paths(new)))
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
    branch = target if branch_path(root, target).is_file() else None
    point_head(root, branch, cid)
    return (
        f"Switched to branch '{branch}'"
        if branch
        else f"HEAD is now at {format_commit(cid, read_commit(root, cid), True)}"
    )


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
    oid = expand_id(root, args.object) or resolve(root, args.object)
    obj = get_object(root, oid)
    return obj["type"] if args.t else format_json(obj)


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
    command("show", cmd_show, "show a commit and its changes").add_argument(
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
