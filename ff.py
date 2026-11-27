"""ff: version control built on Store.

The working tree is read into a Store: text files become lists of lines,
binary files stay bytes, and directories become nested dicts, which the
store's sharded mode keeps as their own Stores (like git trees). Stores are
written to .ff/objects as a content-addressed object graph (see objects.py),
so an unchanged line, file or directory is stored once across all versions.

    .ff/HEAD               "ref: refs/heads/main", or a commit id when detached
    .ff/refs/heads/<name>  commit id of each branch
    .ff/index              tree id of the staging area
    .ff/objects/ab/cdef..  objects, as canonical JSON

Commands mirror git: init, add, rm, status, commit, log, show, diff, branch,
checkout, ls-files, ls-tree, cat-file.

Style: pure functions over plain data (Files = {path: value}); the IO lives
in small functions at the edges (read_*/write_*/save_*/load_*), and each
command composes them and returns its output as a string.

Requires Python 3.10+.
"""

import argparse
import difflib
import getpass
import json
import os
import sys
import time
from dataclasses import dataclass
from fnmatch import fnmatch
from functools import lru_cache, partial
from itertools import groupby
from pathlib import Path
from typing import Any, Iterator, Mapping

from objects import Object, Objects, canonical, decode_store, encode_store, make_commit, object_id
from store import Store, dict_to_store, format_json, show, store_to_dict, union

FF_DIR = ".ff"
DEFAULT_BRANCH = "main"
ALWAYS_IGNORED = (FF_DIR, ".git", "__pycache__", ".DS_Store")
MISSING = object()

Files = dict[str, Any]  # repo-relative posix path -> file value


class FFError(Exception):
    """A user-facing failure; printed as `fatal: ...`."""


# ===================================================================
# Pure: file values, trees, comparisons, formatting
# ===================================================================

def decode_file(data: bytes) -> Any:
    """Text becomes a list of lines (line endings kept, so it's lossless)."""
    try:
        return data.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return data


def encode_file(value: Any) -> bytes:
    return value if isinstance(value, bytes) else "".join(value).encode("utf-8")


def path_parts(path: str) -> list[str]:
    return path.split("/")


def nest(files: Files) -> dict:
    """{"a/b.txt": v} -> {"a": {"b.txt": v}}, entries sorted git-style."""
    head = lambda item: path_parts(item[0])[0]
    return {
        name: entry(list(group))
        for name, group in groupby(sorted(files.items(), key=lambda i: path_parts(i[0])), key=head)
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
    return dict_to_store(nest(files), mode="sharded")


def store_files(store: Store) -> Files:
    return flatten(store_to_dict(store))


def under(prefix: str, path: str) -> bool:
    return prefix == "" or path == prefix or path.startswith(prefix + "/")


def select(files: Files, prefixes: list[str]) -> Files:
    return {p: v for p, v in files.items() if any(under(pre, p) for pre in prefixes)}


def tracked(index: Files, files: Files) -> Files:
    """Only the files the index knows about."""
    return {p: v for p, v in files.items() if p in index}


def without(files: Files, paths) -> Files:
    return {p: v for p, v in files.items() if p not in paths}


def changes(old: Files, new: Files) -> dict[str, str]:
    """path -> "new file" | "modified" | "deleted", for paths that differ."""
    def kind(path: str) -> str:
        return "new file" if path not in old else "deleted" if path not in new else "modified"

    paths = sorted(old.keys() | new.keys(), key=path_parts)
    return {p: kind(p) for p in paths if old.get(p, MISSING) != new.get(p, MISSING)}


@dataclass(frozen=True)
class Status:
    staged: dict[str, str]
    unstaged: dict[str, str]
    untracked: list[str]

    @property
    def dirty(self) -> bool:
        return bool(self.staged or self.unstaged)


def status_of(head: Files, index: Files, work: Files) -> Status:
    return Status(
        staged=changes(head, index),
        unstaged=changes(index, tracked(index, work)),
        untracked=sorted(work.keys() - index.keys(), key=path_parts),
    )


def format_status(branch: str | None, head: str | None, status: Status) -> str:
    def section(title: str, items: dict[str, str]) -> list[str]:
        return [title, *(f"\t{kind + ':':<12}{path}" for path, kind in items.items()), ""] if items else []

    where = f"On branch {branch}" if branch else f"HEAD detached at {head[:7]}"
    lines = [
        where,
        *([] if head else ["", "No commits yet"]),
        "",
        *section("Changes to be committed:", status.staged),
        *section("Changes not staged for commit:", status.unstaged),
        *(["Untracked files:", *(f"\t{p}" for p in status.untracked), ""] if status.untracked else []),
    ]
    clean = not (status.dirty or status.untracked)
    return "\n".join(lines + (["nothing to commit, working tree clean"] if clean else [])).rstrip()


def text_lines(value: Any) -> list[str]:
    """Lines for display, each ending in a newline."""
    return [line if line.endswith("\n") else line + "\n" for line in (value or [])]


def diff_file(path: str, old: Any, new: Any) -> str:
    if isinstance(old, bytes) or isinstance(new, bytes):
        return f"Binary files a/{path} and b/{path} differ\n"
    return "".join(
        difflib.unified_diff(
            text_lines(old),
            text_lines(new),
            fromfile="/dev/null" if old is None else f"a/{path}",
            tofile="/dev/null" if new is None else f"b/{path}",
        )
    )


def diff_files(old: Files, new: Files) -> str:
    return "".join(diff_file(p, old.get(p), new.get(p)) for p in changes(old, new)).rstrip("\n")


def format_date(timestamp: int) -> str:
    return time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(timestamp))


