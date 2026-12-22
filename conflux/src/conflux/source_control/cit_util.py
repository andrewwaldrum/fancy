"""CitUtil: a cit repository as a SourceControl, read from its objects."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from .base import BlobId, RepoPath, SourceControl, SourceControlError, is_under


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
        from conflux.vcs.objects import load_commit, load_instance
        from conflux.vcs.repo import RepoError, resolve

        repo = self.open()
        try:
            commit = load_commit(repo.objects, resolve(repo, rev))
        except RepoError as error:
            raise SourceControlError(str(error)) from None
        files = load_instance(repo.objects, commit.instance)
        return {RepoPath(path): blob_id for path, blob_id in files.items()}

    def read_blobs(self, blob_ids: Iterable[BlobId]) -> dict[BlobId, bytes]:
        from conflux.vcs.objects import load_blob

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
