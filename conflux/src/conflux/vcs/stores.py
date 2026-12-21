"""Stores: nested repositories whose history is kept apart from commits.

A store lives at a path in the project (the issue tracker in `.ii`, the
pedigree in `.pp`) and is declared as a `store` domain, so the project
names it but its commits don't carry it. It is a repository of its own:
`cit -C .ii log` shows its history, and `cit serve` syncs it with the
project. A store domain's `source` says where to clone it from.

Nothing here knows what a store holds; its owner passes a `setup` that
writes the starting files.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from . import commands as cmd
from . import domains as dom
from .objects import Id
from .repo import Repo, init_repo, is_repo_dir, locked, open_repo


class StoreError(ValueError):
    """A store can't be started or found."""


def store_domains(project: Repo, path: str) -> list[dom.Domain]:
    """The store domains declared at `path`."""
    return [
        d for d in cmd.read_domains(project) if d.kind == "store" and d.path == path
    ]


def declare(project: Repo, path: str, name: str) -> bool:
    """Declares `path` as a store domain called `name` (or `name-store`
    if that's taken), unless it is one. Returns whether it was added."""
    if store_domains(project, path):
        return False
    taken = {d.name for d in cmd.read_domains(project)}
    name = name if name not in taken else f"{name}-store"
    cmd.edit_domains(project, lambda ds: dom.add(ds, dom.Domain(name, "store", path)))
    return True


def open_store(project: Repo, path: str) -> Repo | None:
    root = project.root / path
    return open_repo(root) if is_repo_dir(root) else None


def commit_all(repo: Repo, message: str, *, author: str, time: int) -> Id | None:
    """Commits everything in a repository; None if nothing changed."""
    with locked(repo):
        cmd.add(repo, ["."])
        try:
            return cmd.commit(repo, message, author=author, time=time)
        except cmd.NothingToCommit:
            return None


def init_store(
    project: Repo,
    path: str,
    name: str,
    setup: Callable[[Path], None],
    *,
    author: str,
    time: int,
) -> tuple[Repo, str]:
    """Starts a store: cloned from its domain's source if it has one, else
    a new repository that `setup(root)` fills and that is committed.
    Declares it if it isn't. Returns it and how it was started.

    Raises:
        StoreError: If there's a repository there already.
    """
    root = project.root / path
    if is_repo_dir(root):
        raise StoreError(f"there's a store already: {root}")
    sources = [d.source for d in store_domains(project, path) if d.source]
    if sources:
        cmd.clone((project.root / sources[0]).resolve(), root)
        how = f"cloned from {sources[0]}"
    else:
        repo = init_repo(root)
        setup(root)
        commit_all(repo, f"start {name}", author=author, time=time)
        how = "started"
    if declare(project, path, name):
        how += f"; declared in {dom.DOMAINS_FILE} (commit that)"
    return open_repo(root), how