def summary(commit: Object) -> str:
    return next(iter(commit["message"].splitlines()), "")


def format_commit(cid: str, commit: Object, oneline: bool = False) -> str:
    if oneline:
        return f"{cid[:7]} {summary(commit)}"
    body = "\n".join(f"    {line}" for line in commit["message"].splitlines())
    return f"commit {cid}\nAuthor: {commit['author']}\nDate:   {format_date(commit['timestamp'])}\n\n{body}\n"


# ===================================================================
# IO: paths, objects, refs, working tree
# ===================================================================

def ff_path(root: Path, *parts: str) -> Path:
    return root.joinpath(FF_DIR, *parts)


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


# --- objects ---
def object_path(root: Path, oid: str) -> Path:
    return ff_path(root, "objects", oid[:2], oid[2:])


def write_object(root: Path, oid: str, obj: Object) -> None:
    path = object_path(root, oid)
    if not path.exists():  # content-addressed: same id, same bytes
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical(obj))


def write_objects(root: Path, objects: Objects) -> None:
    for oid, obj in objects.items():
        write_object(root, oid, obj)


def read_object(root: Path, oid: str) -> Object:
    path = object_path(root, oid)
    if not path.is_file():
        raise FFError(f"no such object: {oid}")
    return json.loads(path.read_bytes())


def save_object(root: Path, obj: Object) -> str:
    oid = object_id(obj)
    write_object(root, oid, obj)
    return oid


def save_store(root: Path, store: Store) -> str:
    oid, objects = encode_store(store)
    write_objects(root, objects)
    return oid


def load_store(root: Path, oid: str) -> Store:
    return decode_store(lru_cache(maxsize=None)(partial(read_object, root)), oid)


def save_tree(root: Path, files: Files) -> str:
    return save_store(root, tree_store(files))


def load_tree(root: Path, tree: str | None) -> Files:
    return store_files(load_store(root, tree)) if tree else {}


def expand_id(root: Path, prefix: str) -> str | None:
    """A full object id from an unambiguous prefix (4+ hex chars)."""
    if len(prefix) < 4 or not all(c in "0123456789abcdef" for c in prefix):
        return None
    folder = ff_path(root, "objects", prefix[:2])
    matches = [prefix[:2] + p.name for p in folder.glob(prefix[2:] + "*")] if folder.is_dir() else []
    if len(matches) > 1:
        raise FFError(f"ambiguous object id: {prefix}")
    return matches[0] if matches else None


# --- refs ---
def branch_path(root: Path, name: str) -> Path:
    return ff_path(root, "refs", "heads", name)


def branches(root: Path) -> list[str]:
    heads = ff_path(root, "refs", "heads")
    return sorted(p.relative_to(heads).as_posix() for p in heads.rglob("*") if p.is_file())


def current_branch(root: Path) -> str | None:
    head = read_text(ff_path(root, "HEAD")) or ""
    return head.removeprefix("ref: refs/heads/") if head.startswith("ref: ") else None


def head_commit(root: Path) -> str | None:
    head = read_text(ff_path(root, "HEAD")) or ""
    return read_text(ff_path(root, head[5:])) if head.startswith("ref: ") else head or None


def move_head(root: Path, cid: str) -> None:
    """Advance the current branch (or a detached HEAD) to `cid`."""
    branch = current_branch(root)
    write_text(branch_path(root, branch) if branch else ff_path(root, "HEAD"), cid)


def point_head(root: Path, branch: str | None, cid: str) -> None:
    write_text(ff_path(root, "HEAD"), f"ref: refs/heads/{branch}" if branch else cid)


