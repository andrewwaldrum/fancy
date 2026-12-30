"""`ii`: the issue tracker on its own. `ii X ...` is `cit issues X ...`.

python -m conflux.vcs.ii new "Parser crashes"
"""

from __future__ import annotations

import sys

from .cli import main as cit

COMMAND = "issues"


def as_cit(argv: list[str]) -> list[str]:
    """ii's words as cit's: `-C DIR` options first, then `issues`. For
    completion (`ii __complete -- WORDS`), the same, after the `--`."""
    if argv[:1] == ["__complete"]:
        words = argv[2:] if argv[1:2] == ["--"] else argv[1:]
        lead = leading_dirs(words)
        typing_dir = lead == len(words)  # `ii -C sr<TAB>`: cit completes it
        return ["__complete", "--", *(words if typing_dir else as_cit(words))]
    lead = leading_dirs(argv)
    return [*argv[:lead], COMMAND, *argv[lead:]]


def leading_dirs(argv: list[str]) -> int:
    """How many words the leading `-C DIR` options take."""
    lead = 0
    while argv[lead : lead + 1] == ["-C"] and lead + 1 < len(argv):
        lead += 2
    return lead


def main(argv: list[str] | None = None) -> int:
    return cit(as_cit(list(sys.argv[1:] if argv is None else argv)))


if __name__ == "__main__":
    sys.exit(main())
