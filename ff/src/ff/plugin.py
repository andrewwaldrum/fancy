"""The plugin API: what an ff command is, and what it gets to work with.

A command is a `Command`: a name, a help line, a function that adds its
options to an argparse parser, a function that runs it and returns what it
found or did (its result, a JSON value), and functions that turn the result
into lines. A plugin is a Python module with a `COMMANDS` list of them:

    from ff import completers
    from ff.plugin import Command, Context

    def options(p):
        p.add_argument("rev", nargs="?", default="HEAD")

    def run(ctx: Context) -> dict:
        return {"rev": ctx.args.rev}

    COMMANDS = [
        Command("echo-rev", "print a revision", run, options,
                human_lines=lambda r: [f"revision {r['rev']}"],
                script_lines=lambda r: [r["rev"]],
                effect="reads", complete={"rev": completers.revisions}),
    ]

A command doesn't print: the host prints its result in the output mode
(see ff.host.modes), so every command gets every mode. ff's tool (cli.py)
parses the command line, opens the repository, takes the lock, records
the command in the journal, and prints the result; the command only does
its work. Nearly all of ff's commands are plugins like this, in
`ff.plugins`. Others are loaded from the paths and modules listed
under "plugins" in the user's config file and the repository's
`.ff/config.json` (see ff.host.registry). The parts every tool shares
(results and lines, output modes, piped input) are ff.host's; ff's
`Command` adds how the journal replays it.

`effect` tells the journal how to replay the command after an undo: see
`Effect` and `EffectRule` below.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, get_args

from fancy_types.hashing import short_of

from .host import command as host
from .host.command import (  # noqa: F401 (plugins import them from here)
    CliError,
    Completer,
    Lines,
    Result,
    Show,
    as_list,
    lines_of,
    no_lines,
    no_options,
)
from .repo import Repo

Effect = Literal["reads", "writes", "refs", "remote"]
"""What a command does to the repository, so undo knows how to replay it:

    reads    changes nothing: replay skips it (log, status).
    writes   changes it: replay runs it again (commit, merge).
    refs     changes only remote-tracking refs and tags, which the journal
             records: replay puts them back without running it (fetch).
    remote   talks to a remote: replay runs the command's `replay`
             function instead, which mustn't (pull, sync).
"""

EFFECTS: tuple[str, ...] = get_args(Effect)
"""Every effect's name, for checking a recorded one."""

Journaling = Literal["around", "self", "before"]
"""How the core journals a command that needs a repository:

    around   recorded with the state it leaves, as it runs (the default).
    self     records itself when it succeeds (undo); the core records a
             failure.
    before   recorded as started, then run once the lock is released, for
             a command that stays on (serve).
"""

Argv = list[str]
"""A command line from the command's name on: ["commit", "-m", "x"]."""

EffectRule = Effect | Callable[[Argv], Effect]
"""A command's effect: one for every use, or a function of the command
line for a command whose uses differ (`issues list` reads, `issues
start` makes a branch)."""

SHORT = 8



@dataclass
class Context:
    """What a running command gets.

    Attributes:
        args: The parsed arguments.
        repo: The repository, or None for a command that needs none.
        cwd: Where the command was run (its paths are relative to it).
        author: Who is running it.
        time: When, in seconds; recorded in commits.
        replaying: True when the journal is running it again after an undo.
    """

    args: argparse.Namespace
    repo: Repo | None
    cwd: Path
    author: str
    time: int
    replaying: bool = False

    def path(self, spec: str) -> str:
        """A path given on the command line, as a path in the repository."""
        return repo_path(self.repo, self.cwd, spec)

    def paths(self, specs: str | Iterable[str]) -> list[str]:
        return [self.path(s) for s in as_list(specs)]


Run = Callable[[Context], Result]


@dataclass(frozen=True)
class Completion:
    """What an ff completer gets (`Tool.completion_of`).

    Attributes:
        repo: The repository, if the command line is in one.
        cwd: The directory completions are relative to.
        prefix: The partial word being completed.
        words: The command name and the positional words before it
            (options left out), e.g. ("domain", "set") for
            `ff domain set <TAB>`.
    """

    repo: Repo | None
    cwd: Path
    prefix: str
    words: tuple[str, ...] = ()


@dataclass(frozen=True)
class Command(host.Command):
    """One ff command: the host's (name, help, run, options, human_lines,
    script_lines, piped, complete), and how ff journals and replays it."""

    effect: EffectRule = "writes"
    """How the journal replays it (see Effect)."""
    lists: bool = False
    """Only lists when given nothing but options (`ff branch`): then it
    reads."""
    needs_repo: bool = True
    """Runs in a repository, and is journaled there."""
    replay: Run | None = None
    """For "remote" commands: runs it again without the remote."""
    journaling: Journaling = "around"
    """How the core journals it (see Journaling)."""

    def effect_of(self, argv: Argv) -> Effect:
        """The effect of one use: a listing only reads."""
        if self.lists and all(a.startswith("-") for a in argv[1:]):
            return "reads"
        return self.effect(argv) if callable(self.effect) else self.effect


# ===================================================================
# Helpers for commands
# ===================================================================


def short(oid: str | None) -> str:
    return short_of(oid, SHORT) if oid else "(none)"


def format_time(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


def repo_path(repo: Repo, cwd: Path, spec: str) -> str:
    """Turns a path relative to `cwd` into a path in the repository ("" for
    the root).

    Raises:
        CliError: If it's outside the repository.
    """
    full = (cwd / spec).resolve()
    try:
        rel = full.relative_to(repo.root)
    except ValueError:
        raise CliError(f"{spec!r} is outside the repository") from None
    return "" if rel == Path(".") else rel.as_posix()


def require(condition: bool, usage: str) -> None:
    """Raises a CliError with `usage` unless `condition` holds."""
    if not condition:
        raise CliError(usage)
