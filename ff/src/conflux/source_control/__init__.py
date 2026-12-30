"""Source control: git and cit behind one interface (see `base`).

SourceControl          the interface: list_files, read_blobs, read_files,
                       list_work_files, head_commit, current_branch,
                       is_dirty
GitUtil                git, through the git command
CitUtil                cit, through conflux.vcs
find_source_control    whichever is nearest
"""

from .base import (
    BlobId,
    RepoPath,
    SourceControl,
    SourceControlError,
    find_source_control,
    is_under,
)
from .cit_util import CitUtil
from .git_util import GitUtil, find_git_root, run_git

__all__ = [
    "BlobId",
    "CitUtil",
    "GitUtil",
    "RepoPath",
    "SourceControl",
    "SourceControlError",
    "find_git_root",
    "find_source_control",
    "is_under",
    "run_git",
]
