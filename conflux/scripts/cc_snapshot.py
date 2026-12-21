"""Copies a git repository's files into a subfolder and makes it a cc repository.

The copy holds every file git would track (committed, staged, or untracked
but not ignored), never `.git`, and never the destination itself. The new cc
repository gets one commit with all of them.

Usage:
    python3.12 scripts/cc_snapshot.py [--source DIR] [--dest NAME] [-m MSG]

`--source` defaults to the git repository holding the current directory,
`--dest` to `cc-copy` inside it. If the destination exists (an earlier
snapshot), it is deleted after a 5 second countdown; Ctrl-C keeps it.
"""

from __future__ import annotations

import argparse
import getpass
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO
from collections.abc import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

COUNTDOWN = 5
"""Seconds to wait before deleting an earlier snapshot."""

from conflux.vcs import commands as cc  # noqa: E402
from conflux.vcs import journal as jr  # noqa: E402
from conflux.vcs.cli import execute  # noqa: E402
from conflux.vcs.repo import DIR, Repo, RepoError, init_repo  # noqa: E402

RelPath = Path


@dataclass(frozen=True)
class Snapshot:
    source: Path
    dest: Path
    files: list[RelPath]


def git_root(start: Path) -> Path:
    """The top of the git repository that holds `start`."""
    out = subprocess.run(
        ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
        check=True,
        capture_output=True,
        text=True,
    )
    return Path(out.stdout.strip())


# TODO: make a git iteraction submodule and us that.
def git_files(source: Path) -> list[RelPath]:
    """Files git tracks or would track in `source`, relative to it."""
    out = subprocess.run(
        ["git", "-C", str(source), "ls-files", "-z", "--cached", "--others"]
        + ["--exclude-standard"],
        check=True,
        capture_output=True,
    )
    return [RelPath(p) for p in out.stdout.decode().split("\0") if p]


def inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def selected(source: Path, dest: Path, files: list[RelPath]) -> list[RelPath]:
    """The files to copy: existing regular files outside `.git`, the
    destination, and any cc repository directory."""
    skip = {".git", DIR}
    return sorted(
        f
        for f in files
        if not skip & set(f.parts)
        and not inside(source / f, dest)
        and (source / f).is_file()
        and not (source / f).is_symlink()
    )


def copy_files(snapshot: Snapshot) -> None:
    for f in snapshot.files:
        target = snapshot.dest / f
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(snapshot.source / f, target)


def plan(source: Path, dest: Path) -> Snapshot:
    """What to copy where. Refuses a destination that already exists."""
    if dest.exists():
        raise RepoError(f"{dest} already exists")
    return Snapshot(source, dest, selected(source, dest, git_files(source)))


# TODO what exactly is deletable?  clarify the purpose and constraints of this function.
def check_deletable(dest: Path, source: Path) -> None:
    """
    #
    Raises:
        RepoError: If deleting `dest` would delete the source, or a folder
            holding it, or the home folder.
    """
    if dest == source or inside(source, dest) or dest in (Path.home(), Path("/")):
        raise RepoError(f"won't delete {dest}: it holds {source}")


def clear(
    dest: Path,
    source: Path,
    seconds: int = COUNTDOWN,
    out: TextIO = sys.stdout,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Deletes an old snapshot after a countdown; Ctrl-C keeps it.

    Raises:
        RepoError: If it isn't safe to delete (see `check_deletable`).
        KeyboardInterrupt: If it's interrupted; nothing is deleted then.
    """
    check_deletable(dest, source)
    print(f"{dest} exists: deleting it in {seconds}s (Ctrl-C keeps it)", file=out)
    for left in range(seconds, 0, -1):
        print(f"  {left}...", file=out, flush=True)
        sleep(1)
    shutil.rmtree(dest)
    print(f"deleted: {dest}", file=out)


# . TODO HORRIBLE NAME!  rethink the naming.
def make(snapshot: Snapshot, message: str, author: str) -> tuple[Repo, str | None]:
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


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, help="git repository to copy")
    parser.add_argument("--dest", default="cc-copy", help="subfolder to create")
    parser.add_argument("-m", "--message", default="import from git")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    try:
        source = git_root(args.source or Path.cwd())
    except subprocess.CalledProcessError:
        print("cc_snapshot: not inside a git repository", file=sys.stderr)
        return 1
    dest = (source / args.dest).resolve()
    try:
        if dest.exists():
            clear(dest, source)
        snapshot = plan(source, dest)
        repo, commit = make(snapshot, args.message, getpass.getuser())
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
