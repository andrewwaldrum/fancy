"""What each command does, as functions on a repository.

These return data and leave printing to the CLI. Every change to the work
tree goes through `switch_files`, which never overwrites a file it doesn't
track.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from difflib import unified_diff
from functools import partial
from pathlib import Path
from typing import Literal

from fancy_data_store.files import apply_change, as_text, encode_edit, render, tree_edit
from fancy_data_store.objects import (
    Commit,
    Files,
    Id,
    blob_id,
    instance_id,
    load_blob,
    load_commit,
    load_instance,
    read_raw,
    save_blob,
    save_change,
    save_commit,
    save_instance,
    write_raw,
)
from fancy_types.change import Change

from fancy_data_store import history as hist

from . import domains as dom
from . import squash as sq
from .blame import BlameLine, NotInRevision, blame
from .repo import (
    DIR,
    Repo,
    RepoError,
    advance_head,
    check_name,
    current_branch,
    delete_ref,
    head_commit,
    head_files,
    init_repo,
    is_bare,
    is_repo_dir,
    list_refs,
    open_repo,
    order_of,
    point_head,
    read_config,
    read_index,
    read_ref,
    read_work,
    replica_of,
    require_work_tree,
    resolve,
    status,
    work_files,
    write_config,
    write_index,
    write_ref,
)

# ===================================================================
# Staging
# ===================================================================


class NothingToCommit(RepoError):
    """A commit found the index the same as HEAD."""


def matches(path: str, spec: str) -> bool:
    """Checks whether a repo path is `spec` or under it ("" is everything)."""
    return spec in ("", ".") or path == spec or path.startswith(spec.rstrip("/") + "/")


def add(repo: Repo, specs: list[str]) -> list[str]:
    """Stages the files under each spec: new and changed files are added,
    deleted ones removed. Returns the paths whose staged content changed.

    Raises:
        RepoError: If a spec matches nothing.
    """
    require_work_tree(repo)
    index, work = read_index(repo), read_work(repo)
    staged = dict(index)
    for spec in specs:
        hits = [p for p in set(work) | set(index) if matches(p, spec)]
        if not hits:
            raise RepoError(f"pathspec {spec!r} did not match any files")
        for path in hits:
            if path in work:
                staged[path] = save_blob(repo.objects, work[path])
            else:
                staged.pop(path, None)
    write_index(repo, staged)
    return sorted(p for p in set(index) | set(staged) if index.get(p) != staged.get(p))


def remove(repo: Repo, specs: list[str], *, cached: bool = False) -> list[str]:
    """Unstages the tracked files under each spec and, unless `cached`,
    deletes them from the work tree. Returns the removed paths.

    Raises:
        RepoError: If a spec matches no tracked file.
    """
    require_work_tree(repo)
    index = read_index(repo)
    gone = sorted({p for spec in specs for p in index if matches(p, spec)})
    for spec in specs:
        if not any(matches(p, spec) for p in index):
            raise RepoError(f"pathspec {spec!r} did not match any tracked files")
    write_index(repo, {p: b for p, b in index.items() if p not in gone})
    if not cached:
        for path in gone:
            delete_work_file(repo, path)
    return gone


def restore(repo: Repo, specs: list[str], *, staged: bool = False) -> list[str]:
    """Restores files under each spec: the index from HEAD if `staged`,
    otherwise the work tree from the index. Returns the restored paths."""
    require_work_tree(repo)
    index = read_index(repo)
    if staged:
        head = head_files(repo)
        paths = sorted(
            {p for s in specs for p in set(head) | set(index) if matches(p, s)}
        )
        new = {p: b for p, b in index.items() if p not in paths}
        new.update({p: head[p] for p in paths if p in head})
        write_index(repo, new)
        return paths
    paths = sorted({p for s in specs for p in index if matches(p, s)})
    if not paths:
        raise RepoError("nothing to restore: no tracked files match")
    for path in paths:
        write_work_file(repo, path, load_blob(repo.objects, index[path]))
    return paths


def stage_tracked(repo: Repo) -> None:
    """Stages changes and deletions of tracked files (`commit -a`)."""
    index, work = read_index(repo), read_work(repo)
    write_index(
        repo,
        {p: save_blob(repo.objects, work[p]) for p in index if p in work},
    )


# ===================================================================
# The work tree
# ===================================================================


def write_work_file(repo: Repo, path: str, data: bytes) -> None:
    target = repo.root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def delete_work_file(repo: Repo, path: str) -> None:
    target = repo.root / path
    if target.is_file():
        target.unlink()
    for parent in target.parents:
        if parent == repo.root or not parent.is_dir() or any(parent.iterdir()):
            break
        parent.rmdir()


def require_clean(repo: Repo, action: str) -> None:
    if not status(repo).clean:
        raise RepoError(f"can't {action}: commit or restore your changes first")


def switch_files(repo: Repo, old: Files, new: Files) -> None:
    """Moves the work tree and index from files `old` to files `new`.

    Raises:
        RepoError: If it would overwrite an untracked file.
    """
    work = work_files(repo)
    clobbered = sorted(
        p for p in new if p not in old and p in work and work[p] != new[p]
    )
    if clobbered:
        raise RepoError("untracked files would be overwritten: " + ", ".join(clobbered))
    for path in sorted(set(old) - set(new)):
        delete_work_file(repo, path)
    for path, blob in sorted(new.items()):
        if work.get(path) != blob:
            write_work_file(repo, path, load_blob(repo.objects, blob))
    write_index(repo, new)


def files_of(repo: Repo, commit: Id | None) -> dict[str, Id]:
    if commit is None:
        return {}
    return load_instance(repo.objects, load_commit(repo.objects, commit).instance)


# ===================================================================
# Committing
# ===================================================================


def commit(
    repo: Repo, message: str, *, author: str, time: int, all_tracked: bool = False
) -> Id:
    """Commits the index: one change that turns HEAD's files into the
    staged ones, and an instance of those files. Returns the commit id.

    Raises:
        RepoError: If nothing is staged.
    """
    require_work_tree(repo)
    if all_tracked:
        stage_tracked(repo)
    head, order = head_commit(repo), order_of(repo)
    changes = hist.load_changes(repo.objects, hist.change_ids(repo.objects, head))
    tree = hist.build(changes, order)
    index = read_index(repo)
    files = {path: load_blob(repo.objects, blob) for path, blob in index.items()}
    edit = tree_edit(tree, files)
    if edit is None:
        raise NothingToCommit("nothing to commit")
    change = Change(
        hist.next_clock(changes.values()), replica_of(repo), encode_edit(edit)
    )
    # The new change has the highest clock, so it applies last; the history
    # must rebuild the staged files exactly.
    if render(apply_change(tree, change)) != files:
        raise RepoError("internal error: the change doesn't rebuild the staged files")
    record = Commit(
        instance=save_instance(repo.objects, index),
        parents=(head,) if head else (),
        changes=(save_change(repo.objects, change),),
        author=author,
        time=time,
        message=message,
    )
    oid = save_commit(repo.objects, record)
    advance_head(repo, oid)
    return oid


# ===================================================================
# Branches, tags, checkout
# ===================================================================


def branches(repo: Repo) -> dict[str, Id]:
    return list_refs(repo, "refs/heads")


def create_branch(repo: Repo, name: str, start: str = "HEAD") -> Id:
    check_name(name, "branch name")
    if read_ref(repo, f"refs/heads/{name}"):
        raise RepoError(f"branch {name!r} already exists")
    oid = resolve(repo, start)
    write_ref(repo, f"refs/heads/{name}", oid)
    return oid


def delete_branch(repo: Repo, name: str, *, force: bool = False) -> Id:
    """Deletes a branch.

    Raises:
        RepoError: If it's checked out, or (unless `force`) not merged into
            HEAD.
    """
    oid = read_ref(repo, f"refs/heads/{name}")
    if oid is None:
        raise RepoError(f"no branch {name!r}")
    if current_branch(repo) == name:
        raise RepoError(f"can't delete the checked-out branch {name!r}")
    head = head_commit(repo)
    if not force and (head is None or not hist.is_ancestor(repo.objects, oid, head)):
        raise RepoError(f"branch {name!r} isn't merged; use -D to delete it anyway")
    delete_ref(repo, f"refs/heads/{name}")
    return oid


def tags(repo: Repo) -> dict[str, Id]:
    return list_refs(repo, "refs/tags")


def create_tag(repo: Repo, name: str, rev: str = "HEAD", *, force: bool = False) -> Id:
    check_name(name, "tag name")
    if read_ref(repo, f"refs/tags/{name}") and not force:
        raise RepoError(f"tag {name!r} already exists")
    oid = resolve(repo, rev)
    write_ref(repo, f"refs/tags/{name}", oid)
    return oid


def delete_tag(repo: Repo, name: str) -> Id:
    oid = read_ref(repo, f"refs/tags/{name}")
    if oid is None:
        raise RepoError(f"no tag {name!r}")
    delete_ref(repo, f"refs/tags/{name}")
    return oid


def checkout(repo: Repo, target: str, *, new_branch: str | None = None) -> Id | None:
    """Switches the work tree to a branch, or detaches it at a revision.
    With `new_branch`, first creates that branch at `target`.

    Raises:
        RepoError: If there are uncommitted changes, or untracked files would
            be overwritten.
    """
    require_work_tree(repo)
    require_clean(repo, "switch")
    if new_branch is not None:
        create_branch(repo, new_branch, target)
        target = new_branch
    branch_tip = read_ref(repo, f"refs/heads/{target}")
    oid = branch_tip or resolve(repo, target)
    switch_files(repo, head_files(repo), files_of(repo, oid))
    if branch_tip:
        point_head(repo, branch=target)
    else:
        point_head(repo, commit=oid)
    return oid


# ===================================================================
# Merging
# ===================================================================


@dataclass(frozen=True)
class MergeResult:
    """What a merge did.

    Attributes:
        kind: "up-to-date", "fast-forward", or "merge".
        commit: HEAD's commit afterwards.
        overlaps: Paths both sides edited, whose edits were combined.
    """

    kind: Literal["up-to-date", "fast-forward", "merge"]
    commit: Id
    overlaps: tuple[str, ...] = ()


def merge(
    repo: Repo,
    rev: str,
    *,
    author: str,
    time: int,
    message: str | None = None,
    ff_only: bool = False,
    no_ff: bool = False,
) -> MergeResult:
    """Merges a revision into HEAD.

    The merged history is the union of both histories, replayed in the
    repository's order, so a merge never conflicts: concurrent edits are
    combined by the files CRDT (see files.py).

    Args:
        rev: The revision to merge.
        message: The merge commit's message.
        ff_only: Refuse unless HEAD can fast-forward.
        no_ff: Make a merge commit even when HEAD could fast-forward.

    Raises:
        RepoError: If there are uncommitted changes, or `ff_only` and the
            histories diverged.
    """
    require_work_tree(repo)
    require_clean(repo, "merge")
    theirs, ours = resolve(repo, rev), head_commit(repo)
    objects = repo.objects
    if ours is not None and hist.is_ancestor(objects, theirs, ours):
        return MergeResult("up-to-date", ours)
    if ours is None or (hist.is_ancestor(objects, ours, theirs) and not no_ff):
        switch_files(repo, files_of(repo, ours), files_of(repo, theirs))
        advance_head(repo, theirs)
        return MergeResult("fast-forward", theirs)
    if ff_only:
        raise RepoError(f"can't fast-forward to {rev}: the histories diverged")
    changes = hist.load_changes(
        objects, hist.change_ids(objects, ours) | hist.change_ids(objects, theirs)
    )
    record = Commit(
        instance=hist.save_tree(objects, hist.build(changes, order_of(repo))),
        parents=(ours, theirs),
        author=author,
        time=time,
        message=message or f"Merge {rev}",
    )
    oid = save_commit(objects, record)
    switch_files(repo, files_of(repo, ours), load_instance(objects, record.instance))
    advance_head(repo, oid)
    return MergeResult("merge", oid, tuple(hist.overlaps(objects, ours, theirs)))


# ===================================================================
# Remotes
# ===================================================================


def remotes(repo: Repo) -> dict[str, str]:
    return dict(read_config(repo).get("remotes", {}))


def add_remote(repo: Repo, name: str, location: str) -> None:
    check_name(name, "remote name")
    config = read_config(repo)
    if name in config["remotes"]:
        raise RepoError(f"remote {name!r} already exists")
    config["remotes"][name] = location
    write_config(repo, config)


def remove_remote(repo: Repo, name: str) -> None:
    config = read_config(repo)
    if config["remotes"].pop(name, None) is None:
        raise RepoError(f"no remote {name!r}")
    write_config(repo, config)
    for branch in list_refs(repo, f"refs/remotes/{name}"):
        delete_ref(repo, f"refs/remotes/{name}/{branch}")


def open_remote(repo: Repo, name: str) -> Repo:
    """Opens a remote repository, checking it orders history the same way.

    Raises:
        RepoError: If the remote is unknown, missing, or orders differently.
    """
    location = remotes(repo).get(name)
    if location is None:
        raise RepoError(f"no remote {name!r}")
    other = open_repo(Path(location))
    mine, theirs = read_config(repo)["order"], read_config(other)["order"]
    if mine != theirs:
        raise RepoError(f"remote {name!r} orders history by {theirs!r}, not {mine!r}")
    return other


def copy_objects(src: Repo, dst: Repo, tips: list[Id]) -> int:
    """Copies what `dst` lacks of the history behind `tips`. Returns the
    number of objects copied."""
    missing = hist.missing_objects(src.objects, dst.objects, tips)
    for oid in missing:
        write_raw(dst.objects, oid, read_raw(src.objects, oid))
    return len(missing)


Update = tuple[Id | None, Id]
"""A ref's old and new commit."""


