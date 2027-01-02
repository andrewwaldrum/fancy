"""A command, and what it returns: the plugin API every tool shares.

A command is a `Command`: a name, a help line, a function that adds its
options to an argparse parser, a function that runs it and returns what it
found or did (its result), and functions that turn the result into lines.
A plugin is a module with a `COMMANDS` list of them. A tool can ask for
more (ff's `Command` adds how the journal replays it): see
`Tool.command_type`.

A command doesn't print: the host prints its result in the output mode
(see modes.py), so every command gets every mode.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from fancy_types.lists import as_list  # noqa: F401 (plugins import it from here)

# region results and lines

Result = Any
"""What a command found or did: a JSON value (None: nothing to show), or
bytes for content shown as it is (a blob)."""

Lines = list[str] | bytes
"""A result as shown: lines of text, or bytes written as they are."""

Show = Callable[[Result], Lines]
"""Turns a result into lines for one output mode."""


def lines_of(result: Result) -> Lines:
    """The plain lines of a result: nothing for None, text as its lines,
    bytes as they are, an item per line for a list, `key: value` for a
    dict."""
    if result is None:
        return []
    if isinstance(result, bytes):
        return result
    if isinstance(result, str):
        return result.splitlines()
    if isinstance(result, dict):
        return [f"{key}: {value}" for key, value in result.items()]
    if isinstance(result, (list, tuple)):
        return [str(item) for item in result]
    return [str(result)]


def no_lines(result: Result) -> Lines:
    """Shows nothing, like git after most commands that change things."""
    return []


# endregion

# region the command


class CliError(Exception):
    """A command was used wrongly. The message is shown to the user."""


Completer = Callable[[Any], Iterable[str]]
"""Candidates for an argument, from the tool's completion context (ff's
`Completion`). They needn't match the prefix: completion filters them."""

Options = Callable[[argparse.ArgumentParser], None]


def no_options(parser: argparse.ArgumentParser) -> None:
    pass


@dataclass(frozen=True)
class Command:
    """One command of a tool."""

    name: str
    """What's typed after the tool's name."""
    help: str
    """One line, shown in `TOOL -h`."""
    run: Callable[[Any], Result]
    """Does the work, given the tool's context, and returns its result."""
    options: Options = no_options
    """Adds the command's arguments to its parser."""
    human_lines: Show = lines_of
    """The result as lines for people (the human mode)."""
    script_lines: Show | None = None
    """The least lines that answer (the script mode); None: the human lines."""
    piped: str | None = None
    """The argument (its argparse dest) that piped input fills, a line an
    item, when the command line gives it none. It takes `nargs="*"`, and
    the command says what none means. Without it stdin is never read."""
    complete: Mapping[str, Completer] = field(default_factory=dict)
    """Completers for arguments, by argparse dest. Arguments with choices
    complete without one."""


# endregion
