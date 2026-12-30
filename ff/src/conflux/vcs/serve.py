"""cc serve: an always-on cc.

The server watches the work tree. Once changed files have been still for a
moment, it stages and commits them, so every change becomes a revision. It
can keep remotes in sync (`cc sync`, which never conflicts), shows a status
screen, and runs cc commands typed at its prompt. Everything it does goes
through ordinary cc commands, so all of it is in the journal and can be
undone.

One loop can serve several repositories (`Target`s): the first takes the
typed commands and fills the screen; the others, such as the issue
tracker's own repository, are saved and synced alongside it, each with its
own remotes. The server doesn't know what they are.

The loop is built from small steps that take the time as an argument, so it
can be driven by hand (tests, examples) as well as by `serve`:

    server = start(repo, options, run, now)
    tick(server, now)        # check files and remotes; True if anything changed
    handle(server, line)     # run one typed command; False to quit
    screen(server)           # the status screen, as text
"""

from __future__ import annotations

import queue
import shlex
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TextIO

from fancy_data_store.history import log_order
from fancy_types.hashing import short_of

from . import commands as cmd
from . import journal as jr
from .repo import (
    Repo,
    RepoError,
    current_branch,
    head_commit,
    read_index,
    read_ref,
    require_work_tree,
    status,
    work_paths,
)

Runner = Callable[[list[str]], tuple[int, str]]
"""Runs a cc command line in the repository: argv -> (exit status, output)."""

Fingerprint = dict[str, tuple[int, int]]
"""Each work file's modification time and size: cheap to read, and changes
whenever the file does."""

HELP = """\
Type a cit command without the "cit", for example:
  log --oneline        journal          undo [N]       status
  checkout -b idea     sync origin      diff HEAD~1
Files are saved as commits once they have been still for a moment.
quit (or Ctrl-C) stops serving."""


@dataclass(frozen=True)
class ServeOptions:
    """How the server behaves.

    Attributes:
        interval: Seconds between checks of the work tree.
        settle: Seconds changed files must be still before they're saved.
        remotes: Remotes to keep in sync.
        sync_every: Seconds between checks of each remote.
        max_wait: Seconds after which changes are saved even if files
            keep changing (a log being written never settles).
    """

    interval: float = 0.5
    settle: float = 1.0
    remotes: tuple[str, ...] = ()
    sync_every: float = 2.0
    max_wait: float = 30.0


@dataclass(frozen=True)
class Target:
    """A repository to serve, how, and how to run cit in it."""

    repo: Repo
    options: ServeOptions
    run: Runner


@dataclass
class Server:
    """The server's running state.

    Attributes:
        repo: The repository served.
        options: How it behaves.
        run: Runs cc commands.
        seen: The work tree's fingerprint at the last check.
        pending: Paths changed since the last save.
        changed_at: When files last changed, while a save is pending.
        pending_since: When the pending changes began.
        synced_at: When each remote was last checked.
        remote_state: A line about each remote, for the screen.
        events: What the server did, oldest first.
        output: The last typed command and its output.
        journal_mtime: The journal file's time, to notice other terminals.
    """

    repo: Repo
    options: ServeOptions
    run: Runner
    seen: Fingerprint = field(default_factory=dict)
    pending: set[str] = field(default_factory=set)
    changed_at: float | None = None
    pending_since: float | None = None
    synced_at: dict[str, float] = field(default_factory=dict)
    remote_state: dict[str, str] = field(default_factory=dict)
    events: list[str] = field(default_factory=list)
    output: str = ""
    journal_mtime: float = 0.0


# ===================================================================
# Watching files
# ===================================================================


def fingerprint(repo: Repo) -> Fingerprint:
    """Reads every work file's modification time and size."""
    found = {}
    for path in work_paths(repo):
        try:
            stat = (repo.root / path).stat()
        except FileNotFoundError:  # deleted while we looked
            continue
        found[path] = (stat.st_mtime_ns, stat.st_size)
    return found


def changed_paths(old: Fingerprint, new: Fingerprint) -> set[str]:
    return {p for p in old.keys() | new.keys() if old.get(p) != new.get(p)}


