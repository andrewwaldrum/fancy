"""Shell completion, driven by each command's own options.

A tool's shell script calls `TOOL __complete -- WORDS...` with the words
typed after the tool's name, the last being the partial word, and offers
the lines it prints.

`complete` reads the command's argparse parser to see where the partial
word stands: a command name, an option, an option's value, or a
positional argument. Values come from the command's completers (see
command.py), given the tool's completion context (`Tool.completion_of`),
or from an argument's choices.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .command import Command, Completer
from .modes import OUT_MODE_OPTION, out_modes
from .registry import PluginError, Registry

if TYPE_CHECKING:
    from .tool import Tool


def global_options(tool: str) -> list[str]:
    """What completes before a command: -C, help, and each output mode."""
    return ["-C", "-h", "--help", *(f"{OUT_MODE_OPTION}={m}" for m in out_modes(tool))]


@dataclass(frozen=True)
class Slot:
    """What the partial word is: a value for `action`, an option, or a
    command name."""

    kind: str  # "command", "option", "value", or "none"
    action: argparse.Action | None = None
    positionals: tuple[str, ...] = ()


def parser_of(command: Command) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=command.name, add_help=True)
    command.options(parser)
    return parser


def takes_value(action: argparse.Action) -> bool:
    return action.nargs != 0


def positional_at(actions: list[argparse.Action], index: int) -> argparse.Action | None:
    """The positional argument that the `index`th positional word fills."""
    for action in actions:
        if action.nargs in ("*", "+", argparse.REMAINDER):
            return action
        count = action.nargs if isinstance(action.nargs, int) else 1
        if index < count:
            return action
        index -= count
    return None


def slot(
    parser: argparse.ArgumentParser,
    before: list[str],
    partial: str,
) -> Slot:
    """Where `partial` stands after the words `before` (the command's
    arguments typed so far)."""
    options = {s: a for a in parser._actions for s in a.option_strings}
    positionals = [a for a in parser._actions if not a.option_strings]
    words: list[str] = []
    pending = None
    for word in before:
        if pending is not None:
            pending = None
        elif word in options:
            pending = options[word] if takes_value(options[word]) else None
        elif not word.startswith("-") or word == "-":
            words.append(word)
    if pending is not None:
        return Slot("value", pending, tuple(words))
    if partial.startswith("-"):
        return Slot("option", None, tuple(words))
    action = positional_at(positionals, len(words))
    return Slot("value" if action else "none", action, tuple(words))


def values(
    command: Command,
    action: argparse.Action,
    completion: Any,
) -> Iterable[str]:
    completer: Completer | None = command.complete.get(action.dest)
    if completer is not None:
        return completer(completion)
    if action.choices:
        return [str(c) for c in action.choices]
    return []


def matching(candidates: Iterable[str], prefix: str) -> list[str]:
    seen: dict[str, None] = {}
    for c in candidates:
        if c.startswith(prefix):
            seen.setdefault(c)
    return list(seen)


def global_prefix(words: list[str], cwd: Path) -> tuple[list[str], Path, bool]:
    """Strips `-C DIR` and `--outmode=MODE` options. Returns the rest, the
    directory, and whether the partial word is a -C directory."""
    while len(words) > 1 and (words[0] == "-C" or words[0].startswith(OUT_MODE_OPTION + "=")):
        if words[0] != "-C":
            words = words[1:]
            continue
        if len(words) == 2:
            return words[1:], cwd, True
        cwd = cwd / words[1]
        words = words[2:]
    return words, cwd, False


def folders(cwd: Path, prefix: str, hidden: Iterable[str] = ()) -> list[str]:
    """The folders under `cwd` a `-C` prefix could go on to, one level at
    a time, each ending in "/"; `hidden` names are left out."""
    head, _, _ = prefix.rpartition("/")
    folder = cwd / head if head else cwd
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name)
    except OSError:
        return []
    lead = f"{head}/" if head else ""
    return [f"{lead}{e.name}/" for e in entries if e.is_dir() and e.name not in set(hidden)]


def complete(tool: Tool, registry: Registry, words: list[str], cwd: Path) -> list[str]:
    """Candidates for the last word of `words` (the words after the tool's
    name; the last is the partial one, "" if none), typed in `cwd`."""
    words = list(words) or [""]
    words, cwd, wants_dir = global_prefix(words, cwd)
    partial = words[-1]
    if wants_dir:
        return matching(folders(cwd, partial, tool.hidden), partial)
    if len(words) == 1:
        if partial.startswith("-"):
            return matching(global_options(tool.name), partial)
        return matching(sorted(registry.commands), partial)
    try:
        command = registry.get(words[0])  # imports only this command's plugin
    except PluginError:
        return []
    if command is None:
        return []
    parser = parser_of(command)
    where = slot(parser, words[1:-1], partial)
    if where.kind == "option":
        found = [s for a in parser._actions for s in a.option_strings]
        return matching(found, partial)
    if where.kind != "value":
        return []
    try:
        place = tool.find_place(cwd)
    except Exception:
        place = None
    completion = tool.completion_of(place, cwd, partial, (words[0], *where.positionals))
    try:
        return matching(values(command, where.action, completion), partial)
    except Exception:  # completion must never print a traceback
        return []
