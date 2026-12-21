"""The one place pedigree meets cit: making `.pp` a cit store, and
committing to it. Everything else in pedigree works on plain folders."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath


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


def cit_tree(rev: str, paths: list[str], cwd: Path):
    """The Python files under `paths` (relative to `cwd`) at a cit
    revision, read from its objects: nothing is checked out.

    Raises:
        TreeError: If there's no such revision or path.
    """
    from conflux.vcs.objects import load_blob, load_commit, load_instance
    from conflux.vcs.repo import RepoError, open_repo, resolve

    from .trees import TreeError, listed_tree, wanted

    try:
        repo = open_repo(cwd)
        commit = load_commit(repo.objects, resolve(repo, rev))
    except RepoError as error:
        raise TreeError(str(error)) from None
    files = load_instance(repo.objects, commit.instance)
    here = cwd.resolve()

    def relative(path: str) -> PurePosixPath:
        return PurePosixPath(os.path.relpath(repo.root / path, here))

    every = {relative(p): oid for p, oid in files.items()}
    roots = [PurePosixPath(os.path.normpath(p)) for p in paths]

    def under(path: PurePosixPath) -> bool:
        if path.parts[0] == "..":
            return False
        return any(
            r == PurePosixPath(".") or path == r or r in path.parents for r in roots
        )

    chosen = {p: oid for p, oid in every.items() if under(p) and wanted(p)}
    if not chosen and not any(under(p) for p in every):
        raise TreeError(f"{', '.join(paths)} isn't in {rev}")
    texts = {p: load_blob(repo.objects, oid).decode() for p, oid in chosen.items()}
    return listed_tree(texts, every)
