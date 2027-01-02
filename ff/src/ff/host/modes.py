"""Output modes: how the host shows a command's result.

    human    lines for people (the default).
    <tool>   the tool's own lines for people (`ff`, `ii`): the human lines
             for now, free to differ later.
    json     the result itself, as JSON: what the human lines are made from.
             Errors too: {"errors": [...]} on stdout.
    script   the least that answers: one item per line, for pipes.

The tool's variable (`FFOUTMODE` for ff) overrides the default, and
`--outmode=MODE` (anywhere before `--`) overrides both. Each tool reads
only its own variable.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from typing import TextIO

from .command import CliError, Command, Lines, Result

# region the modes

OutMode = str
"""A mode's name: one of `out_modes(tool)`."""

HUMAN = "human"
JSON = "json"
SCRIPT = "script"
DEFAULT_OUT_MODE: OutMode = HUMAN
OUT_MODE_OPTION = "--outmode"


def out_modes(tool: str) -> tuple[OutMode, ...]:
    """A tool's modes: human, its own, json, script."""
    return (HUMAN, tool, JSON, SCRIPT)


def mode_variable(tool: str) -> str:
    """The variable that sets a tool's mode: FFOUTMODE for ff."""
    return f"{tool.upper()}OUTMODE"


# endregion

# region choosing one


def check_out_mode(text: str, modes: tuple[OutMode, ...], where: str) -> OutMode:
    """The mode `text` names.

    Raises:
        CliError: If it names none.
    """
    if text not in modes:
        raise CliError(f"unknown output mode {text!r} in {where} (use {', '.join(modes)})")
    return text


def split_out_mode(argv: list[str], modes: tuple[OutMode, ...]) -> tuple[str | None, list[str]]:
    """The last `--outmode=MODE` or `--outmode MODE` before `--`, and argv
    without them (so a journal never records how output was shown).

    Raises:
        CliError: If `--outmode` has no value.
    """
    named, rest, words = None, [], list(argv)
    while words:
        word = words.pop(0)
        if word == "--":
            rest += [word, *words]
            break
        if word.startswith(OUT_MODE_OPTION + "="):
            named = word.split("=", 1)[1]
        elif word == OUT_MODE_OPTION:
            if not words:
                raise CliError(f"{OUT_MODE_OPTION} needs a mode ({', '.join(modes)})")
            named = words.pop(0)
        else:
            rest.append(word)
    return named, rest


def out_mode_of(tool: str, argv: list[str], environ: Mapping[str, str]) -> tuple[OutMode, list[str]]:
    """The output mode, and argv without `--outmode`: the option, else the
    tool's variable (when set and not empty), else human.

    Raises:
        CliError: If either names no mode, or `--outmode` has no value.
    """
    modes, variable = out_modes(tool), mode_variable(tool)
    named, rest = split_out_mode(argv, modes)
    if named is not None:
        return check_out_mode(named, modes, OUT_MODE_OPTION), rest
    if environ.get(variable):
        return check_out_mode(environ[variable], modes, variable), rest
    return DEFAULT_OUT_MODE, rest


# endregion

# region showing a result


def json_default(value: object) -> object:
    """Bytes as base64 text; anything else JSON can't write, as its text."""
    if isinstance(value, bytes):
        return base64.b64encode(value).decode()
    return str(value)


def json_lines(value: object) -> list[str]:
    return json.dumps(value, indent=2, ensure_ascii=False, default=json_default).splitlines()


def lines_for(command: Command, result: Result, mode: OutMode) -> Lines:
    """A command's result, shown in a mode (the tool's own shows the human
    lines, for now)."""
    if mode == JSON:
        return json_lines(result)
    if mode == SCRIPT and command.script_lines is not None:
        return command.script_lines(result)
    return command.human_lines(result)


def write_lines(lines: Lines, out: TextIO) -> None:
    """Writes text lines, or bytes as they are (as text where the stream
    takes no bytes)."""
    if isinstance(lines, bytes):
        out.flush()
        if hasattr(out, "buffer"):
            out.buffer.write(lines)
            out.buffer.flush()
        else:
            out.write(lines.decode(errors="replace"))
        return
    if lines:
        out.write("\n".join(lines) + "\n")


def report_error(tool: str, message: str, mode: OutMode, out: TextIO, err: TextIO) -> None:
    """An error: `{"errors": [message]}` on `out` in json mode, so a reader
    of the JSON gets it; `TOOL: message` on `err` otherwise."""
    if mode == JSON:
        write_lines(json_lines({"errors": [message]}), out)
    else:
        print(f"{tool}: {message}", file=err)


# endregion
