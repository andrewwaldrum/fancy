"""Source control: files in a repository, read as data, behind one
interface (see `base`).

SourceControl          the interface: list_files, read_blobs, read_files,
                       list_work_files, head_commit, current_branch,
                       is_dirty
GitUtil                git, through the git command
find_source_control    the nearest of the kinds asked for (git by default)

Other kinds implement SourceControl where they live: ff's is
`conflux.vcs.cit_util.CitUtil`.
"""

from .base import (
    BlobId,
    RepoPath,
    SourceControl,
    SourceControlError,
    find_source_control,
    is_under,
)
from .git_util import GitUtil, find_git_root, run_git

__all__ = [
    "BlobId",
    "GitUtil",
    "RepoPath",
    "SourceControl",
    "SourceControlError",
    "find_git_root",
    "find_source_control",
    "is_under",
    "run_git",
]
