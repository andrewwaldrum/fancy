"""The one place pedigree meets cit: making `.pp` a cit store, and
committing to it. Everything else in pedigree works on plain folders."""

from __future__ import annotations

import os
from pathlib import Path


def project_of(pp: Path):
    """The cit repository holding the store's folder, or None."""
    from conflux.vcs.repo import RepoError, open_repo

    try:
        return open_repo(pp.resolve().parent)
    except RepoError:
        return None


def is_versioned(pp: Path) -> bool:
    from conflux.vcs.repo import is_repo_dir

    return is_repo_dir(pp)


def setup(root: Path) -> None:
    """A new store's files: an empty snapshot, unless there is one."""
    from . import store

    if not (root / store.STATE).exists():
        store.save(root, store.empty())


def init(pp: Path, *, author: str, time: int) -> str:
    """Makes the store a cit store of the project around it, declared as a
    store domain; or, outside any cit repository, just the folder."""
    from conflux.vcs import stores

    project = project_of(pp)
    if project is None:
        pp.mkdir(parents=True, exist_ok=True)
        return f"made {pp} (no cit repository around it, so it isn't versioned)"
    path = Path(os.path.relpath(pp.resolve(), project.root)).as_posix()
    try:
        _, how = stores.init_store(
            project, path, "pedigree", setup, author=author, time=time
        )
    except stores.StoreError as error:
        return str(error)
    return f"{how}: {pp}"


def commit(pp: Path, message: str, *, author: str, time: int) -> str | None:
    """Commits everything in the store if it's a cit store; the commit id,
    or None if it isn't one or nothing changed."""
    if not is_versioned(pp):
        return None
    from conflux.vcs import stores
    from conflux.vcs.repo import open_repo

    return stores.commit_all(open_repo(pp), message, author=author, time=time)