def fetch(repo: Repo, name: str) -> dict[str, Update]:
    """Copies a remote's branches and tags, and records its branches as
    refs/remotes/<name>/<branch>. Returns the remote branches that moved."""
    other = open_remote(repo, name)
    heads, their_tags = branches(other), tags(other)
    copy_objects(other, repo, [*heads.values(), *their_tags.values()])
    known = list_refs(repo, f"refs/remotes/{name}")
    moved = {}
    for branch, oid in heads.items():
        if known.get(branch) != oid:
            write_ref(repo, f"refs/remotes/{name}/{branch}", oid)
            moved[branch] = (known.get(branch), oid)
    for branch in set(known) - set(heads):
        delete_ref(repo, f"refs/remotes/{name}/{branch}")
    for tag, oid in their_tags.items():
        if read_ref(repo, f"refs/tags/{tag}") is None:
            write_ref(repo, f"refs/tags/{tag}", oid)
    return moved


def push(repo: Repo, name: str, branch: str | None = None) -> Update | None:
    """Sends a branch to a remote. Returns its old and new commit there, or
    None if it was already up to date.

    Raises:
        RepoError: If the remote branch has commits this one lacks (pull,
            which merges without conflicts, then push), or is checked out in
            the remote's work tree.
    """
    branch = branch or current_branch(repo)
    if branch is None:
        raise RepoError("HEAD is detached; name a branch to push")
    oid = read_ref(repo, f"refs/heads/{branch}")
    if oid is None:
        raise RepoError(f"no branch {branch!r}")
    other = open_remote(repo, name)
    old = read_ref(other, f"refs/heads/{branch}")
    if old == oid:
        return None
    copy_objects(repo, other, [oid])
    if old is not None and not hist.is_ancestor(other.objects, old, oid):
        raise RepoError(
            f"{name}/{branch} has commits you don't; pull (merges never "
            "conflict), then push"
        )
    if not is_bare(other) and current_branch(other) == branch:
        raise RepoError(
            f"{branch!r} is checked out in {name}; push to a bare repository"
        )
    write_ref(other, f"refs/heads/{branch}", oid)
    write_ref(repo, f"refs/remotes/{name}/{branch}", oid)
    return (old, oid)