def journal_mtime(repo: Repo) -> float:
    path = repo.dir / jr.JOURNAL
    return path.stat().st_mtime if path.exists() else 0.0


def unstaged(repo: Repo) -> set[str]:
    """Paths whose work file differs from the index, or isn't in it."""
    st = status(repo)
    return set(st.unstaged) | set(st.untracked)


def rebaseline(server: Server) -> None:
    """Catches up after a cc command ran. Files it changed match the index
    afterwards, so they aren't edits to save; a changed file that doesn't
    match was edited meanwhile and is still pending."""
    current = fingerprint(server.repo)
    moved = changed_paths(server.seen, current)
    server.seen = current
    server.journal_mtime = journal_mtime(server.repo)
    if moved:
        edited = moved & unstaged(server.repo)
        server.pending |= edited
        if edited and server.changed_at is None:
            server.changed_at = 0.0  # save at the next tick


def note(server: Server, text: str) -> None:
    server.events.append(f"{time.strftime('%H:%M:%S')}  {text}")


def summarize(paths: list[str], limit: int = 3) -> str:
    more = f" +{len(paths) - limit} more" if len(paths) > limit else ""
    return ", ".join(paths[:limit]) + more


def uncommitted(repo: Repo) -> set[str]:
    st = status(repo)
    return set(st.staged) | set(st.unstaged) | set(st.untracked)


def start(repo: Repo, options: ServeOptions, run: Runner, now: float) -> Server:
    """Starts serving. Changes made while no server ran are saved first.

    Raises:
        RepoError: If the repository is bare.
    """
    require_work_tree(repo)
    server = Server(repo, options, run)
    rebaseline(server)
    server.pending = uncommitted(repo)
    server.changed_at = now if server.pending else None
    note(server, f"serving {repo.root}")
    return server


def save(server: Server) -> str | None:
    """Stages and commits the pending paths. Returns the commit message, or
    None if there was nothing to commit."""
    repo, paths = server.repo, sorted(server.pending)
    server.pending, server.changed_at, server.pending_since = set(), None, None
    live = set(work_paths(repo)) | set(read_index(repo))
    staged = [p for p in paths if p in live]
    if staged:
        code, out = server.run(["add", *staged])
        if code:
            note(server, f"couldn't stage: {out.strip()}")
            return None
    changed = sorted(status(repo).staged)
    if not changed:
        rebaseline(server)
        return None
    message = f"save {summarize(changed)}"
    code, out = server.run(["commit", "-m", message])
    note(server, message if code == 0 else f"couldn't commit: {out.strip()}")
    rebaseline(server)
    return message if code == 0 else None


# ===================================================================
# Syncing
# ===================================================================


def remote_line(repo: Repo, name: str) -> str:
    """Whether a remote has our commit, for the screen."""
    branch = current_branch(repo)
    other = cmd.open_remote(repo, name)
    theirs = read_ref(other, f"refs/heads/{branch}") if branch else None
    if theirs == head_commit(repo):
        return "in sync"
    return (
        "they have changes to merge"
        if cmd.sync_needed(repo, name)
        else ("ahead: waiting for them to sync")
    )


def sync_remote(server: Server, name: str) -> bool:
    """Syncs one remote if it needs it. Returns whether anything ran."""
    repo = server.repo
    try:
        needed = cmd.sync_needed(repo, name)
    except RepoError as error:
        server.remote_state[name] = f"unreachable: {error}"
        return False
    if needed and not server.pending and status(repo).clean:
        code, out = server.run(["sync", name])
        note(server, out.strip().removeprefix("cit: "))
        rebaseline(server)
    try:
        server.remote_state[name] = remote_line(repo, name)
    except RepoError as error:
        server.remote_state[name] = f"unreachable: {error}"
    return needed


# ===================================================================
# The loop's steps
# ===================================================================


