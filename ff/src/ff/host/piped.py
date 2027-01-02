"""Piped input: a command's items from stdin, when it asks for them
(`Command.piped`) and the command line gives none."""

from __future__ import annotations

import argparse
from typing import TextIO

from .command import Command


def is_piped(stream: TextIO) -> bool:
    """Whether input comes from a pipe or a file, not a terminal."""
    try:
        return not stream.isatty()
    except (AttributeError, ValueError, OSError):
        return False


def read_items(stream: TextIO) -> list[str]:
    """The items piped in: a line each, trimmed, without blank lines."""
    try:
        text = stream.read()
    except (OSError, ValueError):  # a closed or unreadable stdin has no input
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


def with_piped(command: Command, args: argparse.Namespace, stdin: TextIO) -> argparse.Namespace:
    """The arguments, with the piped items in `command.piped` when the
    command line gave it none and stdin is piped. The items are added to
    `args.argv` after `--`, so a journal replays them as typed."""
    dest = command.piped
    if dest is None or getattr(args, dest, None) or not is_piped(stdin):
        return args
    items = read_items(stdin)
    if items:
        setattr(args, dest, items)
        args.argv = [*args.argv, *([] if "--" in args.argv else ["--"]), *items]
    return args
