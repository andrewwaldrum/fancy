"""Copies a git repository's files into a subfolder and makes it a cc repository.

The copy holds every file git would track (committed, staged, or untracked
but not ignored), never `.git`, and never the destination itself. The new cc
repository gets one commit with all of them.

Usage:
    python scripts/cc_snapshot.py [--source DIR] [--dest NAME] [-m MSG]

`--source` defaults to the git repository holding the current directory,
`--dest` to `cc-copy` inside it. If the destination exists (an earlier
snapshot), it is deleted after a 5 second countdown; Ctrl-C keeps it.
"""

from __future__ import annotations

import argparse
import getpass
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

COUNTDOWN = 5
"""Seconds to wait before deleting an earlier snapshot."""

from conflux.vcs import commands as cc  # noqa: E402
from conflux.vcs import journal as jr  # noqa: E402
from conflux.vcs.cli import execute  # noqa: E402
from conflux.vcs.repo import DIR, Repo, RepoError, init_repo  # noqa: E402
from fancy_data_store.source_control import (  # noqa: E402
    GitUtil,
    SourceControlError,
    find_git_root,
)

RelPath = Path


@dataclass(frozen=True)
class Snapshot:
    source: Path
    dest: Path
    files: list[RelPath]


def is_inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def select_copyable(source: Path, dest: Path, files: list[RelPath]) -> list[RelPath]:
    """The files to copy: existing regular files outside `.git`, the
    destination, and any cc repository directory."""
    skip = {".git", DIR}
    return sorted(
        f
        for f in files
        if not skip & set(f.parts)
        and not is_inside(source / f, dest)
        and (source / f).is_file()
        and not (source / f).is_symlink()
    )


def copy_files(snapshot: Snapshot) -> None:
    for f in snapshot.files:
        target = snapshot.dest / f
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(snapshot.source / f, target)


def plan_snapshot(source: Path, dest: Path) -> Snapshot:
    """What to copy where. Refuses a destination that already exists."""
    if dest.exists():
        raise RepoError(f"{dest} already exists")
    listed = [RelPath(p) for p in GitUtil(source).list_work_files()]
    return Snapshot(source, dest, select_copyable(source, dest, listed))


def check_safe_to_delete(dest: Path, source: Path) -> None:
    """An old snapshot is deleted before a new one is made there. That is
    only safe when it holds nothing else of value: it isn't the source,
    doesn't hold the source, and isn't the home folder or `/`.

    Raises:
        RepoError: If deleting `dest` isn't safe.
    """
    if dest == source or is_inside(source, dest) or dest in (Path.home(), Path("/")):
        raise RepoError(f"won't delete {dest}: it holds {source}")


def delete_old_snapshot(
    dest: Path,
    source: Path,
    seconds: int = COUNTDOWN,
    out: TextIO = sys.stdout,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Deletes an old snapshot after a countdown; Ctrl-C keeps it.

    Raises:
        RepoError: If it isn't safe to delete (see `check_safe_to_delete`).
        KeyboardInterrupt: If it's interrupted; nothing is deleted then.
    """
    check_safe_to_delete(dest, source)
    print(f"{dest} exists: deleting it in {seconds}s (Ctrl-C keeps it)", file=out)
    for left in range(seconds, 0, -1):
        print(f"  {left}...", file=out, flush=True)
        sleep(1)
    shutil.rmtree(dest)
    print(f"deleted: {dest}", file=out)


def create_snapshot_repo(
    snapshot: Snapshot, message: str, author: str
) -> tuple[Repo, str | None]:
    """Copies the files, initializes cc there, and commits them all.
    Returns the repository and the commit id (None if there were no files)."""
    snapshot.dest.mkdir(parents=True)
    copy_files(snapshot)
    repo, now = init_repo(snapshot.dest), int(time.time())
    commit = None
    if snapshot.files:
        cc.add(repo, ["."])
        commit = cc.commit(repo, message, author=author, time=now)
    created = jr.Record(
        "command", now, author, argv=["cc_snapshot", str(snapshot.source)]
    )
    jr.start_journal(repo, created, execute)
    return repo, commit


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, help="git repository to copy")
    parser.add_argument("--dest", default="cc-copy", help="subfolder to create")
    parser.add_argument("-m", "--message", default="import from git")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        source = find_git_root(args.source or Path.cwd())
    except SourceControlError:
        print("cc_snapshot: not inside a git repository", file=sys.stderr)
        return 1
    dest = (source / args.dest).resolve()
    try:
        if dest.exists():
            delete_old_snapshot(dest, source)
        snapshot = plan_snapshot(source, dest)
        repo, commit = create_snapshot_repo(snapshot, args.message, getpass.getuser())
    except RepoError as error:
        print(f"cc_snapshot: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(f"\ncc_snapshot: kept {dest}", file=sys.stderr)
        return 1
    print(f"copied {len(snapshot.files)} files from {source} to {dest}")
    print(f"cc repository {repo.dir}" + (f", commit {commit[:12]}" if commit else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