def due_to_save(server: Server, now: float) -> bool:
    """Whether pending changes have settled, or waited long enough."""
    if server.changed_at is None:
        return False
    settled = now - server.changed_at >= server.options.settle
    since = server.pending_since if server.pending_since is not None else now
    return settled or now - since >= server.options.max_wait


def tick(server: Server, now: float) -> bool:
    """Checks the work tree and remotes once, saving and syncing as due.

    Returns:
        Whether anything changed, so the screen needs redrawing.
    """
    changed = False
    if journal_mtime(server.repo) != server.journal_mtime:
        rebaseline(server)  # a cc command ran in another terminal
        changed = True
    current = fingerprint(server.repo)
    edits = changed_paths(server.seen, current)
    if edits:
        server.seen = current
        server.pending |= edits
        server.changed_at = now
        if server.pending_since is None:
            server.pending_since = now
        changed = True
    if due_to_save(server, now):
        save(server)
        changed = True
    for name in server.options.remotes:
        if now - server.synced_at.get(name, float("-inf")) >= server.options.sync_every:
            server.synced_at[name] = now
            before = server.remote_state.get(name)
            ran = sync_remote(server, name)
            changed = changed or ran or before != server.remote_state.get(name)
    return changed


def is_save(record: jr.Record) -> bool:
    """Whether a record is a commit the server made to save edits."""
    argv = record.argv
    return (
        argv[:2] == ["commit", "-m"] and len(argv) > 2 and argv[2].startswith("save ")
    )


def undo_target(server: Server) -> int | None:
    """What a bare `undo` takes back in serve: the last command that changed
    anything, except that a save is undone by cancelling the edit it saved,
    which also puts the files back."""
    journal = jr.open_journal(server.repo, unused_executor)
    try:
        last = jr.last_command(journal)
    except jr.UndoError:
        return None
    if not is_save(last.record):
        return last.number
    edits = [
        e
        for e in jr.entries(journal)[: last.number - 1]
        if e.record.kind == "outside" and e.undone_by is None
    ]
    return edits[-1].number if edits else last.number


def handle(server: Server, line: str) -> bool:
    """Runs one line typed at the prompt.

    Returns:
        False if the server should stop.
    """
    try:
        argv = shlex.split(line)
    except ValueError as error:
        server.output = f"$ {line}\n{error}"
        return True
    if argv[:1] in (["cit"], ["cc"]):
        argv = argv[1:]
    if not argv:
        return True
    if argv[0] in ("quit", "exit", "q"):
        return False
    if argv[0] in ("help", "?"):
        server.output = HELP
    elif argv[0] == "serve":
        server.output = "already serving"
    else:
        if argv == ["undo"] and (target := undo_target(server)) is not None:
            argv = ["undo", str(target)]
        code, out = server.run(argv)
        server.output = f"$ cit {shlex.join(argv)}\n{out}"
        rebaseline(server)
    return True


def stop(server: Server) -> None:
    """Saves anything still pending."""
    if server.pending:
        save(server)


# ===================================================================
# The screen
# ===================================================================

STATUS_MARKS = {"added": "A", "modified": "M", "deleted": "D"}


def file_lines(server: Server) -> list[str]:
    st = status(server.repo)
    lines = [
        f"  {STATUS_MARKS.get(s, '?')}  {p}  (staged)" for p, s in st.staged.items()
    ]
    lines += [f"  {STATUS_MARKS.get(s, '?')}  {p}" for p, s in st.unstaged.items()]
    lines += [f"  ?  {p}" for p in st.untracked]
    if server.pending:
        lines.append(f"  saving soon: {summarize(sorted(server.pending), 5)}")
    return lines or ["  all saved"]


def revision_lines(repo: Repo, count: int = 5) -> list[str]:
    head = head_commit(repo)
    if head is None:
        return ["  (no commits yet)"]
    lines = []
    for oid, commit in log_order(repo.objects, head)[:count]:
        subject = commit.subject
        lines.append(f"  {short_of(oid, 8)}  {subject}")
    return lines


def unused_executor(repo: Repo, record: jr.Record) -> None:
    raise RepoError("the screen never replays")


