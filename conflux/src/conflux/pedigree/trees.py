"""Trees: the Python files to scan, as data.

A Tree is the text of some Python files, keyed by path (relative to where
the command runs), and how to name the module each one is. It comes from
the work tree, or from a revision read straight out of the repository's
objects: nothing is checked out or written to disk.

    work_tree(paths)            files on disk
    git_tree(rev, paths)        a git revision (ls-tree, cat-file)
    tree_at(rev, paths)         a revision of whichever repository is
                                nearest: cit (see `vcs.cit_tree`) or git
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath

SKIPPED_DIRS = frozenset({"__pycache__", "build", "dist", "node_modules"})
REPOSITORY_MARKERS = {".cc": "cit", ".git": "git"}


class TreeError(ValueError):
    """A revision or path can't be read."""


# TODO: Tree of what?  this a version control tree?  use conflux's tree.
@dataclass(frozen=True)
class Tree:
    """Python files' text by path, and the module name of each path."""

    files: Mapping[PurePath, str]
    module_of: Callable[[PurePath], str]


# TODO: list of what?  just make member methods if this is specific.  if not put it in a common utility module.
def as_list(paths: str | PurePath | Iterable[str | PurePath]) -> list[str]:
    if isinstance(paths, (str, PurePath)):
        return [str(paths)]
    return [str(p) for p in paths] or ["."]


def module_name(path: PurePath, is_package: Callable[[PurePath], bool]) -> str:
    """The name a file is imported as: its stem, under every enclosing
    folder that is a package (holds an `__init__.py`)."""
    parts = [] if path.name == "__init__.py" else [path.stem]
    folder = path.parent
    while folder != folder.parent and is_package(folder):
        parts.insert(0, folder.name)
        folder = folder.parent
    return ".".join(parts) or path.parent.name


def wanted(path: PurePath) -> bool:
    """A Python file outside hidden, cache, and build folders."""
    return path.suffix == ".py" and not any(
        p.startswith(".") and p not in (".", "..") or p in SKIPPED_DIRS
        for p in path.parts[:-1]
    )


# ===================================================================
# The work tree
# ===================================================================


# TODO get_python_files?  clarify the purpose of this function.
def python_files(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    return sorted(f for f in path.rglob("*.py") if wanted(f.relative_to(path)))


# TODO: is this a test?  is_on_disk?
def on_disk(folder: PurePath) -> bool:
    return (Path(folder) / "__init__.py").is_file()


# TODO.  work_tree sounds like a noun.  this does stuff. get_work_tree?  generate_work_tree?
def work_tree(paths: str | PurePath | Iterable[str | PurePath] = ".") -> Tree:
    """The Python files under one path or several, as they are on disk.

    Raises:
        TreeError: If a path doesn't exist.
    """
    found: dict[Path, Path] = {}
    for p in map(Path, as_list(paths)):
        if not p.exists():
            raise TreeError(f"no such file or folder: {p}")
        for f in python_files(p):
            found.setdefault(f.resolve(), f)
    return Tree(
        {f: f.read_text() for f in found.values()},
        lambda p: module_name(Path(p).resolve(), on_disk),
    )


def listed_tree(texts: Mapping[PurePath, str], all_paths: Iterable[PurePath]) -> Tree:
    """A tree of files read from a repository: modules are named by the
    `__init__.py` files among `all_paths`."""
    packages = {p.parent for p in all_paths if p.name == "__init__.py"}
    return Tree(dict(texts), lambda p: module_name(p, packages.__contains__))


# ===================================================================
# Git
# ===================================================================


# TODO: . Put this in a utility module for git interactions.  do a similar one for cit.
# ALso make the git command accept strings and lists mixed so ["ls-tree", "-r", "-z", rev, "--", *paths] and "ls-tree -r -z rev -- {*paths}" both work. favor strings in calling for clarity.
def git(args: list[str], cwd: Path, data: bytes | None = None) -> bytes:
    try:
        done = subprocess.run(
            ["git", *args], cwd=cwd, input=data, capture_output=True, check=True
        )
    except FileNotFoundError:
        raise TreeError("git isn't installed") from None
    except subprocess.CalledProcessError as error:
        message = error.stderr.decode().strip() or f"git {args[0]} failed"
        raise TreeError(message) from None
    return done.stdout


def ls_tree(rev: str, paths: list[str], cwd: Path) -> dict[PurePosixPath, str]:
    """Each blob's path (relative to `cwd`) and id, under `paths`."""
    out = git(["ls-tree", "-r", "-z", rev, "--", *paths], cwd)
    entries = {}
    for record in out.decode().split("\0"):
        if not record:
            continue
        meta, _, path = record.partition("\t")
        _, kind, oid = meta.split()
        if kind == "blob":
            entries[PurePosixPath(path)] = oid
    return entries


def cat_files(oids: Iterable[str], cwd: Path) -> dict[str, bytes]:
    """Blobs by id, read in one `git cat-file --batch`."""
    oids = sorted(set(oids))
    if not oids:
        return {}
    out = git(["cat-file", "--batch"], cwd, "".join(f"{o}\n" for o in oids).encode())
    found, at = {}, 0
    for oid in oids:
        header_end = out.index(b"\n", at)
        _, _, size = out[at:header_end].decode().split()
        start = header_end + 1
        found[oid] = out[start : start + int(size)]
        at = start + int(size) + 1
    return found


def git_tree(
    rev: str,
    paths: str | PurePath | Iterable[str | PurePath] = ".",
    cwd: Path = Path("."),
) -> Tree:
    """The Python files under `paths` at a git revision.

    Raises:
        TreeError: If git can't read it.
    """
    entries = ls_tree(rev, as_list(paths), cwd)
    py = {p: oid for p, oid in entries.items() if wanted(p)}
    blobs = cat_files(py.values(), cwd)
    inits = ls_tree(rev, ["."], cwd)
    return listed_tree({p: blobs[oid].decode() for p, oid in py.items()}, inits)


# ===================================================================
# Whichever repository is here
# ===================================================================


def repository_kind(cwd: Path) -> str | None:
    """ "cit" or "git": the nearest repository at or above `cwd`."""
    cwd = cwd.resolve()
    for folder in (cwd, *cwd.parents):
        for marker, kind in REPOSITORY_MARKERS.items():
            if (folder / marker).exists():
                return kind
    return None


def tree_at(
    rev: str | None,
    paths: str | PurePath | Iterable[str | PurePath] = ".",
    cwd: Path = Path("."),
) -> Tree:
    """The Python files under `paths` at a revision of the nearest
    repository, or in the work tree when `rev` is None.

    Raises:
        TreeError: If there's no repository, or it can't read the revision.
    """
    if rev is None:
        return work_tree(paths)
    kind = repository_kind(cwd)
    if kind == "git":
        return git_tree(rev, paths, cwd)
    if kind == "cit":
        from .vcs import cit_tree

        return cit_tree(rev, as_list(paths), cwd)
    raise TreeError(f"no repository here to read {rev!r} from")
