"""A repository on disk: config, refs, HEAD, the index, and the work tree.

    <root>/.ff/
        config.json      replica id, history order, remotes, bare flag
        HEAD             "ref: refs/heads/<branch>", or a commit id
        index.json       the staged files: path -> blob id
        objects/         blobs, instances, changes, commits (see objects.py)
        refs/heads/      branches
        refs/tags/       tags
        refs/remotes/    each remote's branches, as last fetched

Every repository has its own replica id, so the changes made in different
clones never collide. All clones must replay history in the same order, so
the order is named in the config and copied by `clone`.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import secrets
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from fancy_data_store.objects import (
    Files,
    Id,
    blob_id,
    find_prefix,
    load_commit,
    load_instance,
    read_object,
)
from fancy_types.change import OrderKey, clock_order
from fancy_types.store import Refs, dir_refs

DIR = ".ff"
IGNORE_FILE = ".ffignore"
DEFAULT_BRANCH = "main"

ORDERS: dict[str, OrderKey] = {"clock": clock_order}
"""Named history orders a repository can use. Each must sort by clock first
so every change applies after the changes it saw."""


class RepoError(Exception):
    """A command can't be carried out; the message says why."""


@dataclass(frozen=True)
class Repo:
    """A repository.

    Attributes:
        root: The work tree's top directory.
        dir: The repository directory, `<root>/.ff`.
    """

    root: Path
    dir: Path

    @property
    def objects(self) -> Path:
        return self.dir / "objects"


# ===================================================================
# Finding and creating
# ===================================================================


def open_repo(path: Path) -> Repo:
    """Opens the repository at `path` or the nearest directory above it.

    Raises:
        RepoError: If there's none.
    """
    path = path.resolve()
    for candidate in (path, *path.parents):
        if (candidate / DIR / "config.json").is_file():
            return Repo(candidate, candidate / DIR)
    raise RepoError(f"not an ff repository: {path}")


def init_repo(path: Path, *, bare: bool = False, order: str = "clock") -> Repo:
    """Creates an empty repository at `path`.

    Args:
        path: The work tree's top directory.
        bare: Whether it has no work tree (for pushing to).
        order: The name of the history order (see ORDERS).

    Raises:
        RepoError: If there's already a repository there, or the order is
            unknown.
    """
    if order not in ORDERS:
        raise RepoError(f"unknown order {order!r}; known: {', '.join(ORDERS)}")
    repo = Repo(path.resolve(), path.resolve() / DIR)
    if (repo.dir / "config.json").exists():
        raise RepoError(f"already an ff repository: {repo.root}")
    for sub in ("objects", "refs/heads", "refs/tags", "refs/remotes"):
        (repo.dir / sub).mkdir(parents=True, exist_ok=True)
    write_config(
        repo,
        {
            "replica": secrets.token_hex(4),
            "order": order,
            "bare": bare,
            "remotes": {},
        },
    )
    (repo.dir / "HEAD").write_text(f"ref: refs/heads/{DEFAULT_BRANCH}\n")
    write_index(repo, {})
    return repo


# ===================================================================
# Locking
# ===================================================================

LOCK = "lock"


