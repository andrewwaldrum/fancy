"""The plugin API: what a cit command is, and what it gets to work with.

A command is a `Command`: a name, a help line, a function that adds its
options to an argparse parser, and a function that runs it. A plugin is a
Python module with a `COMMANDS` list of them:

    from conflux.vcs import completers
    from conflux.vcs.plugin import Command, Context

    def options(p):
        p.add_argument("rev", nargs="?", default="HEAD")

    def run(ctx: Context) -> None:
        print(ctx.args.rev)

    COMMANDS = [
        Command("echo-rev", "print a revision", run, options,
                effect="reads", complete={"rev": completers.revisions}),
    ]

The core tool (cli.py) parses the command line, opens the repository,
takes the lock, and records the command in the journal; the command only
does its work. Most of cit's own commands are plugins like this, in
`conflux.vcs.plugins`. Others are loaded from the paths and modules listed
under "plugins" in the user's config file and the repository's
`.cc/config.json` (see registry.py).

`effect` tells the journal how to replay the command after an undo:

    reads    never changes the repository: replay skips it.
    writes   changes it: replay runs it again (the default).
    refs     changes only remote-tracking refs and tags, which the journal
             records: replay re-applies them without running it (fetch).
    remote   talks to a remote: the refs it changed are recorded, and replay
             runs its `replay` function instead, which must not (pull).

A command with `lists=True` only lists when given nothing but options
(`cit branch`), and is then recorded as reading. A command whose uses
differ (`cit issue list` reads, `cit issue start` makes a branch) can give
a function of its arguments as its `effect` instead.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, get_args

from .repo import Repo

# TODO explain Effect and EFFECTS
Effect = Literal["reads", "writes", "refs", "remote"]
EFFECTS: tuple[str, ...] = get_args(Effect)

SHORT = 8


class CliError(Exception):
    """A command was used wrongly. The message is shown to the user."""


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


Run = Callable[[Context], None]
Options = Callable[[argparse.ArgumentParser], None]


@dataclass(frozen=True)
class Completion:
    """What a completer gets.

    Attributes:
        repo: The repository, if the command line is in one.
        cwd: The directory completions are relative to.
        prefix: The partial word being completed.
        words: The command name and the positional words before it
            (options left out), e.g. ("domain", "set") for
            `cit domain set <TAB>`.
    """

    repo: Repo | None
    cwd: Path
    prefix: str
    words: tuple[str, ...] = ()


Completer = Callable[[Completion], Iterable[str]]


def no_options(parser: argparse.ArgumentParser) -> None:
    pass


@dataclass(frozen=True)
class Command:
    """One cit command.

    TODO: put these next to the declarations
    Attributes:
        name: What's typed after `cit`.
        help: One line, shown in `cit -h`.
        run: Does the work.
        options: Adds the command's arguments to its parser.
        effect: How the journal replays it (see the module docstring), or
            a function of the arguments (the command name first) giving it.
        lists: Only lists when given nothing but options.
        needs_repo: Runs in a repository (and is journaled there).
        replay: For "remote" commands: runs it again without the remote.
        complete: Completers for arguments, by argparse dest. Arguments
            with choices complete without one.
    """

    name: str
    help: str
    run: Run
    options: Options = no_options
    # TODO consider making effect a Literal["reads", "writes"] | Callable[[list[str]], Effect] for clarity
    effect: Effect | Callable[[list[str]], Effect] = "writes"
    lists: bool = False
    needs_repo: bool = True
    replay: Run | None = None
    complete: Mapping[str, Completer] = field(default_factory=dict)

    def effect_of(self, argv: list[str]) -> Effect:
        """The effect of one use: a listing only reads."""
        if self.lists and all(a.startswith("-") for a in argv[1:]):
            return "reads"
        return self.effect(argv) if callable(self.effect) else self.effect


# ===================================================================
# Helpers for commands
# ===================================================================


def as_list(value: str | Iterable[str] | None) -> list[str]:
    """A single value as a list of one; None as an empty list."""
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def short(oid: str | None) -> str:
    return oid[:SHORT] if oid else "(none)"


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