def journal_lines(repo: Repo, count: int = 5) -> list[str]:
    journal = jr.open_journal(repo, unused_executor)
    listed = jr.entries(journal)
    numbers = {e.hash: e.number for e in listed}
    return [
        f"  {e.number:>4}{'x' if e.undone_by else ' '} {jr.describe(e.record, numbers)}"
        for e in listed[-count:]
    ]


def screen(server: Server, others: Sequence[Server] = ()) -> str:
    """The status screen, as text: the main repository, then a short
    section for each other one served."""
    repo = server.repo
    branch = current_branch(repo) or "(detached)"
    remotes = [
        f"  {n}: {server.remote_state.get(n, 'checking')}"
        for n in server.options.remotes
    ]
    output = server.output.rstrip().splitlines()[-12:]
    sections = [
        [f"cit serve  {repo.root}  on {branch}"],
        ["Files", *file_lines(server)],
        ["Revisions", *revision_lines(repo)],
        ["Journal", *journal_lines(repo)],
        *([["Sync", *remotes]] if remotes else []),
        ["Events", *(f"  {e}" for e in server.events[-6:])],
        *([["Output", *(f"  {line}" for line in output)]] if output else []),
        *[side_lines(other, repo) for other in others],
        ["Type a cit command (help, quit):"],
    ]
    return "\n\n".join("\n".join(s) for s in sections)


def label(server: Server, main: Repo) -> str:
    """Where a served repository is, relative to the main one if inside."""
    try:
        return server.repo.root.relative_to(main.root).as_posix()
    except ValueError:
        return str(server.repo.root)


def side_lines(server: Server, main: Repo) -> list[str]:
    """A short section for a repository served alongside the main one."""
    pending = (
        f"  saving soon: {summarize(sorted(server.pending))}"
        if server.pending
        else "  all saved"
    )
    remotes = [
        f"  {n}: {server.remote_state.get(n, 'checking')}"
        for n in server.options.remotes
    ]
    events = [f"  {e}" for e in server.events[-3:]]
    return [f"Also serving {label(server, main)}", pending, *remotes, *events]


# ===================================================================
# Serving
# ===================================================================

CLEAR = "\x1b[H\x1b[2J"


def read_lines(stream: TextIO, lines: queue.Queue) -> None:
    for line in stream:
        lines.put(line.rstrip("\n"))


def serve(
    targets: Target | Sequence[Target],
    *,
    stdin: TextIO | None = None,
    out: TextIO | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Serves until "quit" or Ctrl-C. Input ending (as when run in the
    background) leaves it serving. The first target takes typed commands.

    On a terminal the status screen is redrawn whenever something changes.
    Otherwise (output to a file or pipe) each event is printed as a line,
    marked with its repository for the others.
    """
    targets = [targets] if isinstance(targets, Target) else list(targets)
    stdin, out = stdin or sys.stdin, out or sys.stdout
    now = clock()
    server, *others = [start(t.repo, t.options, t.run, now) for t in targets]
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=read_lines, args=(stdin, lines), daemon=True).start()
    interactive = out.isatty()
    printed = {id(s): 0 for s in (server, *others)}

    def draw() -> None:
        if interactive:
            out.write(CLEAR + screen(server, others) + "\n> ")
        else:
            for each in (server, *others):
                mark = "" if each is server else f"[{label(each, server.repo)}] "
                for event in each.events[printed[id(each)] :]:
                    out.write(mark + event + "\n")
                printed[id(each)] = len(each.events)
        out.flush()

    draw()
    try:
        while True:
            redraw = tick(server, clock())
            for other in others:
                redraw = tick(other, clock()) or redraw
            try:
                line = lines.get(timeout=server.options.interval)
            except queue.Empty:
                line = None
            if line is not None:
                if not handle(server, line):
                    break
                redraw = True
                if not interactive and server.output:
                    out.write(server.output.rstrip() + "\n")
            if redraw:
                draw()
    except KeyboardInterrupt:
        pass
    finally:
        for each in (server, *others):
            stop(each)
        note(server, "stopped")
        if interactive:
            out.write("\n")
        draw()
