"""CitUtil: a cit repository as a SourceControl, read from its objects.

    find_source_control(start)   the nearest cit or git repository
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from fancy_data_store.source_control import GitUtil
from fancy_data_store.source_control import find_source_control as find_kind
from fancy_data_store.source_control.base import (
    BlobId,
    RepoPath,
    SourceControl,
    SourceControlError,
    is_under,
)


@dataclass(frozen=True)
class CitUtil(SourceControl):
    marker = ".cc"

    def open(self):
        from conflux.vcs.repo import RepoError, open_repo

        try:
            return open_repo(self.root)
        except RepoError as error:
            raise SourceControlError(str(error)) from None

    def list_files(self, rev: str) -> dict[RepoPath, BlobId]:
        from conflux.vcs.repo import RepoError, resolve
        from fancy_data_store.objects import load_commit, load_instance

        repo = self.open()
        try:
            commit = load_commit(repo.objects, resolve(repo, rev))
        except RepoError as error:
            raise SourceControlError(str(error)) from None
        files = load_instance(repo.objects, commit.instance)
        return {RepoPath(path): blob_id for path, blob_id in files.items()}

    def read_blobs(self, blob_ids: Iterable[BlobId]) -> dict[BlobId, bytes]:
        from fancy_data_store.objects import load_blob

        objects = self.open().objects
        return {b: load_blob(objects, b) for b in set(blob_ids)}

    def list_work_files(self) -> list[RepoPath]:
        from conflux.vcs.repo import work_paths

        return [RepoPath(p) for p in work_paths(self.open())]

    def head_commit(self) -> str | None:
        from conflux.vcs.repo import head_commit

        return head_commit(self.open())

    def current_branch(self) -> str | None:
        from conflux.vcs.repo import current_branch

        return current_branch(self.open())

    def is_dirty(self, paths: Iterable[str] = (".",)) -> bool:
        from conflux.vcs.repo import status

        found = status(self.open())
        changed = [*found.staged, *found.unstaged]
        return any(is_under(p, list(paths)) for p in changed)


SOURCE_CONTROLS: tuple[type[SourceControl], ...] = (CitUtil, GitUtil)
"""The kinds cit reads: itself, then git (a cit repository in a git one wins)."""


def find_source_control(start: Path = Path(".")) -> SourceControl:
    """The nearest cit or git repository at or above `start`.

    Raises:
        SourceControlError: If there is none.
    """
    return find_kind(start, SOURCE_CONTROLS)
