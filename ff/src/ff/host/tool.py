"""A tool, and its main: parse, choose the output mode, find the command,
fill piped items, run it the tool's way, and show its result.

    FF = Tool("ff", "Version control ...", builtin=(...), run=run_command, ...)

    def main(argv=None, stdin=None) -> int:
        return run_tool(FF, argv, stdin)

What differs between tools is in the `Tool`: where a command runs
(`find_place`: ff's repository), how it runs there (`run`: ff opens the
repository, locks it, and journals), its project's plugin list, and the
errors it shows as messages. Everything else here is the same for all.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from . import registry as reg
from .command import CliError, Command, Result
from .complete import complete, global_prefix
from .modes import (
    DEFAULT_OUT_MODE,
    JSON,
    OUT_MODE_OPTION,
    OutMode,
    lines_for,
    mode_variable,
    out_mode_of,
    out_modes,
    report_error,
    write_lines,
)
from .piped import with_piped

# region the tool

Place = Any
"""Where a tool's command runs, if anywhere: ff's repository, or None."""

Runner = Callable[[Command, argparse.Namespace, Path], Result]
"""Runs a command, parsed, from a directory, the tool's way; returns its
result."""


def no_place(cwd: Path) -> Place:
    return None


def no_project_config(place: Place) -> dict:
    return {}


def plain_completion(
    place: Place, cwd: Path, prefix: str, words: tuple[str, ...]
) -> Any:
    return None


@dataclass(frozen=True)
class Tool:
    """What a tool brings to the host."""

    name: str
    """Its command (`ff`): also its own output mode, its mode variable
    (FFOUTMODE), its config and cache variables (FF_CONFIG, FF_CACHE), and
    its folder under ~/.config and ~/.cache."""
    description: str
    """One line, for `TOOL -h`."""
    run: Runner
    """How a command runs (see Runner)."""
    builtin: tuple[str, ...] = ()
    """Its built-in plugin modules, in order."""
    core: tuple[Command, ...] = ()
    """Its commands that no plugin can replace."""
    first: tuple[str, ...] = ()
    """Commands listed first in `TOOL -h` (ff: init, clone)."""
    command_type: type[Command] = Command
    """What its plugins' COMMANDS must be (ff's adds journal fields)."""
    find_place: Callable[[Path], Place] = no_place
    """Where a command from a directory runs (ff: its repository), or None."""
    project_config: Callable[[Place], dict] = no_project_config
    """The project's config, for its "plugins" list."""
    project_base: Callable[[Place], Path] = lambda place: Path.cwd()
    """The folder a project's plugin paths are relative to."""
    completion_of: Callable[[Place, Path, str, tuple[str, ...]], Any] = plain_completion
    """What its completers get: (place, cwd, prefix, words) -> a context."""
    errors: tuple[type[BaseException], ...] = ()
    """Errors shown as `TOOL: message` (exit 1), besides CliError."""
    hidden: tuple[str, ...] = ()
    """Folder names never offered as paths (ff: .ff)."""

    @property
    def out_modes(self) -> tuple[OutMode, ...]:
        return out_modes(self.name)

    @property
    def mode_variable(self) -> str:
        return mode_variable(self.name)


# endregion

# region parsing


class UsageError(CliError):
    """The command line doesn't parse (argparse's errors, in json mode)."""


class JsonErrorParser(argparse.ArgumentParser):
    """A parser whose usage errors are raised, to be shown as JSON, instead
    of printed with the usage."""

    def error(self, message: str):
        raise UsageError(f"{self.prog}: {message}")


def help_order(tool: Tool, registry: reg.Registry) -> list[str]:
    """The tool's first commands, then the plugins, then the core."""
    names = list(registry.commands)
    group = {
        n: 0 if n in tool.first else 2 if registry.commands[n].scope == "core" else 1
        for n in names
    }
    return sorted(names, key=lambda n: group[n])


