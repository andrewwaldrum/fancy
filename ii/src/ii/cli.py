"""`ii`: the issue tracker on its own. `ii X ...` is `ff issues X ...`.

python -m ii.cli new "Parser crashes"
"""

from __future__ import annotations

import sys

from ff.cli import main as ff_main

COMMAND = "issues"


def as_ff(argv: list[str]) -> list[str]:
    """ii's words as ff's: `-C DIR` options first, then `issues`. For
    completion (`ii __complete -- WORDS`), the same, after the `--`."""
    if argv[:1] == ["__complete"]:
        words = argv[2:] if argv[1:2] == ["--"] else argv[1:]
        lead = leading_dirs(words)
        typing_dir = lead == len(words)  # `ii -C sr<TAB>`: ff completes it
        return ["__complete", "--", *(words if typing_dir else as_ff(words))]
    lead = leading_dirs(argv)
    return [*argv[:lead], COMMAND, *argv[lead:]]


def leading_dirs(argv: list[str]) -> int:
    """How many words the leading `-C DIR` options take."""
    lead = 0
    while argv[lead : lead + 1] == ["-C"] and lead + 1 < len(argv):
        lead += 2
    return lead


def main(argv: list[str] | None = None) -> int:
    return ff_main(as_ff(list(sys.argv[1:] if argv is None else argv)))


if __name__ == "__main__":
    sys.exit(main())
