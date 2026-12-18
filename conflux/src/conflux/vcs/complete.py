"""Shell completion, driven by each command's own options.

The shell scripts (`cit completion bash` or `zsh`) call
`cit __complete -- WORDS...` with the words typed after `cit`, the last
being the partial word, and offer the lines it prints.

`complete` reads the command's argparse parser to see where the partial
word stands: a command name, an option, an option's value, or a
positional argument. Values come from the command's completers (see
plugin.py), or from an argument's choices.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .completers import paths
from .plugin import Command, Completer, Completion
from .registry import PluginError, Registry
from .repo import Repo

GLOBAL_OPTIONS = ["-C", "-h", "--help"]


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


def slot(parser: argparse.ArgumentParser, before: list[str], partial: str) -> Slot:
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
    command: Command, action: argparse.Action, completion: Completion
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
    """Strips `-C DIR` options. Returns the rest, the directory, and
    whether the partial word is a -C directory."""
    while len(words) > 1 and words[0] == "-C":
        if len(words) == 2:
            return words[1:], cwd, True
        cwd = cwd / words[1]
        words = words[2:]
    return words, cwd, False


def complete(
    registry: Registry,
    words: list[str],
    cwd: Path,
    open_repo=lambda cwd: None,
) -> list[str]:
    """Candidates for the last word of `words` (the words after `cit`).

    Args:
        registry: The commands.
        words: The words typed, the last being the partial one ("" if
            none).
        cwd: Where the shell is.
        open_repo: Finds the repository for a directory, or None.
    """
    words = list(words) or [""]
    words, cwd, wants_dir = global_prefix(words, cwd)
    partial = words[-1]
    if wants_dir:
        c = Completion(None, cwd, partial)
        return [p for p in matching(paths(c), partial) if p.endswith("/")]
    if len(words) == 1:
        if partial.startswith("-"):
            return matching(GLOBAL_OPTIONS, partial)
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
    repo: Repo | None = None
    try:
        repo = open_repo(cwd)
    except Exception:
        repo = None
    completion = Completion(repo, cwd, partial, (words[0], *where.positionals))
    try:
        return matching(values(command, where.action, completion), partial)
    except Exception:  # completion must never print a traceback
        return []


# ===================================================================
# Shell scripts
# ===================================================================
# TODO just make these scripts.  this is overly complicated.
BASH = """\
# cit completion for bash. Load it with:  eval "$(cit completion bash)"
_cit_complete() {
    # bash splits words at ":" and "=" (COMP_WORDBREAKS): join them back,
    # so "path:src" and "status=open" reach cit whole.
    local words=() w n i cur="${COMP_WORDS[COMP_CWORD]}"
    for (( i = 1; i <= COMP_CWORD; i++ )); do
        w="${COMP_WORDS[i]}"
        n=${#words[@]}
        if (( n > 0 )) && [[ "$w" == [:=] || ( -n "$w" && "${words[n-1]}" == *[:=] ) ]]; then
            words[n-1]="${words[n-1]}$w"
        else
            words+=("$w")
        fi
    done
    local partial="${words[${#words[@]}-1]}"
    local keep="${partial%%"$cur"}"  # what bash won't replace
    local IFS=$'\\n'
    COMPREPLY=($(%(program)s __complete -- "${words[@]}" 2>/dev/null))
    if [[ -n "$keep" ]]; then
        COMPREPLY=("${COMPREPLY[@]#"$keep"}")
    fi
    if [[ ${#COMPREPLY[@]} -eq 1 && "${COMPREPLY[0]}" == *[/:=] ]]; then
        compopt -o nospace 2>/dev/null
    fi
}
complete -F _cit_complete %(name)s
"""

ZSH = """\
# cit completion for zsh. Load it with:  eval "$(cit completion zsh)"
(( $+functions[compdef] )) || { autoload -Uz compinit && compinit; }
_cit_complete() {
    local -a found open other
    found=("${(@f)$(%(program)s __complete -- "${(@)words[2,CURRENT]}" 2>/dev/null)}")
    found=(${found:#})
    open=(${(M)found:#*[/:=]})
    other=(${found:#*[/:=]})
    (( ${#other} )) && compadd -Q -- "${other[@]}"
    (( ${#open} )) && compadd -Q -S '' -- "${open[@]}"
    return 0
}
compdef _cit_complete %(name)s
"""

SHELLS = {"bash": BASH, "zsh": ZSH}


def script(shell: str, name: str = "cit", program: str | None = None) -> str:
    """The completion script for a shell.

    Args:
        shell: "bash" or "zsh".
        name: The command the shell completes.
        program: How to run cit to ask for completions (default: `name`).
    """
    return SHELLS[shell] % {"name": name, "program": program or name}
