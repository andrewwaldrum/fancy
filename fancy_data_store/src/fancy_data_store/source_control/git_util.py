"""GitUtil: a git repository as a SourceControl, through the git command.

run_git(root, "ls-tree -r -z", [rev])    words in a string are split;
                                          a list is passed as it is
"""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .base import BlobId, RepoPath, SourceControl, SourceControlError

GitArgs = str | Iterable[str]
"""Part of a git command: a string of words, or a list of exact arguments
(revisions and paths, which may hold spaces)."""


def git_argv(parts: Iterable[GitArgs]) -> list[str]:
    """The arguments the parts make: strings split like a shell, lists kept."""
    argv: list[str] = []
    for part in parts:
        argv += shlex.split(part) if isinstance(part, str) else list(part)
    return argv


def run_git(root: Path, *parts: GitArgs, data: bytes | None = None) -> bytes:
    """Runs git in `root`; its output.

    Raises:
        SourceControlError: If git isn't installed or the command fails.
    """
    argv = git_argv(parts)
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *argv], input=data, capture_output=True, check=True
        )
    except FileNotFoundError:
        raise SourceControlError("git isn't installed") from None
    except subprocess.CalledProcessError as error:
        message = error.stderr.decode().strip() or f"git {argv[0]} failed"
        raise SourceControlError(message) from None
    return done.stdout


def split_nul(out: bytes) -> list[str]:
    return [record for record in out.decode().split("\0") if record]


def parse_cat_file_batch(out: bytes, blob_ids: list[BlobId]) -> dict[BlobId, bytes]:
    """`git cat-file --batch` output: per blob, "<id> <kind> <size>\\n<data>\\n"."""
    found, at = {}, 0
    for blob_id in blob_ids:
        header_end = out.index(b"\n", at)
        size = int(out[at:header_end].split()[2])
        start = header_end + 1
        found[blob_id] = out[start : start + size]
        at = start + size + 1
    return found


@dataclass(frozen=True)
class GitUtil(SourceControl):
    marker = ".git"

    def list_files(self, rev: str) -> dict[RepoPath, BlobId]:
        out = run_git(self.root, "ls-tree -r -z --full-tree", [rev])
        files = {}
        for record in split_nul(out):
            meta, _, path = record.partition("\t")
            _, kind, blob_id = meta.split()
            if kind == "blob":
                files[RepoPath(path)] = blob_id
        return files

    def read_blobs(self, blob_ids: Iterable[BlobId]) -> dict[BlobId, bytes]:
        wanted = sorted(set(blob_ids))
        if not wanted:
            return {}
        request = "".join(f"{b}\n" for b in wanted).encode()
        out = run_git(self.root, "cat-file --batch", data=request)
        return parse_cat_file_batch(out, wanted)

    def list_work_files(self) -> list[RepoPath]:
        out = run_git(self.root, "ls-files -z --cached --others --exclude-standard")
        return [RepoPath(p) for p in split_nul(out)]

    def head_commit(self) -> str | None:
        try:
            return run_git(self.root, "rev-parse HEAD").decode().strip()
        except SourceControlError:
            return None

    def current_branch(self) -> str | None:
        try:
            out = run_git(self.root, "symbolic-ref -q --short HEAD")
        except SourceControlError:
            return None
        return out.decode().strip() or None

    def is_dirty(self, paths: Iterable[str] = (".",)) -> bool:
        out = run_git(self.root, "status --porcelain --untracked-files=no --", paths)
        return bool(out.strip())


def find_git_root(start: Path) -> Path:
    """The top of the git repository that holds `start`.

    Raises:
        SourceControlError: If `start` isn't in one.
    """
    return Path(run_git(start, "rev-parse --show-toplevel").decode().strip())