def pull(
    repo: Repo, name: str, *, author: str, time: int, ff_only: bool = False
) -> MergeResult:
    """Fetches a remote, then merges its copy of the current branch."""
    if current_branch(repo) is None:
        raise RepoError("HEAD is detached; check out a branch to pull into")
    fetch(repo, name)
    return merge_fetched(repo, name, author=author, time=time, ff_only=ff_only)


def merge_fetched(
    repo: Repo, name: str, *, author: str, time: int, ff_only: bool = False
) -> MergeResult:
    """Merges a remote's copy of the current branch, as last fetched: the
    second half of pull."""
    branch = current_branch(repo)
    if branch is None:
        raise RepoError("HEAD is detached; check out a branch to pull into")
    if read_ref(repo, f"refs/remotes/{name}/{branch}") is None:
        raise RepoError(f"{name} has no branch {branch!r}")
    return merge(
        repo,
        f"{name}/{branch}",
        author=author,
        time=time,
        message=f"Merge {name}/{branch}",
        ff_only=ff_only,
    )


@dataclass(frozen=True)
class SyncResult:
    """What a sync did.

    Attributes:
        kind: "up-to-date", "ahead" (they lack changes we have),
            "fast-forward", "adopted" (we moved to their commit, which holds
            every change ours does), or "merged".
        commit: HEAD's commit afterwards.
        pushed: Whether the branch was pushed (only to bare remotes).
    """

    kind: Literal["up-to-date", "ahead", "fast-forward", "adopted", "merged"]
    commit: Id | None
    pushed: bool = False


