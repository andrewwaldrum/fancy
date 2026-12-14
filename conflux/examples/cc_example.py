"""cc: two clones edit the same file at once, and the merge never conflicts.

Runs in a temporary directory, using the cc commands as functions.
"""

import tempfile
from pathlib import Path

from conflux.vcs import commands as cc
from conflux.vcs.repo import init_repo


def write(repo, path, text):
    (repo.root / path).write_text(text)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    init_repo(root / "origin", bare=True)

    # Alice starts the project and pushes it.
    alice = cc.clone(root / "origin", root / "alice")
    write(alice, "plan.txt", "goal\nsteps\nrisks\n")
    cc.add(alice, ["plan.txt"])
    cc.commit(alice, "start the plan", author="alice", time=1)
    cc.push(alice, "origin")

    # Bob clones it. Both edit plan.txt at the same time.
    bob = cc.clone(root / "origin", root / "bob")
    write(alice, "plan.txt", "GOAL\nsteps\nrisks\n")
    cc.commit(alice, "sharpen the goal", author="alice", time=2, all_tracked=True)
    cc.push(alice, "origin")

    write(bob, "plan.txt", "goal\nsteps\nrisks\nbudget\n")
    cc.commit(bob, "add a budget", author="bob", time=3, all_tracked=True)

    # Bob pulls before pushing (a push of diverged history is refused).
    # The pull merges both edits.
    result = cc.pull(bob, "origin", author="bob", time=4)
    print(result.kind, "combining edits in", ", ".join(result.overlaps))
    print((bob.root / "plan.txt").read_text(), end="")
    assert (bob.root / "plan.txt").read_text() == "GOAL\nsteps\nrisks\nbudget\n"
    cc.push(bob, "origin")

    # Alice merges the same two histories herself, with a merge commit of
    # her own: a different commit, the same instance.
    cc.fetch(alice, "origin")
    alice_merge = cc.merge(alice, "origin/main~1", author="alice", time=5)
    info = cc.instance_info(alice, "HEAD")
    print(f"instance {info.instance[:12]} is reached by {len(info.paths)} commits")
    assert alice_merge.commit != result.commit
    assert len(info.paths) == 2

    # The instance is what its history builds.
    recorded, rebuilt = cc.verify(bob, "HEAD")
    assert recorded == rebuilt == info.instance
