"""The one place pedigree meets ff: making the store (`.pp`) an ff store,
and committing to it. Everything else in pedigree works on plain folders.

    init_store(pp)              make it an ff store of the project around it
    commit_store(pp, message)   commit everything in it, if it's an ff store
    is_ff_store(pp)
"""

from __future__ import annotations

import os
from pathlib import Path


def find_project_repo(pp: Path):
    """The ff repository holding the store's folder, or None."""
    from ff.repo import RepoError, open_repo

    try:
        return open_repo(pp.resolve().parent)
    except RepoError:
        return None


def is_ff_store(pp: Path) -> bool:
    from ff.repo import is_repo_dir

    return is_repo_dir(pp)


def write_empty_store(root: Path) -> None:
    """A new store's files: an empty snapshot, unless there is one."""
    from . import store

    if not (root / store.STATE).exists():
        store.save(root, store.empty())


def init_store(pp: Path, *, author: str, time: int) -> str:
    """Makes the store an ff store of the project around it, declared as a
    store domain; or, outside any ff repository, just the folder. Returns
    what it did."""
    from ff import stores

    project = find_project_repo(pp)
    if project is None:
        pp.mkdir(parents=True, exist_ok=True)
        return f"made {pp} (no ff repository around it, so it isn't versioned)"
    path = Path(os.path.relpath(pp.resolve(), project.root)).as_posix()
    try:
        _, how = stores.init_store(
            project, path, "pedigree", write_empty_store, author=author, time=time
        )
    except stores.StoreError as error:
        return str(error)
    return f"{how}: {pp}"


def commit_store(pp: Path, message: str, *, author: str, time: int) -> str | None:
    """Commits everything in the store if it's an ff store; the commit id,
    or None if it isn't one or nothing changed."""
    if not is_ff_store(pp):
        return None
    from ff.repo import open_repo

    from ff import stores

    return stores.commit_all(open_repo(pp), message, author=author, time=time)