def adopt(repo: Repo, commit: Id) -> None:
    """Moves HEAD's branch and the work tree to `commit`."""
    require_clean(repo, "sync")
    switch_files(repo, files_of(repo, head_commit(repo)), files_of(repo, commit))
    advance_head(repo, commit)


def reconcile(repo: Repo, name: str, *, author: str, time: int) -> SyncResult:
    """Brings HEAD's branch together with the remote's copy, as last fetched.

    A history is its set of changes, so when their history holds every
    change ours does, we move to their commit instead of merging: nothing is
    lost and no merge commit is made. When both hold the same changes, the
    smaller commit id wins, so two replicas syncing with each other settle
    on one commit instead of merging each other's merges forever.

    Raises:
        RepoError: If HEAD is detached or there are uncommitted changes.
    """
    require_work_tree(repo)
    branch = current_branch(repo)
    if branch is None:
        raise RepoError("HEAD is detached; check out a branch to sync")
    ours = head_commit(repo)
    theirs = read_ref(repo, f"refs/remotes/{name}/{branch}")
    if theirs is None or theirs == ours:
        return SyncResult("up-to-date" if theirs == ours else "ahead", ours)
    objects = repo.objects
    mine, yours = hist.change_ids(objects, ours), hist.change_ids(objects, theirs)
    if ours is None or hist.is_ancestor(objects, ours, theirs):
        adopt(repo, theirs)
        return SyncResult("fast-forward", theirs)
    if yours >= mine and (yours != mine or theirs < ours):
        adopt(repo, theirs)
        return SyncResult("adopted", theirs)
    if mine >= yours:
        return SyncResult("ahead", ours)
    result = merge(
        repo,
        f"{name}/{branch}",
        author=author,
        time=time,
        message=f"Sync {name}/{branch}",
    )
    return SyncResult("merged", result.commit)


