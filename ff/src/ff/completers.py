"""Completers for command arguments: branches, revisions, paths, and so on.

A completer takes a `Completion` (the repository, the directory, the
partial word) and returns candidates. They don't need to match the prefix:
the completion engine filters them. Use them in a command's `complete`:

    Command(..., complete={"rev": completers.revisions, "paths": completers.paths})
"""

from __future__ import annotations

import os
from collections.abc import Iterable

from . import commands as cmd
from .plugin import Completer, Completion
from .repo import DIR, list_refs, read_config, read_index


def in_repo(names) -> Completer:
    """A completer from a function of the repository; nothing outside one."""

    def complete(c: Completion) -> Iterable[str]:
        return names(c.repo) if c.repo is not None else []

    return complete


branches = in_repo(lambda repo: list(list_refs(repo, "refs/heads")))
tags = in_repo(lambda repo: list(list_refs(repo, "refs/tags")))
remotes = in_repo(lambda repo: list(read_config(repo).get("remotes", {})))
remote_branches = in_repo(lambda repo: list(list_refs(repo, "refs/remotes")))
domains = in_repo(lambda repo: sorted({d.name for d in cmd.read_domains(repo)}))


def revisions(c: Completion) -> list[str]:
    """HEAD, branches, tags, and remote-tracking branches."""
    if c.repo is None:
        return []
    return ["HEAD", *branches(c), *tags(c), *remote_branches(c)]


def paths(c: Completion) -> list[str]:
    """Files and folders under the directory, one level at a time. Folders
    end in "/"; the repository's own folder is left out."""
    head, _, _ = c.prefix.rpartition("/")
    folder = c.cwd / head if head else c.cwd
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name)
    except OSError:
        return []
    lead = f"{head}/" if head else ""
    return [
        f"{lead}{e.name}/" if e.is_dir() else f"{lead}{e.name}"
        for e in entries
        if e.name != DIR
    ]


def tracked(c: Completion) -> list[str]:
    """Files in the index, relative to the directory."""
    if c.repo is None:
        return []
    try:
        here = c.cwd.resolve().relative_to(c.repo.root)
    except ValueError:
        return []
    lead = "" if str(here) == "." else f"{here.as_posix()}/"
    return [p[len(lead) :] for p in read_index(c.repo) if p.startswith(lead)]


def active_issues(c: Completion) -> list[str]:
    """Unfinished issues and requirements in the project's tracker (.ii)."""
    if c.repo is None:
        return []
    from ii import tracker  # only when completing: commands needn't load it

    return tracker.active_ids(c.repo)


def choices(*values: str) -> Completer:
    """A fixed list of values."""
    return lambda c: list(values)