def read_commit(root: Path, cid: str) -> Object:
    obj = read_object(root, cid)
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
        head_commit(root) if base == "HEAD"
        else read_text(branch_path(root, base)) or expand_id(root, base)
    )
    if cid is None:
        raise FFError(f"unknown revision: {rev}")
    steps = int(back or 1) if "~" in rev else 0
    walked = [c for c, _ in history(root, cid)][: steps + 1]
    if len(walked) <= steps:
        raise FFError(f"unknown revision: {rev}")
    return walked[steps]


def commit_files(root: Path, cid: str | None) -> Files:
    return load_tree(root, read_commit(root, cid)["tree"]) if cid else {}


# --- index ---
def index_tree(root: Path) -> str | None:
    return read_text(ff_path(root, "index"))


def index_files(root: Path) -> Files:
    return load_tree(root, index_tree(root))


def write_index(root: Path, files: Files) -> str:
    tree = save_tree(root, files)
    write_text(ff_path(root, "index"), tree)
    return tree


# --- working tree ---
def ignore_patterns(root: Path) -> tuple[str, ...]:
    text = read_text(root / ".ffignore") or ""
    custom = (line.strip() for line in text.splitlines())
    return ALWAYS_IGNORED + tuple(p for p in custom if p and not p.startswith("#"))


def is_ignored(patterns: tuple[str, ...], path: str) -> bool:
    return any(fnmatch(path, pat) or any(fnmatch(part, pat) for part in path_parts(path))
               for pat in patterns)


def walk(root: Path) -> Iterator[str]:
    """Every non-ignored file under root, as a repo path."""
    patterns = ignore_patterns(root)
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath).relative_to(root)
        dirnames[:] = sorted(d for d in dirnames if not is_ignored(patterns, (here / d).as_posix()))
        yield from (
            path for path in ((here / f).as_posix() for f in sorted(filenames))
            if not is_ignored(patterns, path)
        )


def work_files(root: Path, prefixes: tuple[str, ...] | list[str] = ("",)) -> Files:
    return {p: decode_file((root / p).read_bytes()) for p in walk(root) if any(under(pre, p) for pre in prefixes)}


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
    return status_of(commit_files(root, head_commit(root)), index_files(root), work_files(root))


# ===================================================================
# Commands: (root, cwd, args) -> output
# ===================================================================

def cmd_init(cwd: Path, args) -> str:
    root = (cwd / args.directory).resolve()
    if ff_path(root).exists():
        raise FFError(f"{ff_path(root)} already exists")
    ff_path(root, "objects").mkdir(parents=True)
    ff_path(root, "refs", "heads").mkdir(parents=True)
    point_head(root, DEFAULT_BRANCH, "")
    return f"Initialized empty ff repository in {ff_path(root)}"


def stage(index: Files, work: Files, gone: set[str]) -> Files:
    """New index: work files added or updated, `gone` paths removed."""
    return without({**index, **work}, gone)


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
        index = index_files(root)
        work = work_files(root)
        write_index(root, stage(index, tracked(index, work), index.keys() - work.keys()))
    parent = head_commit(root)
    tree = index_tree(root) or save_tree(root, {})
    if (read_commit(root, parent)["tree"] if parent else save_tree(root, {})) == tree:
        return "nothing to commit, working tree clean"
    commit = make_commit(tree, [parent] if parent else [], args.message, author(), int(time.time()))
    cid = save_object(root, commit)
    move_head(root, cid)
    root_note = "" if parent else " (root-commit)"
    return f"[{current_branch(root) or 'detached HEAD'}{root_note} {cid[:7]}] {summary(commit)}"


def cmd_log(root: Path, cwd: Path, args) -> str:
    start = resolve(root, args.rev) if args.rev else head_commit(root)
    if start is None:
        raise FFError(f"your current branch '{current_branch(root)}' does not have any commits yet")
    commits = list(history(root, start))[: args.n] if args.n else history(root, start)
    return "\n".join(format_commit(cid, c, args.oneline) for cid, c in commits).rstrip()


def cmd_show(root: Path, cwd: Path, args) -> str:
    cid = resolve(root, args.rev)
    commit = read_commit(root, cid)
    parent = commit["parents"][0] if commit["parents"] else None
    return format_commit(cid, commit) + "\n" + diff_files(commit_files(root, parent), commit_files(root, cid))