def sync(repo: Repo, name: str, *, author: str, time: int) -> SyncResult:
    """Fetches a remote, reconciles HEAD's branch with it, and pushes the
    result if the remote is bare. Never conflicts.

    Raises:
        RepoError: As `reconcile`, or if the remote can't be opened.
    """
    fetch(repo, name)
    result = reconcile(repo, name, author=author, time=time)
    other = open_remote(repo, name)
    branch = current_branch(repo)
    if result.commit is None or not is_bare(other):
        return result
    if read_ref(other, f"refs/heads/{branch}") == result.commit:
        return result
    push(repo, name, branch)
    return SyncResult(result.kind, result.commit, pushed=True)


def sync_needed(repo: Repo, name: str) -> bool:
    """Checks cheaply whether `sync` would do anything: the remote's branch
    moved since the last fetch, or a bare remote lacks our commit."""
    branch = current_branch(repo)
    if branch is None:
        return False
    other = open_remote(repo, name)
    theirs = read_ref(other, f"refs/heads/{branch}")
    if theirs != read_ref(repo, f"refs/remotes/{name}/{branch}"):
        return True
    return is_bare(other) and theirs != head_commit(repo)


def clone(source: Path, target: Path, *, bare: bool = False) -> Repo:
    """Copies a repository: a new replica with the same history and order.

    Raises:
        RepoError: If `target` is a non-empty directory.
    """
    other = open_repo(source)
    if target.exists() and any(target.iterdir()):
        raise RepoError(f"{target} exists and isn't empty")
    target.mkdir(parents=True, exist_ok=True)
    repo = init_repo(target, bare=bare, order=read_config(other)["order"])
    add_remote(repo, "origin", str(other.root))
    fetch(repo, "origin")
    branch = current_branch(other) or "main"
    oid = read_ref(repo, f"refs/remotes/origin/{branch}")
    point_head(repo, branch=branch)
    if oid is not None:
        write_ref(repo, f"refs/heads/{branch}", oid)
        if not bare:
            switch_files(repo, {}, files_of(repo, oid))
    return repo


