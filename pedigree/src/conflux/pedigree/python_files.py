"""PythonFiles: the text of the Python files to scan, as data.

Not conflux's `vcs.files.Tree` (a file as a CRDT of lines): this is just
each file's text, keyed by path relative to where the command runs, and
how to name the module each one is imported as. It comes from the work
tree, or from a revision read straight out of the nearest repository's
objects (cit or git, see `fancy_data_store.source_control`): nothing is checked
out or written to disk.

    read_python_files(paths)            from disk
    read_python_files_at(rev, paths)    at a revision (None: from disk)
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath

from conflux.vcs.cit_util import find_source_control
from fancy_data_store.source_control import SourceControlError, is_under
from fancy_types.lists import as_list

SKIPPED_DIRS = frozenset({"__pycache__", "build", "dist", "node_modules"})

PathOrPaths = str | PurePath | Iterable[str | PurePath]


class PythonFilesError(ValueError):
    """A revision or path can't be read."""


@dataclass(frozen=True)
class PythonFiles:
    """Python files' text by path, and the module name of each path."""

    texts: Mapping[PurePath, str]
    module_of: Callable[[PurePath], str]


def path_strings(paths: PathOrPaths) -> list[str]:
    """Paths as strings; none means here (".")."""
    return [str(p) for p in as_list(paths)] or ["."]


def module_name(path: PurePath, is_package: Callable[[PurePath], bool]) -> str:
    """The name a file is imported as: its stem, under every enclosing
    folder that is a package (holds an `__init__.py`)."""
    parts = [] if path.name == "__init__.py" else [path.stem]
    folder = path.parent
    while folder != folder.parent and is_package(folder):
        parts.insert(0, folder.name)
        folder = folder.parent
    return ".".join(parts) or path.parent.name


def is_scannable(path: PurePath) -> bool:
    """A Python file outside hidden, cache, and build folders."""
    return path.suffix == ".py" and not any(
        p.startswith(".") and p not in (".", "..") or p in SKIPPED_DIRS
        for p in path.parts[:-1]
    )


def python_files_of(
    texts: Mapping[PurePath, str], all_paths: Iterable[PurePath]
) -> PythonFiles:
    """Files read from a repository: a folder is a package when one of
    `all_paths` is its `__init__.py`."""
    packages = {p.parent for p in all_paths if p.name == "__init__.py"}
    return PythonFiles(dict(texts), lambda p: module_name(p, packages.__contains__))


# ===================================================================
# From disk
# ===================================================================


def find_python_files(path: Path) -> list[Path]:
    """`path` if it's a file, else the scannable Python files under it."""
    if path.is_file():
        return [path]
    return sorted(f for f in path.rglob("*.py") if is_scannable(f.relative_to(path)))


def is_package_on_disk(folder: PurePath) -> bool:
    return (Path(folder) / "__init__.py").is_file()


def read_python_files(paths: PathOrPaths = ".") -> PythonFiles:
    """The Python files under one path or several, as they are on disk.

    Raises:
        PythonFilesError: If a path doesn't exist.
    """
    found: dict[Path, Path] = {}
    for p in map(Path, path_strings(paths)):
        if not p.exists():
            raise PythonFilesError(f"no such file or folder: {p}")
        for f in find_python_files(p):
            found.setdefault(f.resolve(), f)
    return PythonFiles(
        {f: f.read_text() for f in found.values()},
        lambda p: module_name(Path(p).resolve(), is_package_on_disk),
    )


# ===================================================================
# At a revision
# ===================================================================


def read_python_files_at(
    rev: str | None, paths: PathOrPaths = ".", cwd: Path = Path(".")
) -> PythonFiles:
    """The Python files under `paths` (relative to `cwd`) at a revision of
    the nearest repository; on disk when `rev` is None. A path that isn't
    in the revision holds no files there.

    Raises:
        PythonFilesError: If there's no repository, or it can't read the
            revision.
    """
    if rev is None:
        return read_python_files(paths)
    roots = [os.path.normpath(p) for p in path_strings(paths)]
    try:
        repo = find_source_control(cwd)
        here = cwd.resolve()
        every = {
            PurePosixPath(os.path.relpath(repo.root / path, here)): blob_id
            for path, blob_id in repo.list_files(rev).items()
        }
        inside = {p: b for p, b in every.items() if p.parts[0] != ".."}
        python = {
            p: b
            for p, b in inside.items()
            if is_under(str(p), roots) and is_scannable(p)
        }
        blobs = repo.read_blobs(python.values())
    except SourceControlError as error:
        raise PythonFilesError(str(error)) from None
    texts = {p: blobs[b].decode() for p, b in python.items()}
    return python_files_of(texts, every)
