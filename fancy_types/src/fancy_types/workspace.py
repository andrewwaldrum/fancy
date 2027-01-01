"""Where generated data goes: one folder per result, named for what made it.

    $WORKSPACE/<purpose>_<hash>/

The hash is of the recipe: the JSON of everything that decides the result.
Hash the recipe, and the hash is the key to the result: the same recipe
always finds the same folder, so a result made once is there to reuse, and
a different recipe never overwrites it. A result doesn't hold its own key;
its folder's name is how others find it.

`WORKSPACE` names the root. Unset, it's `workspace/` in the repository
holding the current directory (the nearest folder above with a `.git`), or
in the current directory outside one.

    python -m fancy_types.workspace PURPOSE [PART...]

prints the folder for a recipe of PARTs (a list of strings), for scripts.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

from fancy_types.hashing import json_hash, short_of

# region names

WORKSPACE_VARIABLE = "WORKSPACE"
"""The environment variable naming the workspace root."""

WORKSPACE_FOLDER = "workspace"
"""The root's name when `WORKSPACE` is unset."""

HASH_LENGTH = 16
"""Hex digits of the recipe's hash in a folder's name."""

Purpose = str
"""What a result is for, in snake_case: `star_seed_run`, `ff_copy`."""

Recipe = Any
"""A JSON value: everything that decides a result."""

PURPOSE_PATTERN = re.compile(r"[a-z][a-z0-9_]*")

# endregion

# region the root


def find_repo_base(start: Path) -> Path | None:
    """The nearest folder at or above `start` holding a `.git` (a folder,
    or a file in a worktree or submodule); None outside a repository."""
    start = Path(start).absolute()
    for folder in (start, *start.parents):
        if (folder / ".git").exists():
            return folder
    return None


def workspace_root(start: Path | None = None) -> Path:
    """`$WORKSPACE`, or `workspace/` at the base of the repository holding
    `start` (the current directory by default), or in `start` itself
    outside a repository. Nothing is made."""
    named = os.environ.get(WORKSPACE_VARIABLE, "")
    if named:
        return Path(named).expanduser().absolute()
    start = Path(start if start is not None else Path.cwd()).absolute()
    return (find_repo_base(start) or start) / WORKSPACE_FOLDER


# endregion

# region a result's folder


def check_purpose(purpose: Purpose) -> Purpose:
    """The purpose, if it's snake_case.

    Raises:
        ValueError: If it's empty, has anything but a-z, 0-9 and `_`, or
            doesn't start with a letter.
    """
    if not PURPOSE_PATTERN.fullmatch(purpose):
        raise ValueError(
            f"a purpose is snake_case, starting with a letter: {purpose!r}"
        )
    return purpose


def recipe_key(recipe: Recipe) -> str:
    """The first HASH_LENGTH hex digits of the recipe's hash.

    Raises:
        ValueError, TypeError: If the recipe isn't JSON (see `json_hash`).
    """
    return short_of(json_hash(recipe), HASH_LENGTH)


def workspace_name(purpose: Purpose, recipe: Recipe) -> str:
    """`<purpose>_<recipe key>`: a result's folder name."""
    return f"{check_purpose(purpose)}_{recipe_key(recipe)}"


def workspace_of(purpose: Purpose, recipe: Recipe, root: Path | None = None) -> Path:
    """The folder for the result of a recipe: the same recipe, the same
    folder, always. `root` defaults to `workspace_root()`. Nothing is made."""
    return (root if root is not None else workspace_root()) / workspace_name(
        purpose, recipe
    )


# endregion

# region the command


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print(
            "workspace: usage: python -m fancy_types.workspace PURPOSE [PART...]",
            file=sys.stderr,
        )
        return 1
    try:
        print(workspace_of(args[0], list(args[1:])))
    except ValueError as error:
        print(f"workspace: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

# endregion
