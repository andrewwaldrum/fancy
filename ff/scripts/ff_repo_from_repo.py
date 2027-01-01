#!/usr/bin/env python
"""Copies a git repository's files into the workspace as an ff repository.

The copy holds every file git would track (committed, staged, or untracked
but not ignored), never `.git`, an ff repository's folder, or the workspace.
The new ff repository gets one commit with all of them.

Usage:
    ff_repo_from_repo.py [--source DIR] [-m MSG]

`--source` defaults to the git repository holding the current directory.
The copy goes to `$WORKSPACE/ff_copy_<hash>` (`workspace/` at the source's
base when `WORKSPACE` is unset), where the hash is of the recipe: each
file's path and content hash, and the message. The same files make the
same folder, so a copy made before is reused, never remade or deleted.
The folder's path is printed on stdout; what happened, on stderr.
"""

from __future__ import annotations

import argparse
import getpass
import os
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from fancy_data_store.source_control import (
    GitUtil,
    SourceControlError,
    find_git_root,
)
from fancy_types.hashing import object_id
from fancy_types.workspace import workspace_of, workspace_root
from ff.cli import execute
from ff.repo import DIR, Repo, RepoError, init_repo

from ff import commands as ff
from ff import journal as jr

# region names

PURPOSE = "ff_copy"
"""The copy's purpose in the workspace."""

RelPath = Path

Recipe = dict
"""{"files": [[path, content hash], ...], "message": str}: all that
decides a copy."""


@dataclass(frozen=True)
class RepoCopy:
    source: Path
    dest: Path
    files: list[RelPath]
    recipe: Recipe


# endregion

# region planning


def is_inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def select_copyable(
    source: Path, workspace: Path, files: list[RelPath]
) -> list[RelPath]:
    """The files to copy: existing regular files outside `.git`, any ff
    repository's folder, and the workspace."""
    skip = {".git", DIR}
    return sorted(
        f
        for f in files
        if not skip & set(f.parts)
        and not is_inside(source / f, workspace)
        and (source / f).is_file()
        and not (source / f).is_symlink()
    )


def recipe_of(source: Path, files: list[RelPath], message: str) -> Recipe:
    """What decides the copy: each file's path and content hash, and the
    message. Not the source's place, the time, or who runs it."""
    return {
        "files": [
            [f.as_posix(), object_id("blob", (source / f).read_bytes())] for f in files
        ],
        "message": message,
    }


def plan_copy(source: Path, message: str) -> RepoCopy:
    """What to copy, and where: the workspace folder its recipe names."""
    workspace = workspace_root(source)
    listed = [RelPath(p) for p in GitUtil(source).list_work_files()]
    files = select_copyable(source, workspace, listed)
    recipe = recipe_of(source, files, message)
    return RepoCopy(source, workspace_of(PURPOSE, recipe, workspace), files, recipe)


# endregion

# region making


def copy_files(source: Path, dest: Path, files: list[RelPath]) -> None:
    for f in files:
        target = dest / f
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / f, target)


def create_repo_copy(copy: RepoCopy, author: str) -> tuple[Repo, str | None]:
    """Makes the copy in a folder beside its destination, commits its files,
    then moves it into place, so a half-made copy never has the recipe's
    name. Returns the repository and the commit id (None with no files).

    Raises:
        RepoError: If the destination exists.
    """
    if copy.dest.exists():
        raise RepoError(f"{copy.dest} already exists")
    making = copy.dest.with_name(f"{copy.dest.name}.making-{os.getpid()}")
    making.mkdir(parents=True)
    try:
        copy_files(copy.source, making, copy.files)
        repo, now = init_repo(making), int(time.time())
        commit = None
        if copy.files:
            ff.add(repo, ["."])
            commit = ff.commit(repo, copy.recipe["message"], author=author, time=now)
        created = jr.Record(
            "command", now, author, argv=["ff_repo_from_repo", str(copy.source)]
        )
        jr.start_journal(repo, created, execute)
        making.rename(copy.dest)
    except BaseException:
        shutil.rmtree(making, ignore_errors=True)
        raise
    return Repo(copy.dest.resolve(), copy.dest.resolve() / DIR), commit


def find_or_create_copy(copy: RepoCopy, author: str) -> bool:
    """Makes the copy unless its folder is there already. Whether it was made."""
    if copy.dest.exists():
        return False
    create_repo_copy(copy, author)
    return True


# endregion

# region the command


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, help="git repository to copy")
    parser.add_argument("-m", "--message", default="import from git")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        source = find_git_root(args.source or Path.cwd())
    except SourceControlError:
        print("ff_repo_from_repo: not inside a git repository", file=sys.stderr)
        return 1
    try:
        copy = plan_copy(source, args.message)
        made = find_or_create_copy(copy, getpass.getuser())
    except RepoError as error:
        print(f"ff_repo_from_repo: {error}", file=sys.stderr)
        return 1
    verb = "made" if made else "have"
    print(f"{verb}: {len(copy.files)} files from {source}", file=sys.stderr)
    print(copy.dest)
    return 0


if __name__ == "__main__":
    sys.exit(main())

# endregion