def cmd_diff(root: Path, cwd: Path, args) -> str:
    """No revs: index vs work. --staged: HEAD vs index. One rev: rev vs work. Two: rev vs rev."""
    index = index_files(root)
    if args.staged:
        old, new = commit_files(root, head_commit(root)), index
    elif len(args.revs) == 2:
        old, new = (commit_files(root, resolve(root, r)) for r in args.revs)
    elif len(args.revs) == 1:
        old = commit_files(root, resolve(root, args.revs[0]))
        new = {p: v for p, v in work_files(root).items() if p in index or p in old}
    else:
        old, new = index, tracked(index, work_files(root))
    return diff_files(old, new)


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
        raise FFError(f"not a valid object name: '{current_branch(root)}' has no commits yet")
    write_text(branch_path(root, name), resolve(root, start))


def cmd_checkout(root: Path, cwd: Path, args) -> str:
    status = current_status(root)
    if status.dirty:
        raise FFError("your local changes would be overwritten by checkout; commit them first")
    if args.b:
        create_branch(root, args.b, args.target or "HEAD")
    target = args.b or args.target
    if not target:
        raise FFError("checkout needs a branch or commit")
    cid = resolve(root, target)
    files = commit_files(root, cid)
    clobbered = [p for p in status.untracked if p in files]
    if clobbered:
        raise FFError("untracked files would be overwritten by checkout: " + ", ".join(clobbered))
    current = index_files(root)
    remove_work(root, current.keys() - files.keys())
    write_work(root, {p: v for p, v in files.items() if current.get(p, MISSING) != v})
    write_text(ff_path(root, "index"), read_commit(root, cid)["tree"])
    branch = target if branch_path(root, target).is_file() else None
    point_head(root, branch, cid)
    return f"Switched to branch '{branch}'" if branch else f"HEAD is now at {format_commit(cid, read_commit(root, cid), True)}"


def cmd_ls_files(root: Path, cwd: Path, args) -> str:
    return "\n".join(index_files(root))


def cmd_ls_tree(root: Path, cwd: Path, args) -> str:
    tree = index_tree(root) if args.rev is None else read_commit(root, resolve(root, args.rev))["tree"]
    if tree is None:
        raise FFError("nothing staged or committed yet")
    return show(load_store(root, tree), values=args.values, references=args.refs)


def cmd_cat_file(root: Path, cwd: Path, args) -> str:
    oid = expand_id(root, args.object) or resolve(root, args.object)
    obj = read_object(root, oid)
    return obj["type"] if args.t else format_json(obj)


# ===================================================================
# CLI
# ===================================================================

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ff", description="Version control built on Store.")
    parser.add_argument("-C", metavar="path", help="run as if started in <path>")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name: str, func, help: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help)
        p.set_defaults(func=func)
        return p

    command("init", cmd_init, "create an empty repository").add_argument("directory", nargs="?", default=".")
    command("add", cmd_add, "stage file contents").add_argument("paths", nargs="+")
    rm = command("rm", cmd_rm, "remove files from the index (and working tree)")
    rm.add_argument("paths", nargs="+")
    rm.add_argument("--cached", action="store_true", help="keep the working tree file")
    command("status", cmd_status, "show the working tree status")
    commit = command("commit", cmd_commit, "record staged changes")
    commit.add_argument("-m", "--message", required=True)
    commit.add_argument("-a", "--all", action="store_true", help="stage tracked changes first")
    log = command("log", cmd_log, "show commit history")
    log.add_argument("rev", nargs="?")
    log.add_argument("--oneline", action="store_true")
    log.add_argument("-n", type=int, help="limit the number of commits")
    command("show", cmd_show, "show a commit and its changes").add_argument("rev", nargs="?", default="HEAD")
    diff = command("diff", cmd_diff, "show changes")
    diff.add_argument("revs", nargs="*")
    diff.add_argument("--staged", "--cached", action="store_true", help="HEAD vs index")
    branch = command("branch", cmd_branch, "list, create or delete branches")
    branch.add_argument("name", nargs="?")
    branch.add_argument("start", nargs="?")
    branch.add_argument("-d", "--delete", metavar="name")
    checkout = command("checkout", cmd_checkout, "switch branches or commits")
    checkout.add_argument("target", nargs="?")
    checkout.add_argument("-b", metavar="new_branch", help="create and switch to a branch")
    command("ls-files", cmd_ls_files, "list tracked files")
    ls_tree = command("ls-tree", cmd_ls_tree, "draw a tree's store (index by default)")
    ls_tree.add_argument("rev", nargs="?")
    ls_tree.add_argument("--values", action="store_true", help="show line contents")
    ls_tree.add_argument("--refs", action="store_true", help="show reference tables")
    cat = command("cat-file", cmd_cat_file, "print an object")
    cat.add_argument("object")
    cat.add_argument("-t", action="store_true", help="print only the object's type")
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