def lock_holder(path: Path) -> int | None:
    """The live process holding a lock file, or None if it's stale."""
    try:
        pid = int(path.read_text() or "0")
    except (FileNotFoundError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass
    return pid


@contextmanager
def locked(repo: Repo, wait: float = 10.0) -> Iterator[None]:
    """Holds the repository's lock, so one command changes it at a time.

    Waits up to `wait` seconds for another process to finish. A lock left
    by a process that no longer exists is taken over.

    Raises:
        RepoError: If another process still holds it after `wait`.
    """
    path = repo.dir / LOCK
    deadline = time.monotonic() + wait
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = lock_holder(path)
            if holder is None and path.stat().st_mtime < time.time() - 1:
                path.unlink(missing_ok=True)
            elif time.monotonic() > deadline:
                raise RepoError(f"the repository is locked by process {holder}")
            else:
                time.sleep(0.02)
            continue
        with os.fdopen(fd, "w") as f:
            f.write(str(os.getpid()))
        break
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


# ===================================================================
# Config
# ===================================================================


def read_config(repo: Repo) -> dict[str, Any]:
    return json.loads((repo.dir / "config.json").read_text())


def write_config(repo: Repo, config: Mapping[str, Any]) -> None:
    (repo.dir / "config.json").write_text(
        json.dumps(config, indent=2, sort_keys=True) + "\n"
    )


def order_of(repo: Repo) -> OrderKey:
    return ORDERS[read_config(repo)["order"]]


def replica_of(repo: Repo) -> str:
    return read_config(repo)["replica"]


def is_bare(repo: Repo) -> bool:
    return bool(read_config(repo).get("bare"))


def require_work_tree(repo: Repo) -> None:
    if is_bare(repo):
        raise RepoError("this operation needs a work tree; the repository is bare")


# ===================================================================
# Refs and HEAD
# ===================================================================

VALID_NAME = re.compile(
    r"^(?!/)(?!.*//)(?!.*\.\.)(?!\.)(?!.*/\.)[A-Za-z0-9._/-]+(?<!/)$"
)
"""Letters, digits, '.', '_', '-' in parts split by '/': none empty, none
starting with '.' (so every name is a fancy_types ref name too)."""


def check_name(name: str, what: str = "name") -> str:
    """Returns `name` if it's usable as a ref name.

    Raises:
        RepoError: If it isn't.
    """
    if not VALID_NAME.match(name) or name.endswith(".lock") or name == "HEAD":
        raise RepoError(f"invalid {what}: {name!r}")
    return name


@lru_cache(maxsize=64)
def refs_at(dir: Path) -> Refs:
    """The refs under a repository's `refs/` (a fancy_types directory refs)."""
    return dir_refs(dir)


def ref_name(ref: str) -> str:
    """A ref's name under `refs/`: "refs/heads/main" -> "heads/main".

    Raises:
        RepoError: If it isn't under `refs/`.
    """
    if not ref.startswith("refs/"):
        raise RepoError(f"not a ref: {ref!r}")
    return ref[len("refs/") :]


def read_ref(repo: Repo, ref: str) -> Id | None:
    """Returns the commit a ref ("refs/heads/main") points at, if it exists
    (a name no ref can have, such as "refs/heads/HEAD~1", doesn't)."""
    try:
        return refs_at(repo.dir).read_ref(ref_name(ref))
    except ValueError:
        if VALID_NAME.match(ref):
            raise  # a ref there, but damaged
        return None


def write_ref(repo: Repo, ref: str, oid: Id) -> None:
    """Points a ref at a commit, by compare-and-swap from what it pointed
    at. Readers never see a half-written ref."""
    refs, name = refs_at(repo.dir), ref_name(ref)
    while not refs.swap_ref(name, refs.read_ref(name), oid):
        pass  # moved between the read and the swap: go again


def delete_ref(repo: Repo, ref: str) -> None:
    """Removes a ref, and the folders it leaves empty.

    Raises:
        FileNotFoundError: If it isn't there.
    """
    refs, name = refs_at(repo.dir), ref_name(ref)
    current = refs.read_ref(name)
    if current is None or not refs.swap_ref(name, current, None):
        raise FileNotFoundError(ref)
    for parent in (repo.dir / ref).parents:
        if parent == repo.dir / "refs" or not parent.is_dir() or any(parent.iterdir()):
            break
        parent.rmdir()


def list_refs(repo: Repo, prefix: str) -> dict[str, Id]:
    """Returns the refs under `prefix` ("refs/heads"), by short name."""
    refs = refs_at(repo.dir)
    under = ref_name(prefix.rstrip("/") + "/")
    return {
        name[len(under) :]: refs.read_ref(name)
        for name in refs.list_names()
        if name.startswith(under)
    }


def head_ref(repo: Repo) -> str | None:
    """Returns the ref HEAD follows ("refs/heads/main"), or None if HEAD is
    detached at a commit."""
    text = (repo.dir / "HEAD").read_text().strip()
    return text[len("ref: ") :] if text.startswith("ref: ") else None


def current_branch(repo: Repo) -> str | None:
    ref = head_ref(repo)
    return ref[len("refs/heads/") :] if ref and ref.startswith("refs/heads/") else None


def head_commit(repo: Repo) -> Id | None:
    """Returns the commit HEAD is at, or None on a branch with no commits."""
    ref = head_ref(repo)
    if ref is None:
        return (repo.dir / "HEAD").read_text().strip()
    return read_ref(repo, ref)


def point_head(
    repo: Repo, *, branch: str | None = None, commit: Id | None = None
) -> None:
    """Makes HEAD follow a branch, or detaches it at a commit."""
    text = f"ref: refs/heads/{branch}" if branch is not None else commit
    (repo.dir / "HEAD").write_text(f"{text}\n")


def advance_head(repo: Repo, commit: Id) -> None:
    """Moves HEAD's branch (or a detached HEAD) to `commit`."""
    ref = head_ref(repo)
    if ref is None:
        point_head(repo, commit=commit)
    else:
        write_ref(repo, ref, commit)


# ===================================================================
# Revisions
# ===================================================================

SUFFIX = re.compile(r"(~\d*|\^)$")


def resolve(repo: Repo, rev: str) -> Id:
    """Returns the commit a revision names.

    A revision is HEAD, a branch, a tag, a remote branch ("origin/main"), a
    full ref, or a commit id prefix, followed by any number of `~N` (N
    first parents back) or `^` (one back).

    Raises:
        RepoError: If it names no commit.
    """
    match = SUFFIX.search(rev)
    if match and match.start() > 0:
        base = resolve(repo, rev[: match.start()])
        steps = 1 if match.group() in ("^", "~") else int(match.group()[1:])
        for _ in range(steps):
            parents = load_commit(repo.objects, base).parents
            if not parents:
                raise RepoError(f"{rev}: goes back past the first commit")
            base = parents[0]
        return base
    oid = resolve_name(repo, rev)
    if oid is None:
        raise RepoError(f"unknown revision: {rev}")
    return oid


def resolve_name(repo: Repo, name: str) -> Id | None:
    if name == "HEAD":
        oid = head_commit(repo)
        if oid is None:
            raise RepoError("HEAD has no commits yet")
        return oid
    for ref in (
        name,
        f"refs/heads/{name}",
        f"refs/tags/{name}",
        f"refs/remotes/{name}",
    ):
        if ref.startswith("refs/") and ".." not in ref and (oid := read_ref(repo, ref)):
            return oid
    commits = [
        oid
        for oid in find_prefix(repo.objects, name)
        if read_object(repo.objects, oid)[0] == "commit"
    ]
    if len(commits) > 1:
        raise RepoError(f"ambiguous commit prefix: {name}")
    return commits[0] if commits else None


# ===================================================================
# Index and work tree
# ===================================================================


def read_index(repo: Repo) -> dict[str, Id]:
    path = repo.dir / "index.json"
    return json.loads(path.read_text()) if path.is_file() else {}


def write_index(repo: Repo, index: Files) -> None:
    (repo.dir / "index.json").write_text(
        json.dumps(dict(sorted(index.items())), indent=0) + "\n"
    )


def ignore_patterns(repo: Repo) -> list[str]:
    path = repo.root / IGNORE_FILE
    if not path.is_file():
        return []
    lines = (line.strip() for line in path.read_text().splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def ignored(path: str, patterns: list[str]) -> bool:
    """Checks a posix path against ignore patterns. A pattern matches the
    whole path or any one part; "name/" matches directories only."""
    parts = path.split("/")
    for pattern in patterns:
        if pattern.endswith("/"):
            if any(fnmatch.fnmatch(p, pattern[:-1]) for p in parts[:-1]):
                return True
        elif fnmatch.fnmatch(path, pattern) or any(
            fnmatch.fnmatch(p, pattern) for p in parts
        ):
            return True
    return False


def is_repo_dir(path: Path) -> bool:
    return (path / DIR / "config.json").is_file()


def work_paths(repo: Repo) -> list[str]:
    """Returns every file in the work tree that isn't ignored.

    Nested repositories (submodules) are skipped: their files belong to
    them, and the parent records only the commit they're pinned to.
    """
    patterns = ignore_patterns(repo)
    found = []
    for folder, dirs, names in os.walk(repo.root):
        here = Path(folder)
        dirs[:] = [d for d in dirs if d != DIR and not is_repo_dir(here / d)]
        for name in names:
            path = here / name
            if path.is_symlink() or not path.is_file():
                continue
            posix = path.relative_to(repo.root).as_posix()
            if not ignored(posix, patterns):
                found.append(posix)
    return sorted(found)


def read_work(repo: Repo, paths: list[str] | None = None) -> dict[str, bytes]:
    """Returns work tree files' bytes: all of them, or just `paths`."""
    return {
        p: (repo.root / p).read_bytes()
        for p in (work_paths(repo) if paths is None else paths)
    }


def work_files(repo: Repo) -> dict[str, Id]:
    """Returns the work tree as path -> blob id, without storing blobs."""
    return {path: blob_id(data) for path, data in read_work(repo).items()}


def head_files(repo: Repo) -> dict[str, Id]:
    """Returns the files of HEAD's instance (none before the first commit)."""
    commit = head_commit(repo)
    if commit is None:
        return {}
    return load_instance(repo.objects, load_commit(repo.objects, commit).instance)


# ===================================================================
# Status
# ===================================================================

FileStatus = Literal["added", "modified", "deleted"]


def compare(old: Files, new: Files) -> dict[str, FileStatus]:
    """Returns how each path differs from `old` to `new`."""
    out: dict[str, FileStatus] = {}
    for path in sorted(set(old) | set(new)):
        if path not in new:
            out[path] = "deleted"
        elif path not in old:
            out[path] = "added"
        elif old[path] != new[path]:
            out[path] = "modified"
    return out


@dataclass(frozen=True)
class Status:
    """How the work tree and index differ from HEAD.

    Attributes:
        branch: The current branch, or None if HEAD is detached.
        head: HEAD's commit, or None before the first commit.
        staged: Index vs HEAD.
        unstaged: Work tree vs index, for tracked files.
        untracked: Work tree files not in the index.
    """

    branch: str | None
    head: Id | None
    staged: dict[str, FileStatus]
    unstaged: dict[str, FileStatus]
    untracked: list[str]

    @property
    def clean(self) -> bool:
        """Whether tracked files match HEAD (untracked files aside)."""
        return not self.staged and not self.unstaged


def status(repo: Repo) -> Status:
    require_work_tree(repo)
    index, work = read_index(repo), work_files(repo)
    tracked = {p: i for p, i in work.items() if p in index}
    return Status(
        branch=current_branch(repo),
        head=head_commit(repo),
        staged=compare(head_files(repo), index),
        unstaged=compare(index, tracked),
        untracked=sorted(set(work) - set(index)),
    )