# ===================================================================
# Instances and histories
# ===================================================================


@dataclass(frozen=True)
class InstanceInfo:
    """An instance and the histories that arrive at it.

    Attributes:
        instance: The instance id.
        paths: Each commit with this instance, and how many changes its
            history has.
        minimal: How many changes a minimal history for it has.
    """

    instance: Id
    paths: tuple[tuple[Id, Commit, int], ...]
    minimal: int


def instance_info(repo: Repo, rev: str) -> InstanceInfo:
    commit = load_commit(repo.objects, resolve(repo, rev))
    paths = tuple(
        (oid, c, len(hist.change_ids(repo.objects, oid)))
        for oid, c in hist.paths_to(repo.objects, commit.instance)
    )
    minimal = len(hist.minimal_history(repo.objects, paths[0][0], order_of(repo)))
    return InstanceInfo(commit.instance, paths, minimal)


def changes_of(
    repo: Repo, rev: str, *, minimal: bool = False
) -> list[tuple[Id, Change]]:
    """Returns a revision's history in apply order, or a minimal one."""
    oid, order = resolve(repo, rev), order_of(repo)
    changes = (
        hist.minimal_history(repo.objects, oid, order)
        if minimal
        else hist.history(repo.objects, oid, order)
    )
    return [(c.hash(), c) for c in changes]


# ===================================================================
# Domains and configurations
# ===================================================================


def read_domains(repo: Repo, source: str = "work") -> list[dom.Domain]:
    """The domains declared in the work tree, the index, or a revision.

    Raises:
        RepoError: If the declarations are malformed.
    """
    files, load = snapshot(repo, source)
    blob = files.get(dom.DOMAINS_FILE)
    try:
        return dom.parse_domains(load(blob).decode()) if blob else []
    except dom.DomainError as error:
        raise RepoError(str(error)) from None


def edit_domains(
    repo: Repo, change: Callable[[list[dom.Domain]], list[dom.Domain]]
) -> list[dom.Domain]:
    """Applies `change` to the work tree's declarations and writes them.

    Raises:
        RepoError: If the change is invalid.
    """
    require_work_tree(repo)
    try:
        domains = change(read_domains(repo))
    except dom.DomainError as error:
        raise RepoError(str(error)) from None
    write_work_file(repo, dom.DOMAINS_FILE, dom.dump_domains(domains).encode())
    return domains


def stores(repo: Repo) -> list[Repo]:
    """The repositories of the project's store domains that are there."""
    found = [nested_repo(repo, d) for d in read_domains(repo) if d.kind == "store"]
    return [r for r in found if r is not None]


def nested_repo(repo: Repo, domain: dom.Domain) -> Repo | None:
    """The repository a submodule domain points at, if it's there."""
    root = repo.root / (domain.path or "")
    return Repo(root, root / DIR) if is_repo_dir(root) else None


def pin_value(repo: Repo, name: str) -> Id:
    """The commit a submodule's repository is at now.

    Raises:
        RepoError: If the domain isn't a submodule, or its repository is
            missing or has no commits.
    """
    found = dom.group_by_name(read_domains(repo)).get(name)
    if not found or found[0].kind != "submodule":
        raise RepoError(f"no submodule domain {name!r}")
    nested = nested_repo(repo, found[0])
    commit = head_commit(nested) if nested else None
    if commit is None:
        raise RepoError(
            f"no commit to pin: {found[0].path} isn't an ff repository with commits"
        )
    return commit


def configuration(
    repo: Repo, source: str = "work"
) -> tuple[list[dom.Domain], dom.Configuration]:
    """The declarations and the configuration of the work tree, the index,
    or a revision."""
    files, _ = snapshot(repo, source)
    domains = read_domains(repo, source)
    return domains, dom.configure(domains, files)


