"""SourceControl: what's asked of a repository of files.

One interface: `GitUtil` (git_util.py) here, and others where they live
(ff's `CitUtil`). Everything is read as data: a revision's files come
straight out of the repository's objects, never checked out.

    find_source_control(start, kinds)   the nearest repository at or above
                                        start, of one of those kinds
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

BlobId = str
"""A file's content id in its repository (git's sha1, cit's hash)."""

RepoPath = PurePosixPath
"""A path relative to the repository's root."""


class SourceControlError(ValueError):
    """A repository, revision, or path can't be read."""


@dataclass(frozen=True)
class SourceControl(ABC):
    """A repository rooted at `root`."""

    root: Path

    marker = ""
    """The folder at the root that makes it a repository: ".git", ".cc"."""

    @abstractmethod
    def list_files(self, rev: str) -> dict[RepoPath, BlobId]:
        """Every file at a revision, and its blob id."""

    @abstractmethod
    def read_blobs(self, blob_ids: Iterable[BlobId]) -> dict[BlobId, bytes]:
        """Blobs' contents, by id."""

    @abstractmethod
    def list_work_files(self) -> list[RepoPath]:
        """Files in the work tree that are tracked, or would be (not ignored)."""

    @abstractmethod
    def head_commit(self) -> str | None:
        """HEAD's commit id; None before the first commit."""

    @abstractmethod
    def current_branch(self) -> str | None:
        """The checked-out branch; None if HEAD is detached."""

    @abstractmethod
    def is_dirty(self, paths: Iterable[str] = (".",)) -> bool:
        """Whether tracked files under `paths` differ from HEAD."""

    def read_files(self, rev: str) -> dict[RepoPath, bytes]:
        """Every file at a revision, and its contents."""
        files = self.list_files(rev)
        blobs = self.read_blobs(files.values())
        return {path: blobs[blob_id] for path, blob_id in files.items()}


def is_under(path: str, roots: Iterable[str]) -> bool:
    """Whether `path` is one of `roots` or inside one ("." is everything)."""
    pure = PurePosixPath(path)
    for root in map(PurePosixPath, roots):
        if root == PurePosixPath(".") or pure == root or root in pure.parents:
            return True
    return False


def find_source_control(
    start: Path = Path("."), kinds: Sequence[type[SourceControl]] | None = None
) -> SourceControl:
    """The nearest repository at or above `start`, of one of `kinds` (git by
    default); in one folder, the first kind listed wins.

    Raises:
        SourceControlError: If there is none.
    """
    from .git_util import GitUtil

    start = start.resolve()
    for folder in (start, *start.parents):
        for kind in kinds or (GitUtil,):
            if (folder / kind.marker).exists():
                return kind(folder)
    raise SourceControlError(f"no repository at or above {start}")
