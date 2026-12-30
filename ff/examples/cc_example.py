"""cc: merges that never conflict, a journal of every command, undo, and serve.

Runs in a temporary directory. The first part uses the cc commands as
functions; the rest runs the `cc` command line, which records every command
in the repository's journal.
"""

import tempfile
from pathlib import Path

from conflux.vcs import commands as cfx
from conflux.vcs import serve
from conflux.vcs.cli import run_captured
from conflux.vcs.repo import init_repo, open_repo


def write(root, path, text):
    (root / path).write_text(text)


def cc(where, *argv):
    """Runs a cc command line in `where` and returns its output."""
    code, out = run_captured(where, list(argv))
    assert code == 0, out
    return out


def entry(where, text):
    """The journal number of the last entry whose description is `text`."""
    lines = cc(where, "journal").splitlines()
    return [line.split()[0] for line in lines if line.split("  (")[0].endswith(text)][
        -1
    ]


def section(title):
    print(f"\n=== {title}")


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)

    # ---------------------------------------------------------------
    section("Concurrent edits merge without conflicts")
    init_repo(root / "origin", bare=True)

    alice = cfx.clone(root / "origin", root / "alice")
    write(alice.root, "plan.txt", "goal\nsteps\nrisks\n")
    cfx.add(alice, ["plan.txt"])
    cfx.commit(alice, "start the plan", author="alice", time=1)
    cfx.push(alice, "origin")

    bob = cfx.clone(root / "origin", root / "bob")
    write(alice.root, "plan.txt", "GOAL\nsteps\nrisks\n")
    cfx.commit(alice, "sharpen the goal", author="alice", time=2, all_tracked=True)
    cfx.push(alice, "origin")

    write(bob.root, "plan.txt", "goal\nsteps\nrisks\nbudget\n")
    cfx.commit(bob, "add a budget", author="bob", time=3, all_tracked=True)

    # Bob pulls before pushing (a push of diverged history is refused).
    # The pull merges both edits.
    result = cfx.pull(bob, "origin", author="bob", time=4)
    print(result.kind, "combining edits in", ", ".join(result.overlaps))
    print((bob.root / "plan.txt").read_text(), end="")
    assert (bob.root / "plan.txt").read_text() == "GOAL\nsteps\nrisks\nbudget\n"
    cfx.push(bob, "origin")

    # Alice merges the same two histories herself, with a merge commit of
    # her own: a different commit, the same instance.
    cfx.fetch(alice, "origin")
    alice_merge = cfx.merge(alice, "origin/main~1", author="alice", time=5)
    info = cfx.instance_info(alice, "HEAD")
    print(f"instance {info.instance[:12]} is reached by {len(info.paths)} commits")
    assert alice_merge.commit != result.commit
    assert len(info.paths) == 2

    # The instance is what its history builds.
    recorded, rebuilt = cfx.verify(bob, "HEAD")
    assert recorded == rebuilt == info.instance

    # ---------------------------------------------------------------
    section("The journal records every command")
    notes = root / "notes"
    notes.mkdir()
    cc(notes, "init")
    write(notes, "todo.txt", "buy milk\n")
    cc(notes, "add", "todo.txt")
    cc(notes, "commit", "-m", "start a list")
    cc(notes, "checkout", "-b", "ideas")
    write(notes, "todo.txt", "buy milk\nwrite a vcs\n")  # an edit outside cc
    cc(notes, "commit", "-am", "an idea")
    cc(notes, "status")
    print(cc(notes, "journal"), end="")

    # ---------------------------------------------------------------
    section("Undo the last command that changed anything")
    print(cc(notes, "undo"), end="")  # the commit; status changed nothing
    print(cc(notes, "log", "--oneline"), end="")
    assert "an idea" not in cc(notes, "log", "--oneline")

    # ---------------------------------------------------------------
    section("Undo a command in the middle, replaying the rest")
    redo = entry(notes, "undo 6")  # undoing the undo redoes the commit
    print(cc(notes, "undo", redo), end="")
    print(cc(notes, "undo", entry(notes, "checkout -b ideas")), end="")
    print(cc(notes, "log", "--oneline"), end="")
    # Without the checkout, "an idea" was committed straight onto main.
    assert cc(notes, "branch") == "* main\n"
    assert "an idea" in cc(notes, "log", "--oneline")
    print(cc(notes, "journal", "-n", "6"), end="")

    # ---------------------------------------------------------------
    section("cc serve: every file change saved and kept in sync")
    # `cc serve --sync origin` runs this loop for real, with a live status
    # screen and a prompt for cc commands. Here two servers are stepped by
    # hand with a pretend clock so the example finishes at once.
    options = serve.ServeOptions(settle=1, remotes=("origin",), sync_every=0)

    def start(repo):
        run = lambda argv: run_captured(repo.root, argv)  # noqa: E731
        return serve.start(open_repo(repo.root), options, run, 0)

    servers = [start(alice), start(bob)]
    for s in servers:  # bring both up to date with origin
        serve.tick(s, 0)
    write(alice.root, "plan.txt", "GOAL\nsteps\nrisks\nbudget\nteam\n")
    write(bob.root, "plan.txt", "GOAL\nsmall steps\nrisks\nbudget\n")
    for now in range(1, 8):
        for s in servers:
            serve.tick(s, now)

    for s, name in zip(servers, ["alice", "bob"]):
        print(f"{name}:", *(e.split("  ", 1)[1] for e in s.events[1:]), sep="\n  ")
    merged = "GOAL\nsmall steps\nrisks\nbudget\nteam\n"
    assert (alice.root / "plan.txt").read_text() == merged
    assert (bob.root / "plan.txt").read_text() == merged
    print("both now hold:", merged.replace("\n", " | "))
    print(serve.screen(servers[1]).split("\n\nEvents")[0])