def blame_file(repo: Repo, path: str, rev: str = "HEAD") -> list[BlameLine]:
    """Blames each line of a file in a revision (see blame.py).

    Raises:
        RepoError: If the file isn't in the revision.
    """
    try:
        return blame(repo.objects, resolve(repo, rev), path, order_of(repo))
    except NotInRevision:
        raise RepoError(f"{path!r} isn't a file in {rev}") from None


def squash_message(repo: Repo, base: Id, head: Id) -> str:
    """The default message: how many commits, then each one's subject."""
    kept = hist.ancestors(repo.objects, base)
    commits = [c for oid, c in hist.log_order(repo.objects, head) if oid not in kept]
    subjects = [c.subject for c in commits]
    lines = "\n".join(f"* {s}" for s in reversed(subjects))
    return f"Squash {len(commits)} commits\n\n{lines}"


def squash(
    repo: Repo,
    base_rev: str,
    *,
    author: str,
    time: int,
    strategy: sq.Strategy = "blame",
    message: str | None = None,
) -> sq.Squash:
    """Replaces the commits after `base_rev` up to HEAD with one commit
    whose single change does what they did (see squash.py). The files,
    index, and work tree stay as they are.

    Raises:
        RepoError: If HEAD has no commits, `base_rev` isn't before HEAD, or
            the squash fails.
    """
    head = head_commit(repo)
    if head is None:
        raise RepoError("HEAD has no commits yet")
    base = resolve(repo, base_rev)
    if base == head or not hist.is_ancestor(repo.objects, base, head):
        raise RepoError(f"{base_rev} must come before HEAD")
    try:
        result = sq.squash(
            repo.objects,
            base,
            head,
            order=order_of(repo),
            strategy=strategy,
            replica=replica_of(repo),
            author=author,
            time=time,
            message=message or squash_message(repo, base, head),
        )
    except sq.SquashError as error:
        raise RepoError(str(error)) from None
    if result.change is not None:
        save_change(repo.objects, result.change)
    advance_head(repo, save_commit(repo.objects, result.commit))
    return result


def verify(repo: Repo, rev: str) -> tuple[Id, Id]:
    """Replays a revision's history. Returns the instance it records and the
    instance the replay builds; they match for a sound history."""
    oid = resolve(repo, rev)
    built = render(hist.tree_at(repo.objects, oid, order_of(repo)))
    rebuilt = instance_id({path: blob_id(data) for path, data in built.items()})
    return load_commit(repo.objects, oid).instance, rebuilt


# ===================================================================
# Diffs
# ===================================================================

Loader = Callable[[Id], bytes]


def snapshot(repo: Repo, source: str) -> tuple[Files, Loader]:
    """Returns files and a blob loader for "work", "index", or a revision."""
    load = partial(load_blob, repo.objects)
    if source == "work":
        data = read_work(repo)
        blobs = {blob_id(d): d for d in data.values()}
        return {p: blob_id(d) for p, d in data.items()}, blobs.__getitem__
    if source == "index":
        return read_index(repo), load
    return files_of(repo, resolve(repo, source)), load


def diff_files(
    old: Files, new: Files, load_old: Loader, load_new: Loader
) -> Iterator[str]:
    """Yields a unified diff from files `old` to files `new`, line by line."""
    for path in sorted(set(old) | set(new)):
        a, b = old.get(path), new.get(path)
        if a == b:
            continue
        yield f"diff a/{path} b/{path}"
        before = load_old(a) if a else b""
        after = load_new(b) if b else b""
        text_a, text_b = as_text(before), as_text(after)
        if text_a is None or text_b is None:
            yield f"Binary files {'a/' + path if a else '/dev/null'} and {'b/' + path if b else '/dev/null'} differ"
            continue
        lines = list(
            unified_diff(
                text_a.splitlines(),
                text_b.splitlines(),
                f"a/{path}" if a else "/dev/null",
                f"b/{path}" if b else "/dev/null",
                lineterm="",
            )
        )
        if lines:
            yield from lines
        elif a is None or b is None:
            yield f"{'new' if a is None else 'deleted'} empty file {path}"
        else:
            yield f"(only line endings differ in {path})"