def build_parser(
    tool: Tool,
    registry: reg.Registry | None = None,
    only: str | None = None,
    mode: OutMode = DEFAULT_OUT_MODE,
) -> argparse.ArgumentParser:
    """The parser for every command, or for just `only`. In json mode its
    usage errors are raised (UsageError), to be shown as JSON.

    With `only`, that command's plugin is imported for its options. Without
    it, each command is listed by name and help, which needs no imports:
    enough for `TOOL -h` and for an unknown command's error.

    Raises:
        PluginError: If the plugin of `only` fails to load.
    """
    registry = registry or reg.load(tool)
    parser_class = JsonErrorParser if mode == JSON else argparse.ArgumentParser
    parser = parser_class(prog=tool.name, description=tool.description)
    parser.add_argument(
        "-C", dest="cwd", metavar="DIR", help="run as if started in DIR"
    )
    parser.add_argument(
        OUT_MODE_OPTION,
        choices=tool.out_modes,
        help=f"how results are shown (default: ${tool.mode_variable}, else human); "
        "may come anywhere before --",
    )
    sub = parser.add_subparsers(
        dest="command", required=True, metavar="<command>", parser_class=parser_class
    )
    if only is not None:
        command = registry.get(only)
        command.options(
            sub.add_parser(only, help=command.help, description=command.help)
        )
        return parser
    for name in help_order(tool, registry):
        entry = registry.commands[name]
        sub.add_parser(name, help=entry.help, description=entry.help)
    return parser


def wanted(argv: list[str], registry: reg.Registry) -> str | None:
    """The command argv names, if it's one of the registry's."""
    rest = command_argv(argv)
    return rest[0] if rest and rest[0] in registry.commands else None


def command_argv(argv: list[str]) -> list[str]:
    """The arguments from the command name on, without -C options."""
    rest = list(argv)
    while rest and rest[0].startswith("-C"):
        rest = rest[2:] if rest[0] == "-C" else rest[1:]
    return rest


def start_dir(argv: list[str]) -> Path:
    """The directory -C options (before the command) point to."""
    cwd, rest = Path.cwd(), list(argv)
    while rest and rest[0].startswith("-C"):
        value, rest = (
            (rest[1], rest[2:]) if rest[0] == "-C" else (rest[0][2:], rest[1:])
        )
        cwd = cwd / value
    return cwd.resolve()


def find_place(tool: Tool, cwd: Path) -> Place:
    """Where the tool runs from `cwd`, or None if that fails."""
    try:
        return tool.find_place(cwd)
    except Exception:
        return None


# endregion

# region running


def print_completions(tool: Tool, argv: list[str]) -> int:
    words = argv[1:]
    if words[:1] == ["--"]:
        words = words[1:]
    _, cwd, _ = global_prefix(words or [""], Path.cwd())
    registry = reg.load(tool, find_place(tool, cwd))
    found = complete(tool, registry, words, Path.cwd())
    if found:
        print("\n".join(found))
    return 0


def run_tool(
    tool: Tool, argv: list[str] | None = None, stdin: TextIO | None = None
) -> int:
    """Runs one command of `tool` and prints its result. Returns the exit
    status: 0, 1 for an error, 2 for a command line that doesn't parse.
    `stdin` (sys.stdin by default) is where piped items come from."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["__complete"]:
        return print_completions(tool, argv)
    try:
        mode, argv = out_mode_of(tool.name, argv, os.environ)
    except CliError as error:  # no mode to show it in: stderr, as in human mode
        report_error(tool.name, str(error), DEFAULT_OUT_MODE, sys.stdout, sys.stderr)
        return 1
    cwd = start_dir(argv)
    registry = reg.load(tool, find_place(tool, cwd))
    for problem in registry.problems:
        print(f"{tool.name}: warning: {problem}", file=sys.stderr)
    try:
        args = build_parser(tool, registry, wanted(argv, registry), mode).parse_args(
            argv
        )
        args.argv = command_argv(argv)
        command = registry.get(args.command)
        args = with_piped(command, args, sys.stdin if stdin is None else stdin)
        result = tool.run(command, args, cwd)
    except UsageError as error:
        report_error(tool.name, str(error), mode, sys.stdout, sys.stderr)
        return 2
    except (CliError, reg.PluginError, *tool.errors) as error:
        message = error.args[0] if error.args else str(error)
        report_error(tool.name, str(message), mode, sys.stdout, sys.stderr)
        return 1
    write_lines(lines_for(command, result, mode), sys.stdout)
    return 0


# endregion
